"""Unit tests for Memos 26.x webhook parsing, signature verification, creator enforcement, and cascade delete."""

from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr

from personal_memory.auth import AuthenticationError, AuthorizationError, TokenPolicy
from personal_memory.db import GovernanceStore
from personal_memory.engine import FakeMemoryEngine
from personal_memory.memos_webhook import (
    WebhookCreatorMismatchError,
    WebhookPayloadError,
    WebhookSignatureError,
    handle_memos_webhook,
    normalize_activity_type,
    sign_standard_webhook,
)
from personal_memory.service import MemoryGateway


def _make_gateway(tmp_path: Path) -> MemoryGateway:
    store = GovernanceStore(tmp_path / "app.db")
    engine = FakeMemoryEngine()
    return MemoryGateway(store=store, engine=engine)


def _make_memos_policy(
    *,
    owner: str = "user:scarleast",
    memos_creator: str | None = "users/scarleast",
    webhook_secret: str | None = None,
) -> TokenPolicy:
    return TokenPolicy(
        id="memos-scarleast",
        secret=SecretStr("test-memos-webhook-token"),
        owners=(owner,),
        read_domains=(),
        write_domains=("thought",),
        memos_creator=memos_creator,
        webhook_secret=SecretStr(webhook_secret) if webhook_secret else None,
    )


def _make_read_policy(owner: str = "user:scarleast") -> TokenPolicy:
    return TokenPolicy(
        id="reader-scarleast",
        secret=SecretStr("test-reader-token"),
        owners=(owner,),
        read_domains=("thought",),
        write_domains=("thought",),
    )


@pytest.mark.parametrize(
    ("raw_type", "expected"),
    [
        ("memo.create", "create"),
        ("memo.created", "create"),
        ("memos.memo.create", "create"),
        ("memos.memo.created", "create"),
        ("memo.update", "update"),
        ("memo.updated", "update"),
        ("memos.memo.update", "update"),
        ("memos.memo.updated", "update"),
        ("memo.delete", "delete"),
        ("memo.deleted", "delete"),
        ("memos.memo.delete", "delete"),
        ("memos.memo.deleted", "delete"),
        ("MEMOS.MEMO.UPDATED", "update"),
        ("reaction.created", "unknown"),
        ("", "unknown"),
    ],
)
def test_normalize_activity_type(raw_type: str, expected: str) -> None:
    assert normalize_activity_type(raw_type) == expected


@pytest.mark.asyncio
async def test_webhook_create_idempotent_update_and_delete_cascade(tmp_path: Path) -> None:
    gateway = _make_gateway(tmp_path)
    policy = _make_memos_policy()
    read_policy = _make_read_policy()

    create_payload: dict[str, Any] = {
        "activityType": "memos.memo.created",
        "creator": "users/scarleast",
        "memo": {
            "name": "memos/abc123",
            "creator": "users/scarleast",
            "content": "First version of my thought about coffee #daily",
            "visibility": "PROTECTED",
            "state": "NORMAL",
            "tags": ["daily"],
            "createTime": "2026-12-23T08:00:00Z",
            "updateTime": "2026-12-23T08:00:00Z",
        },
    }

    res_create = await handle_memos_webhook(
        raw_body=json.dumps(create_payload).encode("utf-8"),
        policy=policy,
        gateway=gateway,
    )
    assert res_create.action == "create"
    assert res_create.status == "created"
    assert res_create.owner == "user:scarleast"
    assert res_create.domain == "thought"
    assert res_create.source_ref == "memos/abc123"
    assert len(res_create.memory_ids) == 1
    first_mid = res_create.memory_ids[0]

    # Duplicate delivery with identical content is idempotent -> unchanged
    res_dup = await handle_memos_webhook(
        raw_body=json.dumps(create_payload).encode("utf-8"),
        policy=policy,
        gateway=gateway,
    )
    assert res_dup.status == "unchanged"
    assert res_dup.memory_ids == [first_mid]

    # Update with legacy memo.update activityType replaces old memory
    update_payload = {
        "activityType": "memo.update",
        "memo": {
            "name": "memos/abc123",
            "creator": "users/scarleast",
            "content": "Updated reflection about pour-over coffee #daily #hobby",
            "visibility": "PROTECTED",
            "state": "NORMAL",
            "tags": ["daily", "hobby"],
            "createTime": "2026-12-23T08:00:00Z",
            "updateTime": "2026-12-23T09:00:00Z",
        },
    }
    res_update = await handle_memos_webhook(
        raw_body=json.dumps(update_payload).encode("utf-8"),
        policy=policy,
        gateway=gateway,
    )
    assert res_update.action == "update"
    assert res_update.status == "updated"
    assert res_update.deleted_memory_ids == [first_mid]
    assert len(res_update.memory_ids) == 1
    second_mid = res_update.memory_ids[0]
    assert second_mid != first_mid

    listed = await gateway.list_memories(read_policy, source_type="memos", source_ref="memos/abc123")
    assert len(listed) == 1
    assert listed[0].memory_id == second_mid
    assert listed[0].tags == ["daily", "hobby"]
    assert listed[0].metadata["visibility"] == "PROTECTED"

    # Delete event cascades deletion
    delete_payload = {
        "activityType": "memos.memo.deleted",
        "creator": "users/scarleast",
        "memo": {
            "name": "memos/abc123",
            "creator": "users/scarleast",
            "state": "NORMAL",
        },
    }
    res_delete = await handle_memos_webhook(
        raw_body=json.dumps(delete_payload).encode("utf-8"),
        policy=policy,
        gateway=gateway,
    )
    assert res_delete.action == "delete"
    assert res_delete.status == "deleted"
    assert res_delete.deleted_memory_ids == [second_mid]

    after_delete = await gateway.list_memories(read_policy, source_type="memos", source_ref="memos/abc123")
    assert after_delete == []


