"""Unit tests for Memos 26.x REST client and multi-tenant backfill."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from personal_memory.auth import TokenPolicy
from personal_memory.db import GovernanceStore
from personal_memory.engine import FakeMemoryEngine
from personal_memory.memos_client import (
    AsyncMemosClient,
    MemoIngestItem,
    MemosAuthenticationError,
    MemosClient,
    MemosCreatorMismatchError,
    backfill_memos,
    backfill_memos_sync,
)
from personal_memory.service import MemoryGateway


def _make_memos_handler(pages: dict[str | None, dict[str, Any]], user_name: str = "users/scarleast"):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.headers.get("Authorization") != "Bearer valid-memos-token":
            return httpx.Response(401, json={"message": "unauthorized"})

        if request.url.path == "/api/auth/me":
            return httpx.Response(200, json={"user": {"name": user_name, "username": user_name.split("/")[-1]}})

        if request.url.path == "/api/memos":
            token = request.url.params.get("pageToken")
            payload = pages.get(token, {"memos": [], "nextPageToken": ""})
            return httpx.Response(200, json=payload)

        return httpx.Response(404, json={"message": "not found"})

    return handler


@pytest.mark.asyncio
async def test_backfill_filters_other_creators_and_non_normal_states_across_pages() -> None:
    pages: dict[str | None, dict[str, Any]] = {
        None: {
            "memos": [
                {
                    "name": "memos/own-private",
                    "creator": "users/scarleast",
                    "content": "My private reflection #focus",
                    "visibility": "PRIVATE",
                    "state": "NORMAL",
                    "tags": ["focus"],
                    "createTime": "2026-12-01T10:00:00Z",
                    "updateTime": "2026-12-01T10:05:00Z",
                },
                {
                    "name": "memos/partner-protected",
                    "creator": "users/partner",
                    "content": "Partner protected note must be skipped",
                    "visibility": "PROTECTED",
                    "state": "NORMAL",
                    "tags": ["partner"],
                    "createTime": "2026-12-01T11:00:00Z",
                },
                {
                    "name": "memos/partner-public",
                    "creator": "users/partner",
                    "content": "Partner public note must be skipped",
                    "visibility": "PUBLIC",
                    "state": "NORMAL",
                    "createTime": "2026-12-01T11:30:00Z",
                },
            ],
            "nextPageToken": "page-2",
        },
        "page-2": {
            "memos": [
                {
                    "name": "memos/own-protected",
                    "creator": "users/scarleast",
                    "content": "My protected note stays in my own namespace",
                    "visibility": "PROTECTED",
                    "state": "NORMAL",
                    "property": {"tags": ["#growth", "focus"]},
                    "tags": ["focus"],
                    "createTime": "2026-12-02T09:00:00Z",
                    "updateTime": "2026-12-02T09:10:00Z",
                },
                {
                    "name": "memos/own-archived",
                    "creator": "users/scarleast",
                    "content": "Archived note must be skipped",
                    "visibility": "PRIVATE",
                    "state": "ARCHIVED",
                    "createTime": "2026-12-02T10:00:00Z",
                },
                {
                    "name": "memos/own-blank",
                    "creator": "users/scarleast",
                    "content": "   ",
                    "visibility": "PRIVATE",
                    "state": "NORMAL",
                },
            ],
            "nextPageToken": "",
        },
    }

    ingested: list[MemoIngestItem] = []

    async def fake_ingest(item: MemoIngestItem) -> dict[str, str]:
        ingested.append(item)
        return {"status": "created"}

    transport = httpx.MockTransport(_make_memos_handler(pages))
    async with AsyncMemosClient("https://memos.example.test", "valid-memos-token", transport=transport) as client:
        summary = await backfill_memos(
            client,
            owner="user:scarleast",
            ingest_callback=fake_ingest,
            expected_creator="users/scarleast",
            page_size=3,
        )

    assert summary.authenticated_user == "users/scarleast"
    assert summary.as_counts() == {"created": 2, "updated": 0, "unchanged": 0, "skipped": 4}
    assert [item.source_ref for item in ingested] == ["memos/own-private", "memos/own-protected"]
    assert ingested[1].tags == ["focus", "growth"]
    assert ingested[1].metadata["visibility"] == "PROTECTED"
    assert ingested[1].metadata["creator"] == "users/scarleast"
    assert ingested[1].recorded_at == "2026-12-02T09:00:00Z"


@pytest.mark.asyncio
async def test_backfill_idempotency_reports_created_updated_and_unchanged() -> None:
    content_v1 = "Initial memo content"
    content_v2 = "Updated memo content"
    pages_run_1: dict[str | None, dict[str, Any]] = {
        None: {
            "memos": [
                {"name": "memos/m1", "creator": "users/scarleast", "content": content_v1, "state": "NORMAL"},
                {"name": "memos/m2", "creator": "users/scarleast", "content": "Stable memo", "state": "NORMAL"},
            ],
            "nextPageToken": "",
        }
    }
    pages_run_2: dict[str | None, dict[str, Any]] = {
        None: {
            "memos": [
                {"name": "memos/m1", "creator": "users/scarleast", "content": content_v2, "state": "NORMAL"},
                {"name": "memos/m2", "creator": "users/scarleast", "content": "Stable memo", "state": "NORMAL"},
            ],
            "nextPageToken": "",
        }
    }

    store_hashes: dict[str, str] = {}

    def stateful_ingest(item: MemoIngestItem) -> str:
        digest = hashlib.sha256(item.content.encode()).hexdigest()
        prev = store_hashes.get(item.source_ref)
        if prev is None:
            store_hashes[item.source_ref] = digest
            return "created"
        if prev == digest:
            return "unchanged"
        store_hashes[item.source_ref] = digest
        return "updated"

    t1 = httpx.MockTransport(_make_memos_handler(pages_run_1))
    async with AsyncMemosClient("https://memos.example.test", "valid-memos-token", transport=t1) as client:
        first = await backfill_memos(client, owner="user:scarleast", ingest_callback=stateful_ingest)

    t2 = httpx.MockTransport(_make_memos_handler(pages_run_2))
    async with AsyncMemosClient("https://memos.example.test", "valid-memos-token", transport=t2) as client:
        second = await backfill_memos(client, owner="user:scarleast", ingest_callback=stateful_ingest)

    assert first.as_counts() == {"created": 2, "updated": 0, "unchanged": 0, "skipped": 0}
    assert second.as_counts() == {"created": 0, "updated": 1, "unchanged": 1, "skipped": 0}


@pytest.mark.asyncio
async def test_expected_creator_mismatch_raises() -> None:
    transport = httpx.MockTransport(_make_memos_handler({}, user_name="users/partner"))
    async with AsyncMemosClient("https://memos.example.test", "valid-memos-token", transport=transport) as client:
        with pytest.raises(MemosCreatorMismatchError):
            await backfill_memos(
                client,
                owner="user:scarleast",
                ingest_callback=lambda _: "created",
                expected_creator="users/scarleast",
            )


@pytest.mark.asyncio
async def test_unauthorized_token_raises_auth_error() -> None:
    transport = httpx.MockTransport(_make_memos_handler({}))
    async with AsyncMemosClient("https://memos.example.test", "wrong-token", transport=transport) as client:
        with pytest.raises(MemosAuthenticationError):
            await client.get_current_user()


def test_sync_client_and_backfill_sync() -> None:
    pages: dict[str | None, dict[str, Any]] = {
        None: {
            "memos": [
                {"name": "memos/s1", "creator": "users/scarleast", "content": "Sync note", "state": "NORMAL"},
                {"name": "memos/s2", "creator": "users/other", "content": "Other note", "state": "NORMAL"},
            ],
            "nextPageToken": "",
        }
    }
    transport = httpx.MockTransport(_make_memos_handler(pages))
    with MemosClient("https://memos.example.test", "valid-memos-token", transport=transport) as client:
        summary = backfill_memos_sync(client, ingest_callback=lambda _: {"status": "created"})

    assert summary.authenticated_user == "users/scarleast"
    assert summary.as_counts() == {"created": 1, "updated": 0, "unchanged": 0, "skipped": 1}


@pytest.mark.asyncio
async def test_backfill_with_memory_gateway_isolates_protected_memos(tmp_path: Path) -> None:
    pages: dict[str | None, dict[str, Any]] = {
        None: {
            "memos": [
                {
                    "name": "memos/prot-1",
                    "creator": "users/scarleast",
                    "content": "Protected thought about morning running routine",
                    "visibility": "PROTECTED",
                    "state": "NORMAL",
                    "tags": ["running"],
                    "createTime": "2026-12-10T07:00:00Z",
                },
                {
                    "name": "memos/partner-1",
                    "creator": "users/partner",
                    "content": "Partner protected memo about morning running",
                    "visibility": "PROTECTED",
                    "state": "NORMAL",
                },
            ],
            "nextPageToken": "",
        }
    }

    gateway = MemoryGateway(store=GovernanceStore(tmp_path / "app.db"), engine=FakeMemoryEngine())
    scarleast_policy = TokenPolicy(
        id="scarleast",
        secret=SecretStr("secret-a"),
        owners=("user:scarleast",),
        read_domains=("thought",),
        write_domains=("thought",),
    )
    partner_policy = TokenPolicy(
        id="partner",
        secret=SecretStr("secret-b"),
        owners=("user:partner",),
        read_domains=("thought",),
        write_domains=("thought",),
    )

    transport = httpx.MockTransport(_make_memos_handler(pages))
    async with AsyncMemosClient("https://memos.example.test", "valid-memos-token", transport=transport) as client:
        first = await backfill_memos(client, owner="user:scarleast", gateway=gateway, policy=scarleast_policy)
        second = await backfill_memos(client, owner="user:scarleast", gateway=gateway, policy=scarleast_policy)

    assert first.as_counts() == {"created": 1, "updated": 0, "unchanged": 0, "skipped": 1}
    assert second.as_counts() == {"created": 0, "updated": 0, "unchanged": 1, "skipped": 1}

    own_hits = await gateway.search(scarleast_policy, query="running")
    assert len(own_hits.items) == 1
    assert own_hits.items[0].domain == "thought"
    assert own_hits.items[0].source_ref == "memos/prot-1"

    partner_hits = await gateway.search(partner_policy, query="running")
    assert partner_hits.items == []


@pytest.mark.asyncio
async def test_client_handles_null_optional_fields_from_protobuf_json() -> None:
    pages: dict[str | None, dict[str, Any]] = {
        None: {
            "memos": [
                {
                    "name": "memos/null-fields",
                    "creator": "users/scarleast",
                    "content": "Note with null optional fields",
                    "visibility": None,
                    "state": None,
                    "tags": None,
                    "attachments": None,
                }
            ],
            "nextPageToken": None,
        }
    }
    transport = httpx.MockTransport(_make_memos_handler(pages))
    async with AsyncMemosClient("https://memos.example.test", "valid-memos-token", transport=transport) as client:
        user, memos, skipped = await client.fetch_owned_normal_memos()

    assert user.name == "users/scarleast"
    assert skipped == 0
    assert len(memos) == 1
    assert memos[0].tags == []
    assert memos[0].state == "NORMAL"
    assert memos[0].visibility == "PRIVATE"
