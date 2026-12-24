"""Integration tests for the mounted remote Streamable HTTP MCP server (/mcp)."""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client
from pydantic import SecretStr

from personal_memory.api import create_app
from personal_memory.auth import AuthPolicyService, TokenPolicy
from personal_memory.db import GovernanceStore
from personal_memory.engine import EngineMemoryItem, FakeMemoryEngine
from personal_memory.s3_archive import S3ArchiveClient
from personal_memory.service import MemoryGateway

AGY_TOKEN = "mcp-tok-agy-scarleast"
WRITE_ONLY_TOKEN = "mcp-tok-memos-scarleast"
THOUGHT_ONLY_TOKEN = "mcp-tok-thought-only"
PARTNER_TOKEN = "mcp-tok-agy-partner"


def _build_mcp_app(tmp_path: Path, *, mode: str = "pro", s3_archive: S3ArchiveClient | None = None):
    store = GovernanceStore(tmp_path / "mcp.db")
    engine = FakeMemoryEngine(mode=mode)
    gateway = MemoryGateway(store=store, engine=engine, s3_archive=s3_archive)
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
                secret=SecretStr(WRITE_ONLY_TOKEN),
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
    app = create_app(gateway=gateway, auth_service=auth_service, enable_mcp=True)
    return app, gateway, store, engine


def _extract_tool_payload(call_result: Any) -> dict[str, Any]:
    if getattr(call_result, "structured_content", None) is not None:
        return dict(call_result.structured_content)
    text_blocks = [getattr(block, "text", "") for block in call_result.content]
    combined = "\n".join(t for t in text_blocks if t)
    return json.loads(combined)


def _extract_error_text(call_result: Any) -> str:
    return "\n".join(getattr(block, "text", str(block)) for block in call_result.content)


@pytest.mark.asyncio
async def test_mcp_rejects_missing_and_invalid_bearer_token(tmp_path: Path) -> None:
    app, _, store, _ = _build_mcp_app(tmp_path)
    try:
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
                no_auth = await client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
                assert no_auth.status_code == 401
                assert no_auth.headers.get("www-authenticate") == "Bearer"

                bad_auth = await client.post(
                    "/mcp",
                    headers={"Authorization": "Bearer totally-invalid"},
                    json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                )
                assert bad_auth.status_code == 401
    finally:
        store.close()


