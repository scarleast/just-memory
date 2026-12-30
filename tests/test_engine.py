"""Unit tests for engine.py (FakeMemoryEngine, HyMemoryAdapter, and opt-in live Magpie smoke)."""

from __future__ import annotations

import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from personal_memory.config import Settings, load_settings
from personal_memory.engine import (
    _LLM_STREAM_GUARD_STATE,
    EngineMemoryItem,
    EnginePreconditionError,
    EngineUpstreamError,
    FakeMemoryEngine,
    HyMemoryAdapter,
    MemoryEngine,
    _install_hy_memory_embed_truncate_guard,
    _install_hy_memory_kuzu_update_node_guard,
    _install_hy_memory_llm_stream_guard,
    _install_hy_memory_s2_resilience_guard,
    _install_hy_memory_s2_review_guard,
    _install_hy_memory_sweeper_kuzu_guard,
    _llm_tier_scope,
    _reconcile_s2_reviewed_source_counts,
)


async def test_fake_memory_engine_isolation_and_crud() -> None:
    engine = FakeMemoryEngine(extract_fn=lambda text: [line for line in text.splitlines() if line.strip()])
    assert isinstance(engine, MemoryEngine)

    add_a = await engine.add(
        owner="user:a",
        domain="thought",
        text="我喜欢喝深烘手冲咖啡\n计划年底去京都旅行",
        source="memos",
        meta={"source_ref": "memos/1"},
    )
    assert len(add_a.memory_ids) == 2

    await engine.add(
        owner="user:b",
        domain="thought",
        text="我喜欢喝深烘手冲咖啡",
        source="memos",
        meta={"source_ref": "memos/b1"},
    )

    hits_a = await engine.search(owner="user:a", domains=["thought"], query="手冲咖啡")
    assert len(hits_a) == 1
    assert hits_a[0].owner == "user:a"
    assert hits_a[0].metadata["source_ref"] == "memos/1"

    target_id = add_a.memory_ids[0]
    assert await engine.update(memory_id=target_id, content="我偏爱浅烘耶加雪菲手冲") is True
    fetched = await engine.get(memory_id=target_id)
    assert fetched is not None
    assert "耶加雪菲" in fetched.content

    assert await engine.delete(memory_id=target_id) is True
    assert await engine.get(memory_id=target_id) is None

    deleted_count = await engine.delete_all(owner="user:a")
    assert deleted_count == 1
    # user:b remains intact
    hits_b = await engine.search(owner="user:b", domains=["thought"], query="手冲咖啡")
    assert len(hits_b) == 1


