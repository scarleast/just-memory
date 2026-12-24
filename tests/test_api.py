"""Offline HTTP REST API integration tests using FakeMemoryEngine and FastAPI TestClient."""

from __future__ import annotations

import base64
import io
import json
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from personal_memory.api import create_app
from personal_memory.auth import AuthPolicyService, TokenPolicy
from personal_memory.config import Settings
from personal_memory.db import GovernanceStore
from personal_memory.engine import EngineMemoryItem, FakeMemoryEngine
from personal_memory.memos_webhook import sign_standard_webhook
from personal_memory.s3_archive import S3ArchiveClient
from personal_memory.service import MemoryGateway

AGY_TOKEN = "tok-agy-scarleast-secret"
MEMOS_TOKEN = "tok-memos-scarleast-secret"
PARTNER_TOKEN = "tok-agy-partner-secret"
THOUGHT_ONLY_TOKEN = "tok-thought-only-secret"


@pytest.fixture()
def api_env(tmp_path: Path):
    store = GovernanceStore(tmp_path / "app.db")
    engine = FakeMemoryEngine()
    gateway = MemoryGateway(store=store, engine=engine)
    auth_service = AuthPolicyService(
        [
            TokenPolicy(
                id="agy-scarleast",
                secret=SecretStr(AGY_TOKEN),
                owners=("user:scarleast",),
                read_domains=("thought", "voice", "work"),
                write_domains=("thought", "voice", "work"),
            ),
            TokenPolicy(
                id="memos-scarleast",
                secret=SecretStr(MEMOS_TOKEN),
                owners=("user:scarleast",),
                read_domains=(),
                write_domains=("thought",),
                memos_creator="users/scarleast",
            ),
            TokenPolicy(
                id="thought-only",
                secret=SecretStr(THOUGHT_ONLY_TOKEN),
                owners=("user:scarleast",),
                read_domains=("thought",),
                write_domains=("thought",),
            ),
            TokenPolicy(
                id="agy-partner",
                secret=SecretStr(PARTNER_TOKEN),
                owners=("user:partner",),
                read_domains=("thought", "voice"),
                write_domains=("thought", "voice"),
            ),
        ]
    )
    app = create_app(gateway=gateway, auth_service=auth_service, enable_mcp=False)
    with TestClient(app) as client:
        yield client, gateway, store, engine
    store.close()


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_health_is_unauthenticated(api_env) -> None:
    client, *_ = api_env
    resp = client.get("/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["service"] == "personal-memory"


def test_unauthenticated_requests_return_401(api_env) -> None:
    client, *_ = api_env
    assert client.post("/v1/memories/search", json={"query": "coffee"}).status_code == 401
    bad_auth = client.post(
        "/v1/memories/search",
        headers={"Authorization": "Bearer wrong"},
        json={"query": "coffee"},
    )
    assert bad_auth.status_code == 401
    bad_ingest = client.post(
        "/v1/memories/ingest",
        json={"source_type": "manual", "source_ref": "m1", "text": "hi"},
    )
    assert bad_ingest.status_code == 401
    assert client.get("/v1/memories").status_code == 401
    assert client.patch("/v1/memories/mem_1", json={"content": "new"}).status_code == 401
    assert client.delete("/v1/memories/mem_1").status_code == 401
    assert client.delete("/v1/sources/memos/memos/abc").status_code == 401
    assert client.post("/v1/webhooks/memos", json={}).status_code == 401


def test_ingest_search_list_update_delete_roundtrip(api_env) -> None:
    client, *_ = api_env

    # Ingest generic memory
    ingest_resp = client.post(
        "/v1/memories/ingest",
        headers=_auth(AGY_TOKEN),
        json={
            "source_type": "memos",
            "source_ref": "memos/note-1",
            "text": "Weekend plan: hike Fragrant Hills and drink pour-over coffee.",
            "tags": ["weekend", "coffee"],
            "recorded_at": "2026-04-12T09:00:00+08:00",
        },
    )
    assert ingest_resp.status_code == 200
    ingested = ingest_resp.json()
    assert ingested["status"] == "created"
    assert ingested["owner"] == "user:scarleast"
    assert ingested["domain"] == "thought"
    assert len(ingested["memory_ids"]) == 1
    mem_id = ingested["memory_ids"][0]

    # Idempotent re-ingest returns unchanged
    repeat_resp = client.post(
        "/v1/memories/ingest",
        headers=_auth(AGY_TOKEN),
        json={
            "source_type": "memos",
            "source_ref": "memos/note-1",
            "text": "Weekend plan: hike Fragrant Hills and drink pour-over coffee.",
            "tags": ["weekend", "coffee"],
            "recorded_at": "2026-04-12T09:00:00+08:00",
        },
    )
    assert repeat_resp.status_code == 200
    assert repeat_resp.json()["status"] == "unchanged"

    # Search using top_k alias
    search_resp = client.post(
        "/v1/memories/search",
        headers=_auth(AGY_TOKEN),
        json={"query": "Fragrant Hills coffee", "domains": ["thought"], "top_k": 5},
    )
    assert search_resp.status_code == 200
    search_data = search_resp.json()
    assert search_data["owner"] == "user:scarleast"
    assert search_data["domains"] == ["thought"]
    assert len(search_data["items"]) == 1
    assert search_data["items"][0]["memory_id"] == mem_id
    assert search_data["items"][0]["source_ref"] == "memos/note-1"
    assert search_data["items"][0]["domain"] == "thought"
    assert search_data["items"][0]["score"] is not None

    # List filtered by source_type and domain
    list_resp = client.get(
        "/v1/memories",
        headers=_auth(AGY_TOKEN),
        params={"domain": "thought", "source_type": "memos", "source_ref": "memos/note-1"},
    )
    assert list_resp.status_code == 200
    list_data = list_resp.json()
    assert list_data["count"] == 1
    assert list_data["items"][0]["memory_id"] == mem_id

    # PATCH update individual memory
    patch_resp = client.patch(
        f"/v1/memories/{mem_id}",
        headers=_auth(AGY_TOKEN),
        json={"content": "Updated plan: jog 5km at Olympic Forest Park."},
    )
    assert patch_resp.status_code == 200
    assert patch_resp.json()["content"] == "Updated plan: jog 5km at Olympic Forest Park."

    # DELETE individual memory
    del_resp = client.delete(f"/v1/memories/{mem_id}", headers=_auth(AGY_TOKEN))
    assert del_resp.status_code == 200
    assert del_resp.json()["deleted"] is True
    assert del_resp.json()["deleted_memory_ids"] == [mem_id]

    # Deleting/updating nonexistent memory returns 404
    assert client.patch(f"/v1/memories/{mem_id}", headers=_auth(AGY_TOKEN), json={"content": "x"}).status_code == 404
    assert client.delete(f"/v1/memories/{mem_id}", headers=_auth(AGY_TOKEN)).status_code == 404


def test_authorization_errors_return_403(api_env) -> None:
    client, *_ = api_env

    # Seed one memory in voice domain for user:scarleast
    seed = client.post(
        "/v1/memories/ingest",
        headers=_auth(AGY_TOKEN),
        json={
            "source_type": "manual",
            "source_ref": "manual/v1",
            "domain": "voice",
            "text": "Private voice note for scarleast.",
        },
    )
    assert seed.status_code == 200
    voice_mem_id = seed.json()["memory_ids"][0]

    # Write-only token cannot search or list
    assert client.post("/v1/memories/search", headers=_auth(MEMOS_TOKEN), json={"query": "voice"}).status_code == 403
    assert client.get("/v1/memories", headers=_auth(MEMOS_TOKEN)).status_code == 403

    # Cross-domain read blocked
    assert (
        client.post(
            "/v1/memories/search",
            headers=_auth(THOUGHT_ONLY_TOKEN),
            json={"query": "voice", "domains": ["voice"]},
        ).status_code
        == 403
    )

    # Cross-domain write/update/delete blocked
    assert (
        client.patch(
            f"/v1/memories/{voice_mem_id}",
            headers=_auth(THOUGHT_ONLY_TOKEN),
            json={"content": "tampered"},
        ).status_code
        == 403
    )
    assert client.delete(f"/v1/memories/{voice_mem_id}", headers=_auth(THOUGHT_ONLY_TOKEN)).status_code == 403

    # Cross-owner access blocked
    assert (
        client.post(
            "/v1/memories/search",
            headers=_auth(PARTNER_TOKEN),
            json={"query": "voice", "owner": "user:scarleast"},
        ).status_code
        == 403
    )
    assert client.delete(f"/v1/memories/{voice_mem_id}", headers=_auth(PARTNER_TOKEN)).status_code == 403


def test_anker_voice_ingest_validation_and_source_cascade_delete(api_env) -> None:
    client, _, store, _ = api_env

    # Invalid anker_voice payload (bad recording_kind and missing recorded_at) -> 422, nothing saved
    bad_resp = client.post(
        "/v1/memories/ingest",
        headers=_auth(AGY_TOKEN),
        json={
            "source_type": "anker_voice",
            "source_ref": "lark:doxcnInvalid",
            "voice_payload": {
                "source_ref": "lark:doxcnInvalid",
                "recording_kind": "podcast",
                "title": "Bad",
                "summary": "Missing recorded_at",
            },
        },
    )
    assert bad_resp.status_code == 422
    assert store.get_ingestion_by_source("user:scarleast", "anker_voice", "lark:doxcnInvalid") is None

    # Generic ingest missing text -> 422
    missing_text = client.post(
        "/v1/memories/ingest",
        headers=_auth(AGY_TOKEN),
        json={"source_type": "manual", "source_ref": "manual/empty"},
    )
    assert missing_text.status_code == 422

    # Valid dialogue voice payload with speaker separation and raw_ref
    voice_resp = client.post(
        "/v1/memories/ingest",
        headers=_auth(AGY_TOKEN),
        json={
            "source_type": "anker_voice",
            "source_ref": "lark:doxcnDialogue001",
            "voice_payload": {
                "source_ref": "lark:doxcnDialogue001",
                "recorded_at": "2026-04-12T21:15:00+08:00",
                "recording_kind": "dialogue",
                "title": "五一假期讨论",
                "summary": "讨论五一去海边还是去川西。",
                "participants": ["我", "伴侣"],
                "my_points": ["我倾向去海边休息"],
                "other_points": ["伴侣：想去川西看雪山"],
                "decisions_and_todos": ["周三前查机票"],
                "tags": ["travel"],
                "raw_ref": {
                    "provider": "lark",
                    "doc_token": "doxcnDialogue001",
                    "url": "https://feishu.cn/docx/doxcnDialogue001",
                },
            },
        },
    )
    assert voice_resp.status_code == 200
    vdata = voice_resp.json()
    assert vdata["status"] == "created"
    assert vdata["domain"] == "voice"
    assert len(vdata["memory_ids"]) == 1

    # Search preserves speaker attribution and raw_ref
    search_resp = client.post(
        "/v1/memories/search",
        headers=_auth(AGY_TOKEN),
        json={"query": "五一假期 海边 川西", "domains": ["voice"]},
    )
    assert search_resp.status_code == 200
    items = search_resp.json()["items"]
    assert len(items) == 1
    assert "[本人] 我倾向去海边休息" in items[0]["content"]
    assert "[他人] 伴侣：想去川西看雪山" in items[0]["content"]
    assert items[0]["raw_ref"] == {
        "provider": "lark",
        "doc_token": "doxcnDialogue001",
        "url": "https://feishu.cn/docx/doxcnDialogue001",
    }
    assert items[0]["recorded_at"] == "2026-04-12T21:15:00+08:00"

    # Source cascade delete using path parameter with colon and slash support
    del_src = client.delete(
        "/v1/sources/anker_voice/lark:doxcnDialogue001",
        headers=_auth(AGY_TOKEN),
    )
    assert del_src.status_code == 200
    assert del_src.json()["deleted"] is True
    assert del_src.json()["deleted_memory_ids"] == vdata["memory_ids"]

    # Subsequent search returns empty
    after_resp = client.post(
        "/v1/memories/search",
        headers=_auth(AGY_TOKEN),
        json={"query": "五一假期", "domains": ["voice"]},
    )
    assert after_resp.status_code == 200
    assert after_resp.json()["items"] == []


def test_memos_webhook_query_token_creator_check_and_cascade(api_env) -> None:
    client, _, _, _ = api_env

    create_payload = {
        "activityType": "memos.memo.created",
        "creator": "users/scarleast",
        "memo": {
            "name": "memos/wh-101",
            "creator": "users/scarleast",
            "content": "Testing real-time webhook sync with coffee beans.",
            "state": "NORMAL",
            "visibility": "PRIVATE",
            "tags": ["coffee"],
            "createTime": "2026-04-12T10:00:00Z",
        },
    }

    # Query-string ?token= auth works for Memos UI compatibility
    resp = client.post(f"/v1/webhooks/memos?token={MEMOS_TOKEN}", json=create_payload)
    assert resp.status_code == 200
    body = resp.json()
    assert body["action"] == "create"
    assert body["status"] == "created"
    assert body["owner"] == "user:scarleast"
    assert body["domain"] == "thought"
    assert len(body["memory_ids"]) == 1

    # Creator mismatch is rejected with 403 and writes nothing
    spoofed_payload = {
        "activityType": "memos.memo.created",
        "creator": "users/partner",
        "memo": {
            "name": "memos/wh-spoof",
            "creator": "users/partner",
            "content": "Partner private memo must never enter scarleast namespace.",
            "state": "NORMAL",
        },
    }
    spoof_resp = client.post("/v1/webhooks/memos", headers=_auth(MEMOS_TOKEN), json=spoofed_payload)
    assert spoof_resp.status_code == 403

    # Archive event (state=ARCHIVED) cascade-deletes derived memories
    archive_payload = {
        "activityType": "memos.memo.updated",
        "creator": "users/scarleast",
        "memo": {
            "name": "memos/wh-101",
            "creator": "users/scarleast",
            "content": "Testing real-time webhook sync with coffee beans.",
            "state": "ARCHIVED",
        },
    }
    arch_resp = client.post("/v1/webhooks/memos", headers=_auth(MEMOS_TOKEN), json=archive_payload)
    assert arch_resp.status_code == 200
    assert arch_resp.json()["status"] == "deleted"
    assert arch_resp.json()["deleted_memory_ids"] == body["memory_ids"]


def test_memos_webhook_standard_signature_verification(tmp_path: Path) -> None:
    store = GovernanceStore(tmp_path / "sig.db")
    engine = FakeMemoryEngine()
    gateway = MemoryGateway(store=store, engine=engine)
    whsec = "whsec_" + base64.b64encode(b"super-secret-signing-key").decode("ascii")
    auth_service = AuthPolicyService(
        [
            TokenPolicy(
                id="memos-scarleast",
                secret=SecretStr(MEMOS_TOKEN),
                owners=("user:scarleast",),
                read_domains=(),
                write_domains=("thought",),
                memos_creator="users/scarleast",
                webhook_secret=SecretStr(whsec),
            )
        ]
    )
    app = create_app(gateway=gateway, auth_service=auth_service, enable_mcp=False)
    payload_bytes = json.dumps(
        {
            "activityType": "memo.create",
            "memo": {
                "name": "memos/signed-1",
                "creator": "users/scarleast",
                "content": "Signed memo event.",
                "state": "NORMAL",
            },
        }
    ).encode("utf-8")

    with TestClient(app) as client:
        # Missing signature -> 401
        missing_sig = client.post(
            f"/v1/webhooks/memos?token={MEMOS_TOKEN}",
            content=payload_bytes,
            headers={"Content-Type": "application/json"},
        )
        assert missing_sig.status_code == 401

        # Valid signature -> 200
        sig_headers = sign_standard_webhook(
            payload_bytes,
            webhook_id="msg_1",
            webhook_timestamp=int(time.time()),
            secret=whsec,
        )
        valid_resp = client.post(
            f"/v1/webhooks/memos?token={MEMOS_TOKEN}",
            content=payload_bytes,
            headers={"Content-Type": "application/json", **sig_headers},
        )
        assert valid_resp.status_code == 200
        assert valid_resp.json()["status"] == "created"
    store.close()


def test_source_delete_with_slash_path_and_list_pagination_and_solo_memo(api_env) -> None:
    client, *_ = api_env

    # Ingest two memos and one lightweight solo_memo voice record
    m1 = client.post(
        "/v1/memories/ingest",
        headers=_auth(AGY_TOKEN),
        json={"source_type": "memos", "source_ref": "memos/path/1", "text": "First memo with slash source_ref."},
    )
    assert m1.status_code == 200
    m2 = client.post(
        "/v1/memories/ingest",
        headers=_auth(AGY_TOKEN),
        json={"source_type": "memos", "source_ref": "memos/path/2", "text": "Second memo with slash source_ref."},
    )
    assert m2.status_code == 200
    solo = client.post(
        "/v1/memories/ingest",
        headers=_auth(AGY_TOKEN),
        json={
            "source_type": "anker_voice",
            "source_ref": "lark:doxcnSolo1",
            "voice_payload": {
                "source_ref": "lark:doxcnSolo1",
                "recorded_at": "2026-04-12T08:40:00+08:00",
                "recording_kind": "solo_memo",
                "title": "Morning solo memo",
                "summary": "Keep v1 focused on durable ingestion and replay.",
            },
        },
    )
    assert solo.status_code == 200
    assert solo.json()["domain"] == "voice"

    # Multi-domain filter + pagination
    page1 = client.get(
        "/v1/memories",
        headers=_auth(AGY_TOKEN),
        params=[("domain", "thought"), ("domain", "voice"), ("limit", "2"), ("offset", "0")],
    )
    assert page1.status_code == 200
    assert page1.json()["count"] == 2
    page2 = client.get(
        "/v1/memories",
        headers=_auth(AGY_TOKEN),
        params={"domain": "thought,voice", "limit": 2, "offset": 2},
    )
    assert page2.status_code == 200
    assert page2.json()["count"] == 1

    # DELETE /v1/sources/{source_type}/{source_ref:path} handles embedded slashes
    del_slash = client.delete("/v1/sources/memos/memos/path/1", headers=_auth(AGY_TOKEN))
    assert del_slash.status_code == 200
    assert del_slash.json()["deleted"] is True
    assert del_slash.json()["source_ref"] == "memos/path/1"
    assert del_slash.json()["deleted_memory_ids"] == m1.json()["memory_ids"]


def test_memos_webhook_per_token_secret_precedence_over_global_setting(tmp_path: Path) -> None:
    store = GovernanceStore(tmp_path / "precedence.db")
    engine = FakeMemoryEngine()
    gateway = MemoryGateway(store=store, engine=engine)
    global_whsec = "whsec_" + base64.b64encode(b"global-fallback-secret-key").decode("ascii")
    per_token_whsec = "whsec_" + base64.b64encode(b"scarleast-per-token-secret").decode("ascii")
    partner_memos_token = "tok-memos-partner-secret"

    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        data_dir=tmp_path / "data",
        memos_webhook_secret=SecretStr(global_whsec),
    )
    auth_service = AuthPolicyService(
        [
            TokenPolicy(
                id="memos-scarleast",
                secret=SecretStr(MEMOS_TOKEN),
                owners=("user:scarleast",),
                read_domains=(),
                write_domains=("thought",),
                memos_creator="users/scarleast",
                webhook_secret=SecretStr(per_token_whsec),
            ),
            TokenPolicy(
                id="memos-partner",
                secret=SecretStr(partner_memos_token),
                owners=("user:partner",),
                read_domains=(),
                write_domains=("thought",),
                memos_creator="users/partner",
            ),
        ]
    )
    app = create_app(gateway=gateway, auth_service=auth_service, settings=settings, enable_mcp=False)

    scarleast_body = json.dumps(
        {
            "activityType": "memo.create",
            "memo": {
                "name": "memos/per-token-1",
                "creator": "users/scarleast",
                "content": "Signed with per-token secret.",
                "state": "NORMAL",
            },
        }
    ).encode("utf-8")
    partner_body = json.dumps(
        {
            "activityType": "memo.create",
            "memo": {
                "name": "memos/global-fallback-1",
                "creator": "users/partner",
                "content": "Signed with global fallback secret.",
                "state": "NORMAL",
            },
        }
    ).encode("utf-8")

    with TestClient(app) as client:
        # Global secret MUST be rejected when per-token policy.webhook_secret is configured
        wrong_sig = sign_standard_webhook(
            scarleast_body,
            webhook_id="msg_wrong",
            webhook_timestamp=int(time.time()),
            secret=global_whsec,
        )
        assert (
            client.post(
                f"/v1/webhooks/memos?token={MEMOS_TOKEN}",
                content=scarleast_body,
                headers={"Content-Type": "application/json", **wrong_sig},
            ).status_code
            == 401
        )

        # Per-token secret succeeds
        right_sig = sign_standard_webhook(
            scarleast_body,
            webhook_id="msg_right",
            webhook_timestamp=int(time.time()),
            secret=per_token_whsec,
        )
        ok_resp = client.post(
            f"/v1/webhooks/memos?token={MEMOS_TOKEN}",
            content=scarleast_body,
            headers={"Content-Type": "application/json", **right_sig},
        )
        assert ok_resp.status_code == 200
        assert ok_resp.json()["status"] == "created"

        # Token without per-token webhook_secret falls back to global settings.memos_webhook_secret
        fallback_sig = sign_standard_webhook(
            partner_body,
            webhook_id="msg_fallback",
            webhook_timestamp=int(time.time()),
            secret=global_whsec,
        )
        fallback_resp = client.post(
            f"/v1/webhooks/memos?token={partner_memos_token}",
            content=partner_body,
            headers={"Content-Type": "application/json", **fallback_sig},
        )
        assert fallback_resp.status_code == 200
        assert fallback_resp.json()["owner"] == "user:partner"
    store.close()