@pytest.mark.asyncio
async def test_mcp_full_tool_lifecycle_and_voice_raw_ref(tmp_path: Path) -> None:
    app, _, store, _ = _build_mcp_app(tmp_path)
    try:
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(
                transport=transport,
                base_url="http://testserver",
                headers={"Authorization": f"Bearer {AGY_TOKEN}"},
            ) as http_client:
                async with streamable_http_client("http://testserver/mcp", http_client=http_client) as (read, write):
                    async with ClientSession(read, write) as session:
                        await session.initialize()

                        tools_result = await session.list_tools()
                        tool_names = {tool.name for tool in tools_result.tools}
                        assert tool_names == {
                            "memory_save",
                            "memory_search",
                            "memory_list",
                            "memory_update",
                            "memory_delete",
                            "memory_delete_by_source",
                            "memory_profile",
                            "memory_evolve",
                            "memory_stats",
                            "memory_history",
                            "memory_recent_history",
                            "memory_get_archive",
                        }

                        # 1. Generic memory_save + idempotency
                        save_res = await session.call_tool(
                            "memory_save",
                            {
                                "source_type": "memos",
                                "source_ref": "memos/mcp-1",
                                "text": "I prefer Ethiopian light-roast pour-over coffee in the morning.",
                                "tags": ["coffee"],
                            },
                        )
                        assert save_res.is_error is False
                        saved = _extract_tool_payload(save_res)
                        assert saved["status"] == "created"
                        assert saved["domain"] == "thought"
                        mem_id = saved["memory_ids"][0]

                        repeat_res = await session.call_tool(
                            "memory_save",
                            {
                                "source_type": "memos",
                                "source_ref": "memos/mcp-1",
                                "text": "I prefer Ethiopian light-roast pour-over coffee in the morning.",
                                "tags": ["coffee"],
                            },
                        )
                        assert _extract_tool_payload(repeat_res)["status"] == "unchanged"

                        # 2. Structured anker_voice memory_save preserving speaker separation & raw_ref
                        voice_res = await session.call_tool(
                            "memory_save",
                            {
                                "source_type": "anker_voice",
                                "source_ref": "lark:doxcnMcpVoice001",
                                "voice_payload": {
                                    "source_ref": "lark:doxcnMcpVoice001",
                                    "recorded_at": "2026-04-13T14:00:00+08:00",
                                    "recording_kind": "meeting",
                                    "title": "架构评审",
                                    "summary": "讨论向量库选型。",
                                    "participants": ["我", "同事A"],
                                    "my_points": ["我倾向先做单机可回放验证版"],
                                    "other_points": ["同事A：希望直接上线分布式集群"],
                                    "tags": ["architecture"],
                                    "raw_ref": {
                                        "provider": "lark",
                                        "doc_token": "doxcnMcpVoice001",
                                        "url": "https://feishu.cn/docx/doxcnMcpVoice001",
                                    },
                                },
                            },
                        )
                        assert voice_res.is_error is False
                        voice_saved = _extract_tool_payload(voice_res)
                        assert voice_saved["status"] == "created"
                        assert voice_saved["domain"] == "voice"

                        # 3. memory_search recalls voice memory with raw_ref intact
                        search_res = await session.call_tool(
                            "memory_search",
                            {"query": "向量库 单机 分布式", "domains": ["voice"], "limit": 5},
                        )
                        assert search_res.is_error is False
                        searched = _extract_tool_payload(search_res)
                        assert len(searched["items"]) == 1
                        hit = searched["items"][0]
                        assert hit["domain"] == "voice"
                        assert hit["source_ref"] == "lark:doxcnMcpVoice001"
                        assert hit["raw_ref"]["doc_token"] == "doxcnMcpVoice001"
                        assert "[本人] 我倾向先做单机可回放验证版" in hit["content"]
                        assert "[他人] 同事A：希望直接上线分布式集群" in hit["content"]

                        # 4. memory_list filters by source_type
                        list_res = await session.call_tool("memory_list", {"source_type": "memos"})
                        assert list_res.is_error is False
                        listed = _extract_tool_payload(list_res)
                        assert listed["count"] == 1
                        assert listed["items"][0]["memory_id"] == mem_id

                        # 5. memory_update corrects individual memory
                        upd_res = await session.call_tool(
                            "memory_update",
                            {"memory_id": mem_id, "content": "I prefer washed Ethiopian pour-over coffee."},
                        )
                        assert upd_res.is_error is False
                        updated_payload = _extract_tool_payload(upd_res)
                        assert updated_payload["content"] == "I prefer washed Ethiopian pour-over coffee."

                        # 6. memory_delete removes individual memory
                        del_res = await session.call_tool("memory_delete", {"memory_id": mem_id})
                        assert del_res.is_error is False
                        assert _extract_tool_payload(del_res)["deleted"] is True

                        # 7. memory_delete_by_source cascades voice memory deletion
                        del_src_res = await session.call_tool(
                            "memory_delete_by_source",
                            {"source_type": "anker_voice", "source_ref": "lark:doxcnMcpVoice001"},
                        )
                        assert del_src_res.is_error is False
                        del_src_data = _extract_tool_payload(del_src_res)
                        assert del_src_data["deleted"] is True
                        assert del_src_data["deleted_memory_ids"] == voice_saved["memory_ids"]
    finally:
        store.close()