@pytest.mark.asyncio
async def test_webhook_archive_state_triggers_cascade_delete(tmp_path: Path) -> None:
    gateway = _make_gateway(tmp_path)
    policy = _make_memos_policy()
    read_policy = _make_read_policy()

    await handle_memos_webhook(
        raw_body={
            "activityType": "memo.create",
            "memo": {
                "name": "memos/arch1",
                "creator": "users/scarleast",
                "content": "Memo that will soon be archived",
                "state": "NORMAL",
            },
        },
        policy=policy,
        gateway=gateway,
    )
    assert len(await gateway.list_memories(read_policy)) == 1

    res_archive = await handle_memos_webhook(
        raw_body={
            "activityType": "memos.memo.updated",
            "memo": {
                "name": "memos/arch1",
                "creator": "users/scarleast",
                "content": "Memo that will soon be archived",
                "state": "ARCHIVED",
            },
        },
        policy=policy,
        gateway=gateway,
    )
    assert res_archive.action == "delete"
    assert res_archive.status == "deleted"
    assert len(res_archive.deleted_memory_ids) == 1
    assert await gateway.list_memories(read_policy) == []


@pytest.mark.asyncio
async def test_webhook_rejects_creator_mismatch_with_403_and_writes_nothing(tmp_path: Path) -> None:
    gateway = _make_gateway(tmp_path)
    policy = _make_memos_policy(owner="user:scarleast", memos_creator="users/scarleast")
    read_policy = _make_read_policy(owner="user:scarleast")

    partner_payload = {
        "activityType": "memos.memo.created",
        "creator": "users/partner",
        "memo": {
            "name": "memos/partner999",
            "creator": "users/partner",
            "content": "Partner memo must never enter scarleast memory",
            "visibility": "PROTECTED",
            "state": "NORMAL",
        },
    }

    with pytest.raises(WebhookCreatorMismatchError) as exc_info:
        await handle_memos_webhook(
            raw_body=json.dumps(partner_payload).encode("utf-8"),
            policy=policy,
            gateway=gateway,
        )
    assert isinstance(exc_info.value, AuthorizationError)
    assert await gateway.list_memories(read_policy) == []


@pytest.mark.asyncio
async def test_webhook_rejects_token_without_memos_creator_binding(tmp_path: Path) -> None:
    gateway = _make_gateway(tmp_path)
    unbound_policy = _make_memos_policy(memos_creator=None)

    with pytest.raises(AuthorizationError):
        await handle_memos_webhook(
            raw_body={
                "activityType": "memo.create",
                "memo": {
                    "name": "memos/x1",
                    "creator": "users/scarleast",
                    "content": "Should be rejected",
                    "state": "NORMAL",
                },
            },
            policy=unbound_policy,
            gateway=gateway,
        )