class _FakeS3Client:
    def __init__(self, objects: dict[tuple[str, str], bytes]) -> None:
        self.objects = dict(objects)
        self.get_calls: list[tuple[str, str]] = []

    def get_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        self.get_calls.append((Bucket, Key))
        data = self.objects[(Bucket, Key)]
        return {"Body": io.BytesIO(data)}


def test_v1_1_extracted_facts_advanced_search_and_unified_list(api_env) -> None:
    client, _, _, engine = api_env

    # Conflicting extracted_facts + text -> 422
    conflict = client.post(
        "/v1/memories/ingest",
        headers=_auth(AGY_TOKEN),
        json={
            "source_type": "agent",
            "source_ref": "agent/conflict",
            "text": "raw text",
            "extracted_facts": ["fact 1"],
        },
    )
    assert conflict.status_code == 422

    # Valid extracted_facts + language -> 200 created, then unchanged
    ext = client.post(
        "/v1/memories/ingest",
        headers=_auth(AGY_TOKEN),
        json={
            "source_type": "agent",
            "source_ref": "agent/1",
            "domain": "thought",
            "extracted_facts": ["偏好深烘咖啡", "计划周六慢跑"],
            "language": "zh-Hans",
        },
    )
    assert ext.status_code == 200
    ext_body = ext.json()
    assert ext_body["status"] == "created"
    assert len(ext_body["memory_ids"]) == 2
    assert engine.last_add_extracted_kwargs["language"] == "zh-Hans"

    ext_again = client.post(
        "/v1/memories/ingest",
        headers=_auth(AGY_TOKEN),
        json={
            "source_type": "agent",
            "source_ref": "agent/1",
            "domain": "thought",
            "extracted_facts": ["偏好深烘咖啡", "计划周六慢跑"],
            "language": "zh-Hans",
        },
    )
    assert ext_again.status_code == 200
    assert ext_again.json()["status"] == "unchanged"

    # Seed an L6 schema node to test engine-layer unified list
    engine.seed_item(
        EngineMemoryItem(
            memory_id="mem_schema_1",
            content="User consistently prefers specialty coffee.",
            owner="user:scarleast",
            domain="thought",
            layer="l6_schema",
            status="active",
            evolution=[{"event": "CREATE", "content": "User consistently prefers specialty coffee."}],
        )
    )

    # Advanced search params + layer returned
    adv_search = client.post(
        "/v1/memories/search",
        headers=_auth(AGY_TOKEN),
        json={
            "query": "咖啡",
            "domains": ["thought"],
            "search_mode": "agentic",
            "intention_limit": 3,
            "created_after": "2020-01-01T00:00:00+08:00",
            "layers": ["l2_fact", "l6_schema"],
            "queries": ["深烘咖啡"],
            "rerank": False,
        },
    )
    assert adv_search.status_code == 200
    search_items = adv_search.json()["items"]
    assert len(search_items) >= 1
    assert all(item["layer"] in {"l2_fact", "l6_schema"} for item in search_items)
    assert engine.last_search_kwargs["search_mode"] == "agentic"
    assert engine.last_search_kwargs["intention_limit"] == 3
    assert engine.last_search_kwargs["rerank"] is False

    # Invalid layer -> 422
    bad_layer = client.post(
        "/v1/memories/search",
        headers=_auth(AGY_TOKEN),
        json={"query": "咖啡", "layers": ["l9_unknown"]},
    )
    assert bad_layer.status_code == 422

    # Unified GET /v1/memories engine-layer path
    eng_list = client.get(
        "/v1/memories",
        headers=_auth(AGY_TOKEN),
        params={"layers": "l6_schema", "statuses": "active", "with_evolution": "true"},
    )
    assert eng_list.status_code == 200
    eng_items = eng_list.json()["items"]
    assert len(eng_items) == 1
    assert eng_items[0]["memory_id"] == "mem_schema_1"
    assert eng_items[0]["layer"] == "l6_schema"
    assert eng_items[0]["status"] == "active"
    assert eng_items[0]["evolution"] is not None