@pytest.mark.asyncio
async def test_mcp_policy_denials_and_voice_validation_error(tmp_path: Path) -> None:
    app, _, store, _ = _build_mcp_app(tmp_path)
    try:
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)

            # Seed a voice memory using full-access AGY token
            async with httpx.AsyncClient(
                transport=transport,
                base_url="http://testserver",
                headers={"Authorization": f"Bearer {AGY_TOKEN}"},
            ) as agy_http:
                async with streamable_http_client("http://testserver/mcp", http_client=agy_http) as (read, write):
                    async with ClientSession(read, write) as session:
                        await session.initialize()

                        # Invalid voice payload returns structured MCP error and persists nothing
                        bad_voice = await session.call_tool(
                            "memory_save",
                            {
                                "source_type": "anker_voice",
                                "source_ref": "lark:doxcnBad",
                                "voice_payload": {
                                    "source_ref": "lark:doxcnBad",
                                    "recording_kind": "podcast",
                                    "title": "Invalid",
                                    "summary": "Missing recorded_at",
                                },
                            },
                        )
                        assert bad_voice.is_error is True
                        assert "ValidationError" in _extract_error_text(bad_voice)
                        assert store.get_ingestion_by_source("user:scarleast", "anker_voice", "lark:doxcnBad") is None

                        seeded = await session.call_tool(
                            "memory_save",
                            {
                                "source_type": "manual",
                                "source_ref": "voice/protected-1",
                                "domain": "voice",
                                "text": "Protected voice memory.",
                            },
                        )
                        assert seeded.is_error is False
                        voice_mem_id = _extract_tool_payload(seeded)["memory_ids"][0]

            # Write-only token cannot call memory_search
            async with httpx.AsyncClient(
                transport=transport,
                base_url="http://testserver",
                headers={"Authorization": f"Bearer {WRITE_ONLY_TOKEN}"},
            ) as write_only_http:
                async with streamable_http_client("http://testserver/mcp", http_client=write_only_http) as (
                    read,
                    write,
                ):
                    async with ClientSession(read, write) as session:
                        await session.initialize()
                        denied_search = await session.call_tool("memory_search", {"query": "Protected"})
                        assert denied_search.is_error is True
                        assert "AuthorizationError" in _extract_error_text(denied_search)

            # Thought-only token cannot delete a voice memory; stored data remains intact
            async with httpx.AsyncClient(
                transport=transport,
                base_url="http://testserver",
                headers={"Authorization": f"Bearer {THOUGHT_ONLY_TOKEN}"},
            ) as thought_http:
                async with streamable_http_client("http://testserver/mcp", http_client=thought_http) as (read, write):
                    async with ClientSession(read, write) as session:
                        await session.initialize()
                        denied_del = await session.call_tool("memory_delete", {"memory_id": voice_mem_id})
                        assert denied_del.is_error is True
                        assert "AuthorizationError" in _extract_error_text(denied_del)

            # Partner token cannot access user:scarleast memories
            async with httpx.AsyncClient(
                transport=transport,
                base_url="http://testserver",
                headers={"Authorization": f"Bearer {PARTNER_TOKEN}"},
            ) as partner_http:
                async with streamable_http_client("http://testserver/mcp", http_client=partner_http) as (read, write):
                    async with ClientSession(read, write) as session:
                        await session.initialize()
                        cross_owner = await session.call_tool(
                            "memory_search",
                            {"query": "Protected", "owner": "user:scarleast"},
                        )
                        assert cross_owner.is_error is True
                        assert "AuthorizationError" in _extract_error_text(cross_owner)

            # Confirm the voice memory was never deleted by denied callers
            assert store.get_link_by_memory_id(voice_mem_id) is not None
    finally:
        store.close()


class _FakeMcpS3Client:
    def __init__(self, objects: dict[tuple[str, str], bytes]) -> None:
        self.objects = dict(objects)
        self.calls: list[tuple[str, str]] = []

    def get_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        self.calls.append((Bucket, Key))
        return {"Body": io.BytesIO(self.objects[(Bucket, Key)])}