@pytest.mark.asyncio
async def test_standard_webhooks_signature_verification(tmp_path: Path) -> None:
    gateway = _make_gateway(tmp_path)
    raw_key = b"super-secret-signing-key-32bytes"
    whsec = "whsec_" + base64.b64encode(raw_key).decode("ascii")
    policy = _make_memos_policy(webhook_secret=whsec)

    body = json.dumps(
        {
            "activityType": "memos.memo.created",
            "memo": {
                "name": "memos/signed1",
                "creator": "users/scarleast",
                "content": "Signed webhook memo",
                "state": "NORMAL",
            },
        }
    ).encode("utf-8")

    fixed_now = 1_766_500_000
    headers = sign_standard_webhook(body, webhook_id="msg_123", webhook_timestamp=fixed_now, secret=whsec)

    res = await handle_memos_webhook(
        raw_body=body,
        headers=headers,
        policy=policy,
        gateway=gateway,
        now=fixed_now + 5,
    )
    assert res.status == "created"
    assert res.source_ref == "memos/signed1"

    # Tampered body fails signature check (401 AuthenticationError)
    with pytest.raises(WebhookSignatureError) as exc_info:
        await handle_memos_webhook(
            raw_body=body + b" ",
            headers=headers,
            policy=policy,
            gateway=gateway,
            now=fixed_now + 5,
        )
    assert isinstance(exc_info.value, AuthenticationError)

    # Expired timestamp fails signature check
    with pytest.raises(WebhookSignatureError):
        await handle_memos_webhook(
            raw_body=body,
            headers=headers,
            policy=policy,
            gateway=gateway,
            now=fixed_now + 600,
        )

    # Missing headers fail signature check
    with pytest.raises(WebhookSignatureError):
        await handle_memos_webhook(
            raw_body=body,
            headers={},
            policy=policy,
            gateway=gateway,
            now=fixed_now + 5,
        )


@pytest.mark.asyncio
async def test_webhook_unknown_activity_type_ignored_and_malformed_body_rejected(tmp_path: Path) -> None:
    gateway = _make_gateway(tmp_path)
    policy = _make_memos_policy()

    ignored = await handle_memos_webhook(
        raw_body={
            "activityType": "memos.reaction.created",
            "creator": "users/scarleast",
        },
        policy=policy,
        gateway=gateway,
    )
    assert ignored.action == "ignored"
    assert ignored.status == "ignored"

    with pytest.raises(WebhookPayloadError):
        await handle_memos_webhook(
            raw_body=b"{not-valid-json",
            policy=policy,
            gateway=gateway,
        )

    with pytest.raises(WebhookPayloadError):
        await handle_memos_webhook(
            raw_body={"activityType": "memo.create"},
            policy=policy,
            gateway=gateway,
        )


@pytest.mark.asyncio
async def test_webhook_protojson_enums_and_timestamps_compat(tmp_path: Path) -> None:
    gateway = _make_gateway(tmp_path)
    policy = TokenPolicy(
        id="memos-scarleast",
        secret=policy_secret if (policy_secret := _make_memos_policy().secret) else None,
        owners=("user:scarleast",),
        read_domains=(),
        write_domains=("thought", "work"),
        memos_creator="users/scarleast",
    )

    raw_created = {
        "url": "http://personal-memory:8000/v1/webhooks/memos?token=***",
        "activityType": "memos.memo.created",
        "creator": "users/scarleast",
        "memo": {
            "name": "memos/proto1",
            "creator": "users/scarleast",
            "content": "最近在梳理容器安全运行时采集链路与性能测试计划 #技术/安全",
            "visibility": 1,
            "state": 1,
            "tags": ["技术/安全"],
            "property": {},
            "create_time": {"seconds": 1798193396},
            "update_time": {"seconds": 1798193396, "nanos": 500000000},
        },
    }
    res_created = await handle_memos_webhook(raw_body=raw_created, policy=policy, gateway=gateway)
    assert res_created.status == "created"
    assert res_created.domain == "work"
    assert res_created.memory_ids

    from personal_memory.memos_webhook import parse_memos_webhook_payload

    parsed_created = parse_memos_webhook_payload(raw_created)
    assert parsed_created.memo is not None
    assert parsed_created.memo.visibility == "PRIVATE"
    assert parsed_created.memo.state == "NORMAL"
    assert parsed_created.memo.is_normal is True
    assert parsed_created.memo.create_time == "2026-12-25T10:09:56Z"
    assert parsed_created.memo.update_time == "2026-12-25T10:09:56.500000Z"

    parsed_protected = parse_memos_webhook_payload(
        {
            **raw_created,
            "memo": {**raw_created["memo"], "visibility": 2, "state": "1"},
        }
    )
    assert parsed_protected.memo is not None
    assert parsed_protected.memo.visibility == "PROTECTED"
    assert parsed_protected.memo.state == "NORMAL"

    parsed_public = parse_memos_webhook_payload(
        {
            **raw_created,
            "memo": {**raw_created["memo"], "visibility": 3, "state": 2},
        }
    )
    assert parsed_public.memo is not None
    assert parsed_public.memo.visibility == "PUBLIC"
    assert parsed_public.memo.state == "ARCHIVED"
    assert parsed_public.memo.is_normal is False

    res_archived = await handle_memos_webhook(
        raw_body={
            **raw_created,
            "activityType": "memos.memo.updated",
            "memo": {**raw_created["memo"], "state": 2},
        },
        policy=policy,
        gateway=gateway,
    )
    assert res_archived.action == "delete"
    assert res_archived.status == "deleted"
    assert res_archived.deleted_memory_ids == res_created.memory_ids