def test_v1_1_cognition_observability_route_precedence_and_preconditions(tmp_path: Path) -> None:
    store = GovernanceStore(tmp_path / "v11.db")
    engine = FakeMemoryEngine(mode="pro", enable_graph=False)
    engine.set_profile(
        "user:scarleast",
        profile={"summary": "Engineer in Chengdu"},
        basic_info=[{"memory_id": "l0_1", "content": "Lives in Chengdu"}],
    )
    gateway = MemoryGateway(store=store, engine=engine)
    auth_service = AuthPolicyService(
        [
            TokenPolicy(
                id="agy-scarleast",
                secret=SecretStr(AGY_TOKEN),
                owners=("user:scarleast",),
                read_domains=("thought", "voice"),
                write_domains=("thought", "voice"),
            ),
            TokenPolicy(
                id="thought-only",
                secret=SecretStr(THOUGHT_ONLY_TOKEN),
                owners=("user:scarleast",),
                read_domains=("thought",),
                write_domains=("thought",),
            ),
            TokenPolicy(
                id="memos-scarleast",
                secret=SecretStr(MEMOS_TOKEN),
                owners=("user:scarleast",),
                read_domains=(),
                write_domains=("thought",),
                memos_creator="users/scarleast",
            ),
        ]
    )
    app = create_app(gateway=gateway, auth_service=auth_service, enable_mcp=False)

    with TestClient(app) as client:
        # Ingest + update one thought memory and one voice memory
        t_res = client.post(
            "/v1/memories/ingest",
            headers=_auth(AGY_TOKEN),
            json={"source_type": "memos", "source_ref": "memos/h1", "text": "Initial thought"},
        )
        t_id = t_res.json()["memory_ids"][0]
        client.patch(f"/v1/memories/{t_id}", headers=_auth(AGY_TOKEN), json={"content": "Updated thought"})

        v_res = client.post(
            "/v1/memories/ingest",
            headers=_auth(AGY_TOKEN),
            json={"source_type": "manual", "source_ref": "voice/v1", "domain": "voice", "text": "Voice note"},
        )
        v_id = v_res.json()["memory_ids"][0]

        # Profile: 200 authorized, 403 write-only
        prof = client.get("/v1/memories/profile", headers=_auth(AGY_TOKEN))
        assert prof.status_code == 200
        assert prof.json()["profile"] == {"summary": "Engineer in Chengdu"}
        assert len(prof.json()["basic_info"]) == 1
        assert client.get("/v1/memories/profile", headers=_auth(MEMOS_TOKEN)).status_code == 403

        # Stats: 200 scoped to read_domains, 403 write-only
        stats_full = client.get("/v1/memories/stats", headers=_auth(AGY_TOKEN))
        assert stats_full.status_code == 200
        assert stats_full.json()["active_records"] == 2
        stats_thought = client.get("/v1/memories/stats", headers=_auth(THOUGHT_ONLY_TOKEN))
        assert stats_thought.status_code == 200
        assert list(stats_thought.json()["by_domain"].keys()) == ["thought"]
        assert client.get("/v1/memories/stats", headers=_auth(MEMOS_TOKEN)).status_code == 403

        # Static route GET /v1/memories/history vs parameterized GET /v1/memories/{id}/history
        recent = client.get("/v1/memories/history", headers=_auth(AGY_TOKEN), params={"limit": 10})
        assert recent.status_code == 200
        assert len(recent.json()["entries"]) >= 2
        denied_hist = client.get(
            "/v1/memories/history",
            headers=_auth(THOUGHT_ONLY_TOKEN),
            params={"domain": "voice"},
        )
        assert denied_hist.status_code == 403
        assert client.get("/v1/memories/history", headers=_auth(MEMOS_TOKEN)).status_code == 403

        single_hist = client.get(f"/v1/memories/{t_id}/history", headers=_auth(AGY_TOKEN))
        assert single_hist.status_code == 200
        assert [e["event"] for e in single_hist.json()["entries"]] == ["ADD", "UPDATE"]
        assert client.get(f"/v1/memories/{v_id}/history", headers=_auth(THOUGHT_ONLY_TOKEN)).status_code == 403
        assert client.get("/v1/memories/does_not_exist/history", headers=_auth(AGY_TOKEN)).status_code == 404

        # Preconditions in pro + enable_graph=False -> 409 Conflict
        ev_pro = client.post("/v1/memories/evolve", headers=_auth(AGY_TOKEN), json={"domain": "thought"})
        assert ev_pro.status_code == 409
        sw_pro = client.post("/v1/memories/sweep", headers=_auth(AGY_TOKEN), json={"domains": ["thought"]})
        assert sw_pro.status_code == 409
        assert client.post("/v1/memories/graph/build", headers=_auth(AGY_TOKEN), json={}).status_code == 409

        # Policy check runs before precondition -> 403 on unauthorized domain
        assert (
            client.post("/v1/memories/evolve", headers=_auth(THOUGHT_ONLY_TOKEN), json={"domain": "voice"}).status_code
            == 403
        )

        # Flip fake engine to ultra + enable_graph=True -> 200 OK
        engine.mode = "ultra"
        engine.enable_graph = True
        ev = client.post(
            "/v1/memories/evolve",
            headers=_auth(AGY_TOKEN),
            json={"domain": "thought", "max_batches": 2, "language": "zh-Hans"},
        )
        assert ev.status_code == 200
        assert ev.json()["success"] is True

        sw = client.post(
            "/v1/memories/sweep",
            headers=_auth(AGY_TOKEN),
            json={"domains": ["thought", "voice"], "language": "zh-Hans"},
        )
        assert sw.status_code == 200
        assert sw.json()["domains"] == ["thought", "voice"]

        gb = client.post(
            "/v1/memories/graph/build",
            headers=_auth(AGY_TOKEN),
            json={"domain": "thought", "limit": 500, "clear_first": True},
        )
        assert gb.status_code == 200
        assert gb.json()["success"] is True
        assert gb.json()["memories_scanned"] >= 1

        # Archive endpoint returns 503 when S3 is unconfigured
        no_s3 = client.get(
            "/v1/archives/text",
            headers=_auth(AGY_TOKEN),
            params={"uri": "s3://personal-memory/voice/demo.md"},
        )
        assert no_s3.status_code == 503
    store.close()