@pytest.mark.asyncio
async def test_mcp_v1_1_tools_cognition_observability_and_archive(tmp_path: Path) -> None:
    md_key = "voice/2026/10/2026-10-13_084954_mcpdemo.md"
    md_uri = f"s3://personal-memory/{md_key}"
    fake_s3 = _FakeMcpS3Client({("personal-memory", md_key): b"# MCP Archive\n\nVerified text."})
    s3_archive = S3ArchiveClient(client=fake_s3, bucket="personal-memory", prefix="voice")

    app, _, store, engine = _build_mcp_app(tmp_path, mode="pro", s3_archive=s3_archive)
    engine.set_profile(
        "user:scarleast",
        profile={"role": "builder"},
        basic_info=[{"memory_id": "l0_mcp", "content": "Builds personal memory tools"}],
    )
    try:
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(
                transport=transport,
                base_url="http://testserver",
                headers={"Authorization": f"Bearer {AGY_TOKEN}"},
            ) as http_client:
                async with streamable_http_client("http://testserver/mcp", http_client=http_client) as (read, write):
                    async with ClientSession(read, write) as session:
                        await session.initialize()

                        # 1. memory_save with extracted_facts + language
                        ext_res = await session.call_tool(
                            "memory_save",
                            {
                                "source_type": "agent",
                                "source_ref": "agent/mcp-1",
                                "domain": "thought",
                                "extracted_facts": ["喜欢手冲咖啡", "每周慢跑两次"],
                                "language": "zh-Hans",
                            },
                        )
                        assert ext_res.is_error is False
                        ext_payload = _extract_tool_payload(ext_res)
                        assert ext_payload["status"] == "created"
                        first_id = ext_payload["memory_ids"][0]

                        # Mutually exclusive extracted_facts + text rejected
                        bad_ext = await session.call_tool(
                            "memory_save",
                            {
                                "source_type": "agent",
                                "source_ref": "agent/mcp-bad",
                                "text": "raw",
                                "extracted_facts": ["fact"],
                            },
                        )
                        assert bad_ext.is_error is True
                        assert "ValidationError" in _extract_error_text(bad_ext)

                        # 2. Advanced memory_search + layer field
                        srch = await session.call_tool(
                            "memory_search",
                            {
                                "query": "咖啡",
                                "domains": ["thought"],
                                "search_mode": "agentic",
                                "intention_limit": 2,
                                "layers": ["l2_fact"],
                                "rerank": False,
                            },
                        )
                        assert srch.is_error is False
                        srch_data = _extract_tool_payload(srch)
                        assert len(srch_data["items"]) == 1
                        assert srch_data["items"][0]["layer"] == "l2_fact"

                        # 3. Engine-layer memory_list with_evolution
                        engine.seed_item(
                            EngineMemoryItem(
                                memory_id="mem_l6_mcp",
                                content="Coffee routine schema",
                                owner="user:scarleast",
                                domain="thought",
                                layer="l6_schema",
                                status="active",
                                evolution=[{"event": "CREATE"}],
                            )
                        )
                        lst = await session.call_tool(
                            "memory_list",
                            {"layers": ["l6_schema"], "statuses": ["active"], "with_evolution": True},
                        )
                        assert lst.is_error is False
                        lst_data = _extract_tool_payload(lst)
                        assert lst_data["count"] == 1
                        assert lst_data["items"][0]["layer"] == "l6_schema"
                        assert lst_data["items"][0]["evolution"] == [{"event": "CREATE"}]

                        # 4. memory_profile & memory_stats
                        prof = await session.call_tool("memory_profile", {})
                        assert prof.is_error is False
                        assert _extract_tool_payload(prof)["profile"] == {"role": "builder"}

                        stats = await session.call_tool("memory_stats", {})
                        assert stats.is_error is False
                        assert _extract_tool_payload(stats)["active_records"] == 1

                        # 5. memory_history & memory_recent_history
                        await session.call_tool("memory_update", {"memory_id": first_id, "content": "喜欢浅烘手冲咖啡"})
                        hist = await session.call_tool("memory_history", {"memory_id": first_id})
                        assert hist.is_error is False
                        assert [e["event"] for e in _extract_tool_payload(hist)["entries"]] == ["ADD", "UPDATE"]

                        rec_hist = await session.call_tool("memory_recent_history", {"limit": 10})
                        assert rec_hist.is_error is False
                        assert len(_extract_tool_payload(rec_hist)["entries"]) >= 2

                        # 6. memory_evolve precondition in pro -> error; ultra -> ok
                        ev_pro = await session.call_tool("memory_evolve", {"domain": "thought"})
                        assert ev_pro.is_error is True
                        assert "PreconditionError" in _extract_error_text(ev_pro)

                        engine.mode = "ultra"
                        ev_ultra = await session.call_tool(
                            "memory_evolve",
                            {"domain": "thought", "max_batches": 1, "language": "zh-Hans"},
                        )
                        assert ev_ultra.is_error is False
                        assert _extract_tool_payload(ev_ultra)["success"] is True

                        # 7. memory_get_archive: owned voice archive succeeds, unowned fails without S3 read
                        v_save = await session.call_tool(
                            "memory_save",
                            {
                                "source_type": "anker_voice",
                                "source_ref": "lark:minute:mcpdemo",
                                "voice_payload": {
                                    "source_ref": "lark:minute:mcpdemo",
                                    "recorded_at": "2026-10-13T08:49:54+08:00",
                                    "recording_kind": "solo_memo",
                                    "title": "MCP Archive Demo",
                                    "summary": "Verify cross-host S3 retrieval.",
                                    "raw_ref": {"provider": "s3", "doc_token": md_key, "url": md_uri},
                                },
                            },
                        )
                        assert v_save.is_error is False

                        denied_arch = await session.call_tool(
                            "memory_get_archive",
                            {"uri": "s3://personal-memory/secrets/other.txt"},
                        )
                        assert denied_arch.is_error is True
                        assert "AuthorizationError" in _extract_error_text(denied_arch)
                        assert fake_s3.calls == []

                        ok_arch = await session.call_tool("memory_get_archive", {"uri": md_uri})
                        assert ok_arch.is_error is False
                        assert _extract_tool_payload(ok_arch)["content"] == "# MCP Archive\n\nVerified text."
    finally:
        store.close()