class _MockHyClient:
    """Minimal mock mimicking HyMemoryClient v2.0.17 call signatures and return payloads."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.stored: dict[str, dict[str, Any]] = {}

    def add(self, data: str, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("add", {"data": data, **kwargs}))
        fact_id = f"fact_{len(self.stored) + 1}"
        self.stored[fact_id] = {
            "memory_id": fact_id,
            "content": data,
            "user_id": kwargs["user_id"],
            "agent_id": kwargs["agent_id"],
            "meta": [kwargs.get("meta") or {}],
            "score": 0.91,
        }
        return {
            "success": True,
            "memory_id": "raw_1",
            "memory_ids": [fact_id],
        }

    def search(self, query: str, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("search", {"query": query, **kwargs}))
        # Return real hy-memory v2 channel-dict format, with an extra leaked owner item to verify filtering
        return {
            "memories": {
                "normal": [
                    *self.stored.values(),
                    {
                        "memory_id": "leaked_other_owner",
                        "content": "secret",
                        "user_id": "user:other",
                        "agent_id": "thought",
                        "score": 0.99,
                    },
                ],
                "schema": [],
                "proactive": [],
            }
        }

    def get(self, memory_id: str) -> dict[str, Any] | None:
        return self.stored.get(memory_id)

    def update(self, memory_id: str, content: str) -> dict[str, Any]:
        if memory_id not in self.stored:
            return {"success": False}
        self.stored[memory_id]["content"] = content
        return {"success": True, "memory_id": memory_id}

    def delete(self, memory_id: str) -> dict[str, Any]:
        removed = self.stored.pop(memory_id, None) is not None
        return {"success": removed, "deleted_count": 1 if removed else 0}

    def delete_all(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("delete_all", kwargs))
        count = len(self.stored)
        self.stored.clear()
        return {"success": True, "deleted_count": count}

    def add_extracted(self, contents: list[str], **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("add_extracted", {"contents": contents, **kwargs}))
        ids: list[str] = []
        for fact in contents:
            fid = f"ext_{len(self.stored) + 1}"
            self.stored[fid] = {
                "memory_id": fid,
                "content": fact,
                "user_id": kwargs["user_id"],
                "agent_id": kwargs["agent_id"],
                "layer": "l2_fact",
                "status": "active",
                "meta": [],
            }
            ids.append(fid)
        return {"success": True, "memory_id": ids[0], "memory_ids": ids}

    def list_memories(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("list_memories", kwargs))
        return {
            "vdb": {
                "memories": [
                    {
                        "memory_id": "schema_1",
                        "content": "偏好系统化思考",
                        "user_id": kwargs["user_id"],
                        "agent_id": "thought",
                        "layer": "l6_schema",
                        "status": "active",
                        "evolution_chain": [{"event": "ADD", "new_memory": "偏好系统化思考"}],
                    }
                ]
            }
        }

    def get_user_profile(self, *, user_id: str) -> dict[str, Any]:
        self.calls.append(("get_user_profile", {"user_id": user_id}))
        return {"request_id": "r1", "profile": {"summary": "Python 开发者"}, "elapsed_ms": 1.0}

    def get_user_basic_info(self, *, user_id: str = "") -> dict[str, Any]:
        self.calls.append(("get_user_basic_info", {"user_id": user_id}))
        return {"request_id": "r2", "memories": [{"memory_id": "b1", "content": "居住在成都"}], "elapsed_ms": 1.0}

    def evolve(self, user_id: str, agent_id: str = "default_agent", **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("evolve", {"user_id": user_id, "agent_id": agent_id, **kwargs}))
        if getattr(self, "mode", "pro") != "ultra":
            raise RuntimeError("evolve() requires mode='ultra', but this client is mode='pro'.")
        return {"success": True, "tasks_processed": 1, "results": {"schemas": 2}, "elapsed_ms": 5.0}

    def sweep(self, user_ids: list[str], agent_ids: list[str] | None = None, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("sweep", {"user_ids": user_ids, "agent_ids": agent_ids, **kwargs}))
        if getattr(self, "mode", "pro") != "ultra":
            return {"success": False, "error": "System2Writer not available.", "results": []}
        return {"success": True, "results": [{"user_id": user_ids[0], "agent_id": (agent_ids or ["thought"])[0]}]}

    def memory_stats(self, *, user_id: str = "", statuses: list[str] | None = None) -> dict[str, Any]:
        self.calls.append(("memory_stats", {"user_id": user_id, "statuses": statuses}))
        return {"total": 3, "scenes": {"chat": {"count": 3, "latest_created_at": 1700000000}}}

    def history(self, memory_id: str) -> list[dict[str, Any]]:
        self.calls.append(("history", {"memory_id": memory_id}))
        return [{"event": "ADD", "memory_id": memory_id, "new_memory": "fact"}]

    def get_recent_history(
        self,
        user_id: str = "",
        agent_ids: list[str] | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        self.calls.append(("get_recent_history", {"user_id": user_id, "agent_ids": agent_ids, "limit": limit}))
        return [{"event": "ADD", "memory_id": "fact_1", "agent_id": "thought", "new_memory": "fact"}]

    def build_memory_graph(self, user_id: str, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("build_memory_graph", {"user_id": user_id, **kwargs}))
        if not getattr(self, "enable_graph", False):
            return {"success": False, "error": "graph store not enabled"}
        return {"success": True, "memories_scanned": 5, "nodes": 5, "tags": 3, "semantic": 2, "errors": 0}

    def build_entity_store(self, user_id: str, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("build_entity_store", {"user_id": user_id, **kwargs}))
        return {"success": True, "memories_scanned": 5, "entities_indexed": 4}

    def export_user_memories(self, user_id: str, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("export_user_memories", {"user_id": user_id, **kwargs}))
        return {
            "success": True,
            "user_id": user_id,
            "nodes": [{"memory_id": "n1"}],
            "count": 1,
            "by_layer": {"l2_fact": 1},
        }

    def import_user_memories(self, user_id: str, nodes: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("import_user_memories", {"user_id": user_id, "nodes": nodes, **kwargs}))
        return {
            "success": True,
            "user_id": user_id,
            "imported_count": len(nodes),
            "by_layer": {"l2_fact": len(nodes)},
            "re_embedded": 0,
        }


async def test_hy_memory_adapter_maps_owner_domain_and_meta() -> None:
    mock_client = _MockHyClient()
    adapter = HyMemoryAdapter(client=mock_client)

    res = await adapter.add(
        owner="user:scarleast",
        domain="voice",
        text="我倾向先做验证版",
        source="anker_voice",
        meta={"source_ref": "lark:doc_99", "raw_ref": {"provider": "lark", "doc_token": "doc_99"}},
        memory_at=datetime(2026, 5, 1, 10, 0, tzinfo=UTC),
    )
    assert res.memory_ids == ["fact_1"]
    assert res.contents["fact_1"] == "我倾向先做验证版"

    add_call = mock_client.calls[0][1]
    assert add_call["user_id"] == "user:scarleast"
    assert add_call["agent_id"] == "voice"
    assert add_call["scene"] == "chat"
    assert add_call["meta"]["raw_ref"]["doc_token"] == "doc_99"

    hits = await adapter.search(owner="user:scarleast", domains=["voice"], query="验证版", limit=5)
    assert len(hits) == 1
    assert hits[0].memory_id == "fact_1"
    assert hits[0].owner == "user:scarleast"
    assert hits[0].domain == "voice"
    assert hits[0].metadata["source_ref"] == "lark:doc_99"

    assert await adapter.update(memory_id="fact_1", content="决定先做验证版") is True
    assert (await adapter.get(memory_id="fact_1")).content == "决定先做验证版"  # type: ignore[union-attr]
    assert await adapter.delete(memory_id="fact_1") is True


async def test_hy_memory_adapter_v1_1_methods_and_config(tmp_path: Path) -> None:
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        magpie_api_key="test-key",
        data_dir=tmp_path / "data",
        hy_memory_enable_graph=True,
        hy_memory_language="zh-Hans",
    )
    cfg = HyMemoryAdapter.build_config_dict(settings)
    assert cfg["enable_graph"] is True
    assert cfg["language"] == "zh-Hans"

    mock_client = _MockHyClient()
    adapter = HyMemoryAdapter(client=mock_client)

    ext_res = await adapter.add_extracted(
        owner="user:scarleast",
        domain="thought",
        contents=["事实一", "事实二"],
        source="agent",
        metadata={"source_ref": "agent/1"},
        language="zh-Hans",
    )
    assert len(ext_res.memory_ids) == 2
    ext_call = next(c[1] for c in mock_client.calls if c[0] == "add_extracted")
    assert ext_call["language"] == "zh-Hans"
    assert ext_call["metadata"]["source_ref"] == "agent/1"

    await adapter.search(
        owner="user:scarleast",
        domains=["thought"],
        query="测试",
        search_mode="agentic",
        intention_limit=3,
        created_after=1700000000.0,
        layers=["l2_fact", "l7_intention"],
        queries=["上文", "当前问题"],
        rerank=False,
    )
    search_call = next(c[1] for c in mock_client.calls if c[0] == "search")
    assert search_call["search_mode"] == "agentic"
    assert search_call["intention_limit"] == 3
    assert search_call["created_after"] == 1700000000.0
    assert search_call["layers"] == ["l2_fact", "l7_intention"]
    assert search_call["queries"] == ["上文", "当前问题"]
    assert search_call["rerank"] is False

    listed = await adapter.list_memories(
        owner="user:scarleast",
        domains=["thought"],
        layers=["l6_schema"],
        statuses=["active"],
        with_evolution=True,
    )
    assert len(listed) == 1
    assert listed[0].layer == "l6_schema"
    assert listed[0].evolution is not None

    assert (await adapter.get_user_profile(owner="user:scarleast")) == {"summary": "Python 开发者"}
    assert len(await adapter.get_user_basic_info(owner="user:scarleast")) == 1
    assert (await adapter.memory_stats(owner="user:scarleast"))["total"] == 3
    assert len(await adapter.history(memory_id="fact_1")) == 1
    assert len(await adapter.get_recent_history(owner="user:scarleast", domains=["thought"], limit=10)) == 1

    # Mode and graph preconditions map cleanly to EnginePreconditionError
    with pytest.raises(EnginePreconditionError, match="ultra"):
        await adapter.evolve(owner="user:scarleast", domain="thought")
    with pytest.raises(EnginePreconditionError, match="ultra"):
        await adapter.sweep(owner="user:scarleast", domains=["thought"])
    with pytest.raises(EnginePreconditionError, match="HY_MEMORY_ENABLE_GRAPH"):
        await adapter.build_memory_graph(owner="user:scarleast")

    mock_client.mode = "ultra"  # type: ignore[attr-defined]
    mock_client.enable_graph = True  # type: ignore[attr-defined]
    assert (await adapter.evolve(owner="user:scarleast", domain="thought", language="zh-Hans"))["tasks_processed"] == 1
    assert (await adapter.sweep(owner="user:scarleast", domains=["thought"], language="zh-Hans"))["success"] is True
    assert (await adapter.build_memory_graph(owner="user:scarleast", domain="thought"))["nodes"] == 5
    assert (await adapter.build_entity_store(owner="user:scarleast", domain="thought"))["entities_indexed"] == 4

    exported = await adapter.export_user_memories(owner="user:scarleast")
    assert exported["count"] == 1
    imported = await adapter.import_user_memories(owner="user:scarleast", nodes=exported["nodes"])
    assert imported["imported_count"] == 1


async def test_fake_memory_engine_v1_1_features() -> None:
    engine = FakeMemoryEngine(mode="pro", enable_graph=False)
    engine.seed_item(
        EngineMemoryItem(
            memory_id="intent_1",
            content="下周准备买跑鞋",
            owner="user:a",
            domain="thought",
            layer="l7_intention",
            status="active",
        )
    )
    # Intention hidden when intention_limit == 0, visible when intention_limit > 0
    assert await engine.search(owner="user:a", domains=["thought"], query="跑鞋", intention_limit=0) == []
    hits = await engine.search(owner="user:a", domains=["thought"], query="跑鞋", intention_limit=5)
    assert len(hits) == 1 and hits[0].layer == "l7_intention"

    # Export/import round-trip
    exported = await engine.export_user_memories(owner="user:a")
    assert exported["count"] == 1
    await engine.delete_all(owner="user:a")
    imported = await engine.import_user_memories(owner="user:a", nodes=exported["nodes"], require_empty=True)
    assert imported["imported_count"] == 1



async def test_s2_review_guard_aligns_session_fallback_and_is_idempotent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    from hy_memory.pipelines.system2_writer import System2Writer

    # Reset to a clean original method so monkeypatch restores cleanly after test
    orig_method = System2Writer._mark_batch_reviewed
    monkeypatch.setattr(System2Writer, "_mark_batch_reviewed", orig_method)

    assert _install_hy_memory_s2_review_guard() is True
    wrapped = System2Writer._mark_batch_reviewed
    assert _install_hy_memory_s2_review_guard() is True
    assert System2Writer._mark_batch_reviewed is wrapped

    class _FakeVectorStore:
        def __init__(self, nodes: dict[str, Any]) -> None:
            self.nodes = nodes
            self.update_calls: list[tuple[str, dict[str, Any]]] = []

        async def get_by_id(self, node_id: str) -> Any:
            return self.nodes.get(node_id)

        async def update_payload(self, node_id: str, payload: dict[str, Any]) -> None:
            self.update_calls.append((node_id, dict(payload)))
            node = self.nodes[node_id]
            if "custom" in payload:
                node.custom = dict(payload["custom"])

    # Case 1: raw-less extracted fact with session_id fallback
    rawless = SimpleNamespace(
        node_id="blog-1",
        source_raw_memory_id="",
        session_id="default_session",
        custom={"s2_evidence_count": 1},
    )
    # Case 2: raw-backed fact (upstream already sets s2_reviewed_source_count=1)
    raw_backed = SimpleNamespace(
        node_id="voice-1",
        source_raw_memory_id="raw-1",
        session_id="default_session",
        custom={"source_raw_memory_ids": ["raw-1"], "s2_evidence_count": 1},
    )
    store = _FakeVectorStore({"blog-1": rawless, "voice-1": raw_backed})
    writer = object.__new__(System2Writer)
    batch = {
        "clusters": [
            {"facts": [{"node_id": "blog-1"}, {"node_id": "voice-1"}]},
        ]
    }
    await writer._mark_batch_reviewed(batch, store)

    # Raw-less blog node must advance to s2_reviewed_source_count == 1
    assert rawless.custom["s2_reviewed_count"] == 1
    assert rawless.custom["s2_reviewed_source_count"] == 1
    # Raw-backed voice node must trigger only upstream update (zero extra guard write)
    voice_updates = [nid for nid, _ in store.update_calls if nid == "voice-1"]
    assert len(voice_updates) == 1
    assert raw_backed.custom["s2_reviewed_source_count"] == 1


def test_reconcile_s2_reviewed_source_counts_only_repairs_stuck_rawless_nodes() -> None:
    import asyncio
    from types import SimpleNamespace

    class _FakeLoopThread:
        def run(self, coro: Any) -> Any:
            return asyncio.run(coro)

    class _FakeVectorStore:
        def __init__(self, nodes: list[Any]) -> None:
            self.nodes = nodes
            self.updated: list[str] = []

        async def list_by_user(self, **kwargs: Any) -> list[Any]:
            return list(self.nodes)

        async def update_payload(self, node_id: str, payload: dict[str, Any]) -> None:
            self.updated.append(node_id)
            for node in self.nodes:
                if node.node_id == node_id and "custom" in payload:
                    node.custom = dict(payload["custom"])

    stuck_blog = SimpleNamespace(
        node_id="blog-stuck",
        source_raw_memory_id="",
        session_id="default_session",
        custom={"s2_evidence_count": 1, "s2_reviewed_count": 9, "s2_reviewed_source_count": 0},
    )
    unreviewed_blog = SimpleNamespace(
        node_id="blog-fresh",
        source_raw_memory_id="",
        session_id="default_session",
        custom={"s2_evidence_count": 0, "s2_reviewed_count": 0, "s2_reviewed_source_count": 0},
    )
    raw_with_new_source = SimpleNamespace(
        node_id="memos-updated",
        source_raw_memory_id="raw-1",
        session_id="default_session",
        custom={
            "source_raw_memory_ids": ["raw-1", "raw-2"],
            "s2_evidence_count": 1,
            "s2_reviewed_count": 1,
            "s2_reviewed_source_count": 1,
        },
    )
    store = _FakeVectorStore([stuck_blog, unreviewed_blog, raw_with_new_source])
    client = SimpleNamespace(_loop_thread=_FakeLoopThread(), _vector_store=store)

    repaired = _reconcile_s2_reviewed_source_counts(client, owner="user:a", domain="thought")
    assert repaired == 1
    assert store.updated == ["blog-stuck"]
    assert stuck_blog.custom["s2_reviewed_source_count"] == 1
    assert unreviewed_blog.custom["s2_reviewed_source_count"] == 0
    assert raw_with_new_source.custom["s2_reviewed_source_count"] == 1



async def test_hy_memory_kuzu_update_node_guard_filters_unknown_columns(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sys
    import types

    calls: list[tuple[str, dict[str, Any]]] = []

    class _FakeKuzuGraphStore:
        def __init__(self, table_cols: list[list[Any]] | None = None, *, available: bool = True) -> None:
            self._available = available
            self._table_cols = table_cols

        async def _run(self, query: str) -> list[list[Any]] | None:
            assert "table_info" in query
            return self._table_cols

        async def update_node(self, node_id: str, updates: dict[str, Any]) -> bool:
            calls.append((node_id, dict(updates)))
            return True

    fake_mod = types.ModuleType("hy_memory.data.graph_store_kuzu")
    fake_mod.KuzuGraphStore = _FakeKuzuGraphStore  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "hy_memory.data.graph_store_kuzu", fake_mod)

    assert _install_hy_memory_kuzu_update_node_guard() is True
    wrapped = _FakeKuzuGraphStore.update_node
    # Idempotency: installing twice keeps the same wrapper
    assert _install_hy_memory_kuzu_update_node_guard() is True
    assert _FakeKuzuGraphStore.update_node is wrapped

    # 1. table_info without is_latest strips is_latest while keeping status & valid_until
    store_no_latest = _FakeKuzuGraphStore(
        table_cols=[
            [0, "node_id", "STRING", "NULL", True],
            [1, "status", "STRING", "NULL", False],
            [2, "valid_until", "TIMESTAMP", "NULL", False],
        ]
    )
    assert await store_no_latest.update_node(
        "catalog_1",
        {"status": "superseded", "is_latest": False, "valid_until": "2026-12-25"},
    ) is True
    assert calls[-1] == ("catalog_1", {"status": "superseded", "valid_until": "2026-12-25"})

    # 2. All unsupported keys -> safe no-op returning True without calling orig
    prev_len = len(calls)
    assert await store_no_latest.update_node("catalog_1", {"is_latest": False}) is True
    assert len(calls) == prev_len

    # 3. Future upstream schema WITH is_latest passes is_latest through untouched
    store_with_latest = _FakeKuzuGraphStore(
        table_cols=[
            [0, "node_id", "STRING", "NULL", True],
            [1, "status", "STRING", "NULL", False],
            [2, "is_latest", "BOOLEAN", "NULL", False],
        ]
    )
    assert await store_with_latest.update_node(
        "catalog_2",
        {"status": "superseded", "is_latest": False},
    ) is True
    assert calls[-1] == ("catalog_2", {"status": "superseded", "is_latest": False})

    # 4. Fallback column set when unavailable (table_info not queried)
    store_fallback = _FakeKuzuGraphStore(table_cols=None, available=False)
    assert await store_fallback.update_node(
        "catalog_3",
        {"status": "superseded", "is_latest": False, "valid_until": "2026-12-25"},
    ) is True
    assert calls[-1] == ("catalog_3", {"status": "superseded", "valid_until": "2026-12-25"})

def test_extract_memory_ids_prevents_raw_fallback_in_pro_ultra() -> None:
    from personal_memory.engine import _extract_memory_ids

    assert _extract_memory_ids({"success": True, "memory_id": "raw-1", "memory_ids": []}) == ([], {})
    assert _extract_memory_ids(
        {"success": True, "memory_id": "raw-1"},
        allow_raw_fallback=False,
    ) == ([], {})
    assert _extract_memory_ids(
        {"success": True, "memory_id": "lite-1"},
        allow_raw_fallback=True,
    ) == (["lite-1"], {})


async def test_hy_memory_adapter_add_skips_raw_node_in_ultra_mode() -> None:
    get_calls: list[str] = []

    class _UltraEmptyClient:
        mode = "ultra"

        def add(self, text: str, **kwargs: Any) -> dict[str, Any]:
            return {"success": True, "memory_id": "raw-1", "memory_ids": []}

        def get(self, memory_id: str) -> dict[str, Any] | None:
            get_calls.append(memory_id)
            return {"memory_id": memory_id, "content": "raw markdown"}

    adapter = HyMemoryAdapter(client=_UltraEmptyClient())
    res = await adapter.add(owner="user:test", domain="notes", text="## raw doc")
    assert res.memory_ids == []
    assert res.contents == {}
    assert get_calls == []


@pytest.mark.skipif(
    os.getenv("RUN_LIVE_TESTS") != "1",
    reason="Opt-in live Magpie + Hy-Memory smoke test (set RUN_LIVE_TESTS=1 to run)",
)
async def test_live_hy_memory_magpie_smoke(tmp_path: Path) -> None:
    repo_root = Path(__file__).resolve().parents[1]
    settings = load_settings(env_file=repo_root / ".env")
    settings.data_dir = tmp_path / "live_data"
    adapter = HyMemoryAdapter(settings=settings, collection_name="smoke_test_memories")
    try:
        add_res = await adapter.add(
            owner="user:smoke_test",
            domain="thought",
            text="我最喜欢的编程语言是 Python，并且周末喜欢去公园慢跑五公里。",
            source="smoke",
            meta={"source_ref": "smoke/1", "tags": ["smoke", "hobby"]},
        )
        assert add_res.memory_ids, f"Expected non-empty memory_ids from live Hy-Memory add(): {add_res.raw}"

        hits = await adapter.search(
            owner="user:smoke_test",
            domains=["thought"],
            query="喜欢什么编程语言和周末运动",
            limit=5,
            min_score=0.1,
        )
        assert len(hits) >= 1, "Expected at least one recall hit from live Hy-Memory search()"
        assert all(h.owner == "user:smoke_test" and h.domain == "thought" for h in hits)
        assert any(h.metadata.get("source_ref") == "smoke/1" for h in hits)

        # Verify update on a live extracted memory_id
        target_id = hits[0].memory_id
        assert await adapter.update(memory_id=target_id, content="我最喜欢的编程语言是 Python 3.12。") is True

        # Cross-owner isolation verification on real Chroma/Hy-Memory
        cross_owner = await adapter.search(
            owner="user:other_smoke",
            domains=["thought"],
            query="Python 慢跑",
            limit=5,
            min_score=0.0,
        )
        assert cross_owner == []

        for mid in add_res.memory_ids:
            await adapter.delete(memory_id=mid)
        await adapter.delete_all(owner="user:smoke_test")
    finally:
        await adapter.close()


def test_build_config_dict_includes_llm_budget_and_timeout(tmp_path: Path) -> None:
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        magpie_api_key="test-key",
        data_dir=tmp_path / "data",
        memory_llm_max_tokens=8192,
        memory_agent_max_tokens=8192,
        memory_llm_timeout=95,
    )
    cfg = HyMemoryAdapter.build_config_dict(settings)
    assert cfg["llm"]["max_tokens"] == 8192
    assert cfg["llm"]["agent_max_tokens"] == 8192
    assert cfg["llm"]["timeout"] == 95


async def test_hy_memory_llm_stream_guard_accumulates_and_enforces_floor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio
    import sys
    import types
    import weakref
    from dataclasses import dataclass

    import openai
    from hy_memory.agent import llm_provider as llm_mod

    monkeypatch.setattr(llm_mod, "llm_slot", lambda: _NoopAsyncCtx())
    orig_method = llm_mod.LLMProvider._chat_completions
    monkeypatch.setattr(llm_mod.LLMProvider, "_chat_completions", orig_method)

    @dataclass
    class _StubUsage:
        prompt_tokens: int
        completion_tokens: int
        total_tokens: int
        completion_tokens_details: Any = None

    class _FakeStream:
        def __init__(self, chunks: list[Any]) -> None:
            self._chunks = chunks

        def __aiter__(self) -> Any:
            self._iter = iter(self._chunks)
            return self

        async def __anext__(self) -> Any:
            try:
                return next(self._iter)
            except StopIteration:
                raise StopAsyncIteration from None

    calls: list[dict[str, Any]] = []
    mode = {"behavior": "full"}

    class _FakeCompletions:
        async def create(self, **kwargs: Any) -> Any:
            calls.append(dict(kwargs))
            if mode["behavior"] == "reject_stream_options" and "stream_options" in kwargs:
                err = RuntimeError("Unknown parameter: stream_options")
                err.status_code = 400  # type: ignore[attr-defined]
                raise err
            if mode["behavior"] == "empty":
                return _FakeStream([types.SimpleNamespace(id="id-empty", model="m1", choices=[], usage=None)])
            return _FakeStream(
                [
                    types.SimpleNamespace(
                        id="resp-1",
                        model="group/just-memory",
                        usage=None,
                        choices=[
                            types.SimpleNamespace(
                                finish_reason=None,
                                delta=types.SimpleNamespace(
                                    content="Hel",
                                    reasoning_content="think ",
                                    tool_calls=[
                                        types.SimpleNamespace(
                                            index=0,
                                            id="call_1",
                                            type="function",
                                            function=types.SimpleNamespace(name="get_", arguments="{\"a\":"),
                                        )
                                    ],
                                ),
                            )
                        ],
                    ),
                    types.SimpleNamespace(
                        id="resp-1",
                        model="group/just-memory",
                        usage=None,
                        choices=[
                            types.SimpleNamespace(
                                finish_reason="stop",
                                delta=types.SimpleNamespace(
                                    content="lo",
                                    reasoning_content="done",
                                    tool_calls=[
                                        types.SimpleNamespace(
                                            index=0,
                                            id=None,
                                            type=None,
                                            function=types.SimpleNamespace(name="info", arguments="1}"),
                                        )
                                    ],
                                ),
                            )
                        ],
                    ),
                    # Trailing usage-only chunk with empty choices must not fail
                    types.SimpleNamespace(
                        id="resp-1",
                        model="group/just-memory",
                        usage=_StubUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15),
                        choices=[],
                    ),
                ]
            )

    class _FakeAsyncOpenAI:
        def __init__(self, **_: Any) -> None:
            self.chat = types.SimpleNamespace(completions=_FakeCompletions())

        async def close(self) -> None:
            return None

    monkeypatch.setattr(openai, "AsyncOpenAI", _FakeAsyncOpenAI)

    # Install guard twice -> idempotent wrapper
    assert _install_hy_memory_llm_stream_guard(stream_enabled=True, min_max_tokens=8192) is True
    wrapped = llm_mod.LLMProvider._chat_completions
    assert _install_hy_memory_llm_stream_guard(stream_enabled=True, min_max_tokens=8192) is True
    assert llm_mod.LLMProvider._chat_completions is wrapped

    provider = llm_mod.LLMProvider.__new__(llm_mod.LLMProvider)
    provider.config = types.SimpleNamespace(http_transport_factory=None, llm=types.SimpleNamespace(max_tokens=8192))
    provider._llm_config = llm_mod.LLMConfig(
        model="group/just-memory",
        api_key="test-key",
        base_url="http://magpie:3425/v1",
        timeout=60,
        output_token_parameter="max_tokens",
    )
    provider._clients = weakref.WeakKeyDictionary()
    provider._client_users = weakref.WeakKeyDictionary()
    provider._retired_clients = weakref.WeakKeyDictionary()
    provider._resolve_endpoint = lambda: ("test-key", "http://magpie:3425/v1")
    provider._resolve_temperature = lambda t: t

    # 1. Full stream: content + reasoning + tool_calls + trailing usage chunk + max_tokens floor
    resp = await provider._chat_completions([{"role": "user", "content": "hi"}], max_tokens=500)
    assert calls[-1]["stream"] is True
    assert calls[-1]["stream_options"] == {"include_usage": True}
    assert calls[-1]["max_tokens"] == 8192
    assert resp.content == "Hello"
    assert resp.reasoning_content == "think done"
    assert resp.tokens_used == 15
    assert resp.prompt_tokens == 10
    assert resp.completion_tokens == 5
    assert resp.finish_reason == "stop"
    assert resp.response_id == "resp-1"
    assert resp.tool_calls == [
        {"id": "call_1", "type": "function", "function": {"name": "get_info", "arguments": "{\"a\":1}"}}
    ]

    # 2. stream_options 400 fallback retries once without stream_options
    calls.clear()
    mode["behavior"] = "reject_stream_options"
    resp2 = await provider._chat_completions([{"role": "user", "content": "hi"}], max_tokens=9000)
    assert len(calls) == 2
    assert "stream_options" in calls[0]
    assert "stream_options" not in calls[1]
    assert calls[1]["max_tokens"] == 9000
    assert resp2.content == "Hello"

    # 3. Empty stream raises ValueError
    mode["behavior"] = "empty"
    with pytest.raises(ValueError, match="empty choices"):
        await provider._chat_completions([{"role": "user", "content": "hi"}], max_tokens=500)

    # 4. stream_enabled=False delegates to original non-streaming implementation with floor applied
    seen_orig: list[int] = []

    async def _stub_orig(self: Any, messages: Any, *, max_tokens: int, **_: Any) -> Any:
        seen_orig.append(max_tokens)
        return "orig-ok"

    _stub_orig._pm_llm_stream_guard = False  # type: ignore[attr-defined]
    monkeypatch.setattr(llm_mod.LLMProvider, "_chat_completions", _stub_orig)
    assert _install_hy_memory_llm_stream_guard(stream_enabled=False, min_max_tokens=8192) is True
    assert await provider._chat_completions([{"role": "user", "content": "hi"}], max_tokens=1024) == "orig-ok"
    assert seen_orig == [8192]

    # Ensure loop/sys references satisfy linters
    assert asyncio is not None and sys is not None


class _NoopAsyncCtx:
    async def __aenter__(self) -> None:
        return None

    async def __aexit__(self, *_: Any) -> None:
        return None


def test_hy_memory_embed_truncate_guard_caps_and_updates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from hy_memory.core import embed_service as embed_mod

    seen: list[tuple[str, int]] = []

    def _fake_truncate(text: str, limit: int = 8128) -> str:
        seen.append((text, limit))
        return text[:limit]

    monkeypatch.setattr(embed_mod, "_EMBED_MAX_TOKENS", 8128)
    monkeypatch.setattr(embed_mod, "_truncate_for_embedding", _fake_truncate)

    assert _install_hy_memory_embed_truncate_guard(max_tokens=2500) is True
    wrapped = embed_mod._truncate_for_embedding
    assert embed_mod._EMBED_MAX_TOKENS == 2500
    assert _install_hy_memory_embed_truncate_guard(max_tokens=2500) is True
    assert embed_mod._truncate_for_embedding is wrapped

    # Default limit clamped to 2500
    embed_mod._truncate_for_embedding("abc")
    # Explicit higher limit clamped to 2500
    embed_mod._truncate_for_embedding("def", limit=8128)
    # Explicit lower limit preserved
    embed_mod._truncate_for_embedding("ghi", limit=1000)

    # Updating cap via re-call takes effect immediately on the same wrapper
    assert _install_hy_memory_embed_truncate_guard(max_tokens=1800) is True
    assert embed_mod._truncate_for_embedding is wrapped
    assert embed_mod._EMBED_MAX_TOKENS == 1800
    embed_mod._truncate_for_embedding("jkl")

    assert seen == [
        ("abc", 2500),
        ("def", 2500),
        ("ghi", 1000),
        ("jkl", 1800),
    ]


async def test_hy_memory_llm_tier_scope_switches_model_and_effort(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import types
    import weakref

    import openai
    from hy_memory.agent import llm_provider as llm_mod

    monkeypatch.setattr(llm_mod, "llm_slot", lambda: _NoopAsyncCtx())
    calls: list[dict[str, Any]] = []
    reject_effort = {"on": False}

    class _FakeStream:
        def __init__(self, chunks: list[Any]) -> None:
            self._chunks = chunks

        def __aiter__(self) -> Any:
            self._iter = iter(self._chunks)
            return self

        async def __anext__(self) -> Any:
            try:
                return next(self._iter)
            except StopIteration:
                raise StopAsyncIteration from None

    class _FakeCompletions:
        async def create(self, **kwargs: Any) -> Any:
            calls.append(dict(kwargs))
            if reject_effort["on"] and "reasoning_effort" in kwargs:
                err = RuntimeError("Unsupported parameter: reasoning_effort")
                err.status_code = 400  # type: ignore[attr-defined]
                raise err
            return _FakeStream(
                [
                    types.SimpleNamespace(
                        id="r1",
                        model=kwargs["model"],
                        usage=None,
                        choices=[
                            types.SimpleNamespace(
                                finish_reason="stop",
                                delta=types.SimpleNamespace(content="ok", reasoning_content="", tool_calls=None),
                            )
                        ],
                    )
                ]
            )

    class _FakeAsyncOpenAI:
        def __init__(self, **_: Any) -> None:
            self.chat = types.SimpleNamespace(completions=_FakeCompletions())

        async def close(self) -> None:
            return None

    monkeypatch.setattr(openai, "AsyncOpenAI", _FakeAsyncOpenAI)
    assert _install_hy_memory_llm_stream_guard(
        stream_enabled=True,
        min_max_tokens=8192,
        s1_reasoning_effort="low",
        s2_model="group/just-memory-deep",
        s2_reasoning_effort="medium",
    ) is True

    provider = llm_mod.LLMProvider.__new__(llm_mod.LLMProvider)
    provider.config = types.SimpleNamespace(http_transport_factory=None, llm=types.SimpleNamespace(max_tokens=8192))
    provider._llm_config = llm_mod.LLMConfig(
        model="group/just-memory",
        api_key="test-key",
        base_url="http://magpie:3425/v1",
        timeout=60,
        output_token_parameter="max_tokens",
    )
    provider._clients = weakref.WeakKeyDictionary()
    provider._client_users = weakref.WeakKeyDictionary()
    provider._retired_clients = weakref.WeakKeyDictionary()
    provider._resolve_endpoint = lambda: ("test-key", "http://magpie:3425/v1")
    provider._resolve_temperature = lambda t: t

    # Default S1 tier
    await provider._chat_completions([{"role": "user", "content": "s1"}], max_tokens=500)
    assert calls[-1]["model"] == "group/just-memory"
    assert calls[-1]["reasoning_effort"] == "low"

    # Inside S2 scope (and restored after exception)
    with pytest.raises(RuntimeError, match="boom"):
        with _llm_tier_scope("s2"):
            await provider._chat_completions([{"role": "user", "content": "s2"}], max_tokens=500)
            assert calls[-1]["model"] == "group/just-memory-deep"
            assert calls[-1]["reasoning_effort"] == "medium"
            raise RuntimeError("boom")

    # Back to S1
    await provider._chat_completions([{"role": "user", "content": "s1-again"}], max_tokens=500)
    assert calls[-1]["model"] == "group/just-memory"
    assert calls[-1]["reasoning_effort"] == "low"

    # 400 rejection of reasoning_effort retries without it
    calls.clear()
    reject_effort["on"] = True
    await provider._chat_completions([{"role": "user", "content": "fallback"}], max_tokens=500)
    assert len(calls) == 2
    assert "reasoning_effort" in calls[0]
    assert "reasoning_effort" not in calls[1]


async def test_hy_memory_llm_guard_strips_empty_system_messages(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import types
    import weakref

    import openai
    from hy_memory.agent import llm_provider as llm_mod

    monkeypatch.setattr(llm_mod, "llm_slot", lambda: _NoopAsyncCtx())
    calls: list[dict[str, Any]] = []

    class _FakeStream:
        def __init__(self, chunks: list[Any]) -> None:
            self._chunks = chunks

        def __aiter__(self) -> Any:
            self._iter = iter(self._chunks)
            return self

        async def __anext__(self) -> Any:
            try:
                return next(self._iter)
            except StopIteration:
                raise StopAsyncIteration from None

    class _FakeCompletions:
        async def create(self, **kwargs: Any) -> Any:
            calls.append(dict(kwargs))
            return _FakeStream(
                [
                    types.SimpleNamespace(
                        id="r-sys",
                        model=kwargs["model"],
                        usage=None,
                        choices=[
                            types.SimpleNamespace(
                                finish_reason="stop",
                                delta=types.SimpleNamespace(content="ok", reasoning_content="", tool_calls=None),
                            )
                        ],
                    )
                ]
            )

    class _FakeAsyncOpenAI:
        def __init__(self, **_: Any) -> None:
            self.chat = types.SimpleNamespace(completions=_FakeCompletions())

        async def close(self) -> None:
            return None

    monkeypatch.setattr(openai, "AsyncOpenAI", _FakeAsyncOpenAI)
    assert _install_hy_memory_llm_stream_guard(
        stream_enabled=True,
        min_max_tokens=8192,
        s1_reasoning_effort="low",
    ) is True

    provider = llm_mod.LLMProvider.__new__(llm_mod.LLMProvider)
    provider.config = types.SimpleNamespace(http_transport_factory=None, llm=types.SimpleNamespace(max_tokens=8192))
    provider._llm_config = llm_mod.LLMConfig(
        model="group/just-memory",
        api_key="test-key",
        base_url="http://magpie:3425/v1",
        timeout=60,
        output_token_parameter="max_tokens",
    )
    provider._clients = weakref.WeakKeyDictionary()
    provider._client_users = weakref.WeakKeyDictionary()
    provider._retired_clients = weakref.WeakKeyDictionary()
    provider._resolve_endpoint = lambda: ("test-key", "http://magpie:3425/v1")
    provider._resolve_temperature = lambda t: t

    # Empty system message is dropped
    await provider._chat_completions(
        [{"role": "system", "content": ""}, {"role": "user", "content": "hi"}],
        max_tokens=500,
    )
    assert calls[-1]["messages"] == [{"role": "user", "content": "hi"}]

    # Whitespace-only system message is dropped
    await provider._chat_completions(
        [{"role": "system", "content": "   "}, {"role": "user", "content": "hi"}],
        max_tokens=500,
    )
    assert calls[-1]["messages"] == [{"role": "user", "content": "hi"}]

    # Non-empty system message is preserved
    await provider._chat_completions(
        [{"role": "system", "content": "Be concise."}, {"role": "user", "content": "hi"}],
        max_tokens=500,
    )
    assert calls[-1]["messages"] == [
        {"role": "system", "content": "Be concise."},
        {"role": "user", "content": "hi"},
    ]


def test_s2_resilience_partial_json_recovery(monkeypatch: pytest.MonkeyPatch) -> None:
    from hy_memory.pipelines import system2_agent as s2_mod

    orig_parse = s2_mod._parse_operations_json
    orig_run = s2_mod.run_system2_agent
    monkeypatch.setattr(s2_mod, "_parse_operations_json", orig_parse)
    monkeypatch.setattr(s2_mod, "run_system2_agent", orig_run)

    assert _install_hy_memory_s2_resilience_guard() is True
    wrapped_parse = s2_mod._parse_operations_json
    assert _install_hy_memory_s2_resilience_guard() is True
    assert s2_mod._parse_operations_json is wrapped_parse

    # (a) Truncated fenced JSON array: recover complete op dicts and strictly drop cut-off tail
    truncated_fenced = (
        "[Note] Here are the ops:\n"
        "```json\n"
        "[\n"
        '  {"op": "create_schema", "content": "偏好手冲 [咖啡]", "evidence_list": ["f1", "f2"]},\n'
        '  {"op": "skip_fact", "node_id": "f3"},\n'
        '  {"op": "create_schema", "content": "被截断的尾'
    )
    recovered = s2_mod._parse_operations_json(truncated_fenced)
    assert recovered == [
        {"op": "create_schema", "content": "偏好手冲 [咖啡]", "evidence_list": ["f1", "f2"]},
        {"op": "skip_fact", "node_id": "f3"},
    ]

    # Raw unclosed JSON array without code fence
    truncated_raw = '[{"op": "add_evidence", "node_id": "s1", "evidence_list": ["f4"]}, {"op": "skip_fact", "nod'
    assert s2_mod._parse_operations_json(truncated_raw) == [
        {"op": "add_evidence", "node_id": "s1", "evidence_list": ["f4"]}
    ]

    # Complete valid JSON still parses normally via original parser
    valid_json = '```json\n[{"op": "skip_fact", "node_id": "f9"}]\n```'
    assert s2_mod._parse_operations_json(valid_json) == [{"op": "skip_fact", "node_id": "f9"}]

    # Non-op dict or garbage returns None
    assert s2_mod._parse_operations_json("totally unparsable garbage") is None
    assert s2_mod._parse_operations_json('[{"not_an_op": 1}, {"op": "cut') is None
    assert s2_mod._parse_operations_json('[{"op": "cut_off_first') is None


async def test_s2_resilience_guard_retry_with_downgraded_reasoning_and_bumped_tokens(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    from hy_memory.pipelines import system2_agent as s2_mod

    observed: list[dict[str, Any]] = []

    async def _fake_run_s2(
        materials: dict[str, Any],
        tool_executor: Any,
        config: Any,
        max_iterations: int = 10,
        language: str | None = None,
    ) -> dict[str, Any]:
        observed.append(
            {
                "env_max_tokens": os.environ.get("MEMORY_EVOLING_MAX_TOKENS"),
                "s2_effort": _LLM_STREAM_GUARD_STATE.get("s2_reasoning_effort"),
                "s2_min_max_tokens": _LLM_STREAM_GUARD_STATE.get("s2_min_max_tokens"),
            }
        )
        if len(observed) == 1:
            return {
                "success": False,
                "failure_kind": "invalid_operations_json",
                "error": "System2 response was not a complete JSON operation array",
                "finish_reason": "length",
                "truncated": True,
                "total_prompt_tokens": 1000,
                "total_completion_tokens": 12000,
                "elapsed_ms": 500.0,
            }
        return {
            "success": True,
            "tool_calls": [{"tool": "create_graph_node", "args": {"op": "create_schema"}}],
            "tool_call_log": [{"tool": "create_graph_node"}],
            "total_prompt_tokens": 1100,
            "total_completion_tokens": 4000,
            "total_tokens": 5100,
            "elapsed_ms": 300.0,
            "state_change_count": 1,
            "handled_candidate_ids": ["f1", "f2"],
        }

    monkeypatch.setattr(s2_mod, "run_system2_agent", _fake_run_s2)
    monkeypatch.setenv("MEMORY_EVOLING_MAX_TOKENS", "12000")
    monkeypatch.setitem(_LLM_STREAM_GUARD_STATE, "s2_reasoning_effort", "low")
    monkeypatch.setitem(_LLM_STREAM_GUARD_STATE, "s2_min_max_tokens", 12000)

    assert _install_hy_memory_s2_resilience_guard() is True

    cfg = SimpleNamespace(llm=SimpleNamespace(agent_max_tokens=12000))
    materials = {"clusters": [{"facts": [{"node_id": "f1"}, {"node_id": "f2"}]}]}
    res = await s2_mod.run_system2_agent(
        materials=materials,
        tool_executor=SimpleNamespace(tool_call_log=[]),
        config=cfg,
    )

    assert res["success"] is True
    assert len(observed) == 2
    assert observed[0] == {"env_max_tokens": "12000", "s2_effort": "low", "s2_min_max_tokens": 12000}
    # Retry bumps max_tokens to min(32768, max(12000*2, 24576)) == 24576 and forces reasoning_effort="none"
    assert observed[1] == {"env_max_tokens": "24576", "s2_effort": "none", "s2_min_max_tokens": 24576}
    assert res["total_prompt_tokens"] == 2100
    assert res["total_completion_tokens"] == 16000
    assert res["elapsed_ms"] == 800.0
    # Environment and guard state are cleanly restored after retry
    assert os.environ.get("MEMORY_EVOLING_MAX_TOKENS") == "12000"
    assert _LLM_STREAM_GUARD_STATE.get("s2_reasoning_effort") == "low"
    assert _LLM_STREAM_GUARD_STATE.get("s2_min_max_tokens") == 12000


async def test_s2_resilience_guard_bisects_cluster_and_merges_results(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    from hy_memory.pipelines import system2_agent as s2_mod

    seen_sizes: list[int] = []

    async def _fake_run_s2(
        materials: dict[str, Any],
        tool_executor: Any,
        config: Any,
        max_iterations: int = 10,
        language: str | None = None,
    ) -> dict[str, Any]:
        facts = materials["clusters"][0]["facts"]
        seen_sizes.append(len(facts))
        if len(facts) > 4:
            return {
                "success": False,
                "failure_kind": "invalid_operations_json",
                "error": "System2 response was not a complete JSON operation array",
                "finish_reason": "length",
                "truncated": True,
                "total_prompt_tokens": 100,
                "total_completion_tokens": 200,
                "elapsed_ms": 50.0,
            }
        ids = [f["node_id"] for f in facts]
        log_entry = {"tool": "create_graph_node", "ids": ids}
        tool_executor.tool_call_log.append(log_entry)
        return {
            "success": True,
            "tool_calls": [{"tool": "create_graph_node", "ids": ids}],
            "tool_call_log": tool_executor.tool_call_log,
            "agent_reasoning": f"done:{','.join(ids)}",
            "total_prompt_tokens": 50,
            "total_completion_tokens": 80,
            "total_tokens": 130,
            "elapsed_ms": 25.0,
            "iterations": 1,
            "operations_count": len(ids),
            "state_change_count": 1,
            "operation_failures": 0,
            "handled_candidate_ids": ids,
            "rejected_candidate_ids": [],
            "finish_reason": "stop",
            "truncated": False,
        }

    monkeypatch.setattr(s2_mod, "run_system2_agent", _fake_run_s2)
    assert _install_hy_memory_s2_resilience_guard() is True

    cfg = SimpleNamespace(llm=SimpleNamespace(agent_max_tokens=24576))
    executor = SimpleNamespace(tool_call_log=[])
    facts = [{"node_id": f"f{i}", "content": f"fact {i}"} for i in range(1, 9)]
    materials = {"clusters": [{"facts": facts, "centroid_text": "topic"}], "stats": {"clustered_facts_count": 8}}

    res = await s2_mod.run_system2_agent(materials=materials, tool_executor=executor, config=cfg)

    # Initial attempt (8) + retry (8) + left half (4) + right half (4)
    assert seen_sizes == [8, 8, 4, 4]
    assert res["success"] is True
    assert res["bisected"] is True
    assert res["handled_candidate_ids"] == [f"f{i}" for i in range(1, 9)]
    assert res["state_change_count"] == 2
    assert len(res["tool_calls"]) == 2
    # Shared tool_call_log must not be duplicated when merging halves
    assert len(res["tool_call_log"]) == 2
    assert res["total_prompt_tokens"] == 300
    assert res["total_completion_tokens"] == 560
    assert res["elapsed_ms"] == 150.0


async def test_evolve_error_classification_truncation_502_vs_ultra_409(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient
    from pydantic import SecretStr

    from personal_memory.api import create_app
    from personal_memory.auth import AuthPolicyService, TokenPolicy
    from personal_memory.db import GovernanceStore
    from personal_memory.service import MemoryGateway

    class _ErrorStubClient:
        mode = "ultra"

        def __init__(self, resp: dict[str, Any]) -> None:
            self._resp = resp

        def evolve(self, **_: Any) -> dict[str, Any]:
            return dict(self._resp)

        def sweep(self, **_: Any) -> dict[str, Any]:
            return dict(self._resp)

    # 1. Truncation / incomplete JSON array must raise EngineUpstreamError (HTTP 502), NOT 409
    trunc_adapter = HyMemoryAdapter(
        client=_ErrorStubClient(
            {
                "success": False,
                "error": "System2 response was not a complete JSON operation array",
            }
        )
    )
    with pytest.raises(EngineUpstreamError, match="complete JSON operation array"):
        await trunc_adapter.evolve(owner="user:a", domain="thought")

    store = GovernanceStore(tmp_path / "err_502.db")
    auth_service = AuthPolicyService(
        [
            TokenPolicy(
                id="tok-1",
                secret=SecretStr("secret-tok"),
                owners=("user:a",),
                read_domains=("thought",),
                write_domains=("thought",),
            )
        ]
    )
    app_502 = create_app(
        gateway=MemoryGateway(store=store, engine=trunc_adapter),
        auth_service=auth_service,
        enable_mcp=False,
    )
    with TestClient(app_502) as client:
        resp_502 = client.post(
            "/v1/memories/evolve",
            headers={"Authorization": "Bearer secret-tok"},
            json={"domain": "thought"},
        )
        assert resp_502.status_code == 502
        assert "complete JSON operation array" in resp_502.json()["detail"]

    # 2. Genuine ultra-mode precondition still raises EnginePreconditionError (HTTP 409)
    precond_adapter = HyMemoryAdapter(
        client=_ErrorStubClient(
            {
                "success": False,
                "error": "evolve() requires mode='ultra', but this client is mode='pro'.",
            }
        )
    )
    with pytest.raises(EnginePreconditionError, match="ultra"):
        await precond_adapter.evolve(owner="user:a", domain="thought")

    app_409 = create_app(
        gateway=MemoryGateway(store=store, engine=precond_adapter),
        auth_service=auth_service,
        enable_mcp=False,
    )
    with TestClient(app_409) as client:
        resp_409 = client.post(
            "/v1/memories/evolve",
            headers={"Authorization": "Bearer secret-tok"},
            json={"domain": "thought"},
        )
        assert resp_409.status_code == 409
    store.close()


async def test_sweeper_kuzu_guard_handles_kuzu_list_rows_and_neo4j_dict_rows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from hy_memory.pipelines.cross_domain_sweeper import CrossDomainSweeper

    orig_fetch = CrossDomainSweeper._fetch_basics_with_beh
    monkeypatch.setattr(CrossDomainSweeper, "_fetch_basics_with_beh", orig_fetch)

    assert _install_hy_memory_sweeper_kuzu_guard() is True
    wrapped = CrossDomainSweeper._fetch_basics_with_beh
    assert _install_hy_memory_sweeper_kuzu_guard() is True
    assert CrossDomainSweeper._fetch_basics_with_beh is wrapped

    class _FakeKuzuStore:
        async def _run(self, query: str, params: dict[str, Any] | None = None) -> list[list[Any]]:
            assert "beh_embedding" in query
            assert params == {"ik": "user:a::thought"}
            return [["n1", "schema 1", [0.1, 0.2], [0.3, 0.4]]]

    class _FakeNeo4jStore:
        async def _run(self, query: str, params: dict[str, Any] | None = None) -> list[dict[str, Any]]:
            return [{"node_id": "n2", "content": "schema 2", "embedding": [0.5], "beh_embedding": [0.6]}]

    sweeper_kuzu = object.__new__(CrossDomainSweeper)
    sweeper_kuzu.graph_store = _FakeKuzuStore()
    sweeper_kuzu._isolation_key = "user:a::thought"
    rows_kuzu = await sweeper_kuzu._fetch_basics_with_beh()
    assert rows_kuzu == [
        {"node_id": "n1", "content": "schema 1", "embedding": [0.1, 0.2], "beh_embedding": [0.3, 0.4]}
    ]

    sweeper_neo4j = object.__new__(CrossDomainSweeper)
    sweeper_neo4j.graph_store = _FakeNeo4jStore()
    sweeper_neo4j._isolation_key = "user:a::thought"
    rows_neo4j = await sweeper_neo4j._fetch_basics_with_beh()
    assert rows_neo4j == [
        {"node_id": "n2", "content": "schema 2", "embedding": [0.5], "beh_embedding": [0.6]}
    ]