def test_v1_1_archive_text_ownership_verification(tmp_path: Path) -> None:
    store = GovernanceStore(tmp_path / "archive.db")
    engine = FakeMemoryEngine()
    md_key = "voice/2026/10/2026-10-13_084954_demo.md"
    md_uri = f"s3://personal-memory/{md_key}"
    fake_s3 = _FakeS3Client(
        {
            ("personal-memory", md_key): "# 归档正文\n\n- 原文内容".encode(),
            ("personal-memory", "secrets/private.txt"): b"TOP SECRET",
        }
    )
    s3_archive = S3ArchiveClient(client=fake_s3, bucket="personal-memory", prefix="voice")
    gateway = MemoryGateway(store=store, engine=engine, s3_archive=s3_archive)
    auth_service = AuthPolicyService(
        [
            TokenPolicy(
                id="agy-scarleast",
                secret=SecretStr(AGY_TOKEN),
                owners=("user:scarleast",),
                read_domains=("thought", "voice"),
                write_domains=("thought", "voice"),
            ),
            TokenPolicy(
                id="thought-only",
                secret=SecretStr(THOUGHT_ONLY_TOKEN),
                owners=("user:scarleast",),
                read_domains=("thought",),
                write_domains=("thought",),
            ),
            TokenPolicy(
                id="agy-partner",
                secret=SecretStr(PARTNER_TOKEN),
                owners=("user:partner",),
                read_domains=("thought", "voice"),
                write_domains=("thought", "voice"),
            ),
        ]
    )
    app = create_app(gateway=gateway, auth_service=auth_service, enable_mcp=False)

    with TestClient(app) as client:
        # Ingest a voice record linked to md_uri
        ing = client.post(
            "/v1/memories/ingest",
            headers=_auth(AGY_TOKEN),
            json={
                "source_type": "anker_voice",
                "source_ref": "lark:minute:demo",
                "voice_payload": {
                    "source_ref": "lark:minute:demo",
                    "recorded_at": "2026-10-13T08:49:54+08:00",
                    "recording_kind": "solo_memo",
                    "title": "归档测试",
                    "summary": "测试跨主机归档回查。",
                    "raw_ref": {"provider": "s3", "doc_token": md_key, "url": md_uri},
                },
            },
        )
        assert ing.status_code == 200

        # Arbitrary unlinked key, foreign bucket, wrong domain, wrong owner -> ALL 403 with ZERO S3 calls!
        assert (
            client.get(
                "/v1/archives/text",
                headers=_auth(AGY_TOKEN),
                params={"uri": "s3://personal-memory/secrets/private.txt"},
            ).status_code
            == 403
        )
        assert (
            client.get(
                "/v1/archives/text",
                headers=_auth(AGY_TOKEN),
                params={"uri": "s3://other-bucket/voice/demo.md"},
            ).status_code
            == 403
        )
        denied_domain_arch = client.get(
            "/v1/archives/text",
            headers=_auth(THOUGHT_ONLY_TOKEN),
            params={"uri": md_uri},
        )
        assert denied_domain_arch.status_code == 403
        assert client.get("/v1/archives/text", headers=_auth(PARTNER_TOKEN), params={"uri": md_uri}).status_code == 403
        assert fake_s3.get_calls == []

        # Authorized owner + voice read_domain -> 200 (both s3:// URI and bare key)
        ok_uri = client.get("/v1/archives/text", headers=_auth(AGY_TOKEN), params={"uri": md_uri})
        assert ok_uri.status_code == 200
        assert ok_uri.json()["content"] == "# 归档正文\n\n- 原文内容"
        assert ok_uri.json()["source_ref"] == "lark:minute:demo"

        ok_key = client.get("/v1/archives/text", headers=_auth(AGY_TOKEN), params={"uri": md_key})
        assert ok_key.status_code == 200
        assert ok_key.json()["uri"] == md_uri
    store.close()
