"""Unit tests for service.py (MemoryGateway governance workflows)."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import SecretStr

from personal_memory.auth import AuthorizationError, TokenPolicy
from personal_memory.db import GovernanceStore
from personal_memory.engine import EngineMemoryItem, FakeMemoryEngine
from personal_memory.router import DefaultSourceRouter, RoutingContext, RoutingDecision
from personal_memory.s3_archive import S3ArchiveClient
from personal_memory.service import (
    IngestionInput,
    MemoryGateway,
    NotFoundError,
    PreconditionError,
    ServiceUnavailableError,
)


def _make_policies() -> dict[str, TokenPolicy]:
    return {
        "user_a": TokenPolicy(
            id="agy-a",
            secret=SecretStr("tok-a"),
            owners=("user:a",),
            read_domains=("thought", "voice", "work"),
            write_domains=("thought", "voice", "work"),
        ),
        "user_a_limited": TokenPolicy(
            id="agy-a-limited",
            secret=SecretStr("tok-a-lim"),
            owners=("user:a",),
            read_domains=("thought", "voice"),
            write_domains=("thought", "voice"),
        ),
        "user_a_write_only": TokenPolicy(
            id="memos-a",
            secret=SecretStr("tok-memos-a"),
            owners=("user:a",),
            read_domains=(),
            write_domains=("thought",),
            memos_creator="users/alice",
        ),
        "user_b": TokenPolicy(
            id="agy-b",
            secret=SecretStr("tok-b"),
            owners=("user:b",),
            read_domains=("thought", "voice"),
            write_domains=("thought", "voice"),
        ),
        "couple": TokenPolicy(
            id="emotion-couple",
            secret=SecretStr("tok-couple"),
            owners=("space:couple_1",),
            read_domains=("emotion_shared",),
            write_domains=("emotion_shared",),
        ),
    }


async def test_multi_tenant_owner_and_domain_isolation(tmp_path: Path) -> None:
    policies = _make_policies()
    store = GovernanceStore(tmp_path / "app.db")
    engine = FakeMemoryEngine()
    gateway = MemoryGateway(store=store, engine=engine)

    await gateway.ingest(
        policies["user_a"],
        IngestionInput(
            source_type="memos",
            source_ref="memos/a1",
            text="A 的个人思考：喜欢静谧的清晨咖啡",
            tags=["morning"],
        ),
    )
    await gateway.ingest(
        policies["user_a"],
        IngestionInput(
            source_type="anker_voice",
            source_ref="lark:v1",
            text="A 的语音记录：今天讨论了咖啡豆采购计划",
            tags=["coffee"],
            metadata={"raw_ref": {"provider": "lark", "doc_token": "doc_v1", "url": "https://lark/v1"}},
        ),
    )
    await gateway.ingest(
        policies["user_a"],
        IngestionInput(
            source_type="memos",
            source_ref="memos/a_work",
            domain="work",
            text="A 的工作计划：咖啡馆联名项目评审",
        ),
    )
    await gateway.ingest(
        policies["user_b"],
        IngestionInput(
            source_type="memos",
            source_ref="memos/b1",
            text="B 的个人思考：喜欢清晨手冲咖啡",
        ),
    )

    # Distinct owner isolation
    res_a = await gateway.search(policies["user_a_limited"], query="咖啡")
    assert res_a.owner == "user:a"
    assert set(res_a.domains) == {"thought", "voice"}
    assert len(res_a.items) == 2
    assert all(item.owner == "user:a" for item in res_a.items)
    assert {item.domain for item in res_a.items} == {"thought", "voice"}

    voice_hit = next(i for i in res_a.items if i.domain == "voice")
    assert voice_hit.raw_ref == {"provider": "lark", "doc_token": "doc_v1", "url": "https://lark/v1"}
    assert voice_hit.source_ref == "lark:v1"

    # Cross-owner and cross-domain denials
    with pytest.raises(AuthorizationError):
        await gateway.search(policies["couple"], owner="user:a", query="咖啡")
    with pytest.raises(AuthorizationError):
        await gateway.search(policies["couple"], domains=["thought"], query="咖啡")
    with pytest.raises(AuthorizationError):
        await gateway.search(policies["user_a_write_only"], query="咖啡")
    with pytest.raises(AuthorizationError):
        await gateway.list_memories(policies["user_a_write_only"])

    # Unauthorized explicit domain override on ingest rejected
    with pytest.raises(AuthorizationError):
        await gateway.ingest(
            policies["user_a_limited"],
            IngestionInput(source_type="memos", source_ref="memos/denied", domain="finance", text="budget"),
        )

    # Search audit log written
    search_logs = store.list_audit_logs(owner="user:a", action="search")
    assert len(search_logs) == 1
    assert search_logs[0].token_id == "agy-a-limited"
    assert set(search_logs[0].memory_ids) == {i.memory_id for i in res_a.items}
    store.close()


async def test_idempotent_ingest_and_stale_memory_replacement(tmp_path: Path) -> None:
    policies = _make_policies()
    store = GovernanceStore(tmp_path / "app.db")
    engine = FakeMemoryEngine(extract_fn=lambda text: [s.strip() for s in text.split(";") if s.strip()])
    gateway = MemoryGateway(store=store, engine=engine)

    inp = IngestionInput(
        source_type="memos",
        source_ref="memos/100",
        text="事实一：打算学习 Rust; 事实二：每周跑步三次",
        tags=["plan"],
        recorded_at="2026-03-01T12:00:00Z",
    )
    first = await gateway.ingest(policies["user_a"], inp)
    assert first.status == "created"
    assert first.domain == "thought"
    assert len(first.memory_ids) == 2

    # Identical re-ingest -> unchanged no-op
    second = await gateway.ingest(policies["user_a"], inp)
    assert second.status == "unchanged"
    assert second.memory_ids == first.memory_ids
    assert len(engine.items) == 2

    # Changed content -> deletes stale linked memories and writes updated ones
    updated_inp = inp.model_copy(update={"text": "事实一：改为专注 Python 异步架构"})
    third = await gateway.ingest(policies["user_a"], updated_inp)
    assert third.status == "updated"
    assert set(third.replaced_memory_ids) == set(first.memory_ids)
    assert len(third.memory_ids) == 1
    assert len(engine.items) == 1
    for stale_id in first.memory_ids:
        assert await engine.get(memory_id=stale_id) is None

    store.close()


async def test_individual_update_delete_and_cascade_delete_by_source(tmp_path: Path) -> None:
    policies = _make_policies()
    store = GovernanceStore(tmp_path / "app.db")
    engine = FakeMemoryEngine(extract_fn=lambda text: [s.strip() for s in text.split(";") if s.strip()])
    gateway = MemoryGateway(store=store, engine=engine)

    res_a = await gateway.ingest(
        policies["user_a"],
        IngestionInput(
            source_type="memos",
            source_ref="memos/abc123",
            text="A 事实1; A 事实2",
        ),
    )
    res_b = await gateway.ingest(
        policies["user_b"],
        IngestionInput(
            source_type="memos",
            source_ref="memos/abc123",
            text="B 事实1",
        ),
    )

    # Cross-owner update & delete rejected without mutating target
    with pytest.raises(AuthorizationError):
        await gateway.delete_memory(policies["user_a"], memory_id=res_b.memory_ids[0])
    with pytest.raises(AuthorizationError):
        await gateway.update_memory(policies["user_a"], memory_id=res_b.memory_ids[0], content="hacked")
    assert (await engine.get(memory_id=res_b.memory_ids[0])).content == "B 事实1"  # type: ignore[union-attr]

    # Authorized individual update
    updated = await gateway.update_memory(
        policies["user_a"],
        memory_id=res_a.memory_ids[0],
        content="A 修正后的事实1",
    )
    assert updated.content == "A 修正后的事实1"
    assert updated.source_ref == "memos/abc123"

    # Authorized list
    listed = await gateway.list_memories(policies["user_a"], source_type="memos")
    assert len(listed) == 2

    # Cascade delete by source removes all A linked memories and leaves B intact
    deleted = await gateway.delete_by_source(
        policies["user_a"],
        source_type="memos",
        source_ref="memos/abc123",
    )
    assert deleted.deleted is True
    assert set(deleted.deleted_memory_ids) == set(res_a.memory_ids)
    for mid in res_a.memory_ids:
        assert await engine.get(memory_id=mid) is None
    assert await engine.get(memory_id=res_b.memory_ids[0]) is not None
    assert store.get_ingestion_by_source("user:a", "memos", "memos/abc123").status == "deleted"  # type: ignore[union-attr]

    # Deleting non-existent memory_id raises NotFoundError
    with pytest.raises(NotFoundError):
        await gateway.delete_memory(policies["user_a"], memory_id="nonexistent")

    store.close()


async def test_replay_rebuilds_active_records_with_upgraded_router(tmp_path: Path) -> None:
    policies = _make_policies()
    store = GovernanceStore(tmp_path / "app.db")
    engine = FakeMemoryEngine()
    gateway = MemoryGateway(store=store, engine=engine)

    first = await gateway.ingest(
        policies["user_a"],
        IngestionInput(
            source_type="memos",
            source_ref="memos/keep",
            text="记录一个工作复盘想法",
            tags=["work_tag"],
        ),
    )
    await gateway.ingest(
        policies["user_a"],
        IngestionInput(
            source_type="memos",
            source_ref="memos/removed",
            text="将被删除的旧笔记",
        ),
    )
    await gateway.delete_by_source(policies["user_a"], source_type="memos", source_ref="memos/removed")

    # Simulate switching to a new router rule + fresh/wiped engine index
    class UpgradedTagRouter:
        def resolve(self, ctx: RoutingContext) -> RoutingDecision:
            if "work_tag" in ctx.tags:
                return RoutingDecision(domain="work", tags=list(ctx.tags), reason="upgraded_rule")
            return DefaultSourceRouter().resolve(ctx)

    rebuilt_gateway = MemoryGateway(store=store, engine=engine, router=UpgradedTagRouter())
    summary = await rebuilt_gateway.replay(policies["user_a"], owner="user:a", re_route=True, clear_engine=True)

    assert summary.processed == 1
    assert summary.succeeded == 1
    assert summary.failed == 0
    assert summary.cleared_count == 1

    # Old ID gone, new ID linked under upgraded 'work' domain, deleted memo NOT re-ingested
    assert await engine.get(memory_id=first.memory_ids[0]) is None
    recalled = await rebuilt_gateway.search(policies["user_a"], domains=["work"], query="复盘")
    assert len(recalled.items) == 1
    assert recalled.items[0].domain == "work"
    assert recalled.items[0].source_ref == "memos/keep"
    assert recalled.items[0].memory_id != first.memory_ids[0]

    deleted_search = await rebuilt_gateway.search(policies["user_a"], query="旧笔记")
    assert deleted_search.items == []

    store.close()


async def test_extracted_facts_idempotency_validation_and_replay(tmp_path: Path) -> None:
    policies = _make_policies()
    store = GovernanceStore(tmp_path / "app.db")
    # Extractor would split by ';', proving add_extracted bypasses extract_fn
    engine = FakeMemoryEngine(extract_fn=lambda text: text.split(";"))
    gateway = MemoryGateway(store=store, engine=engine)

    # Mutual exclusivity validation
    with pytest.raises(ValueError, match="not both"):
        IngestionInput(
            source_type="agent",
            source_ref="agent/bad1",
            text="hello",
            extracted_facts=["fact 1"],
        )
    with pytest.raises(ValueError, match="must be provided"):
        IngestionInput(source_type="agent", source_ref="agent/bad2")
    with pytest.raises(ValueError, match="at least one"):
        IngestionInput(source_type="agent", source_ref="agent/bad3", extracted_facts=["  "])

    inp = IngestionInput(
        source_type="agent",
        source_ref="agent/1",
        extracted_facts=["偏好深烘咖啡; 不加糖", "计划周六慢跑五公里"],
        tags=["habit"],
        language="zh-Hans",
    )
    first = await gateway.ingest(policies["user_a"], inp)
    assert first.status == "created"
    assert len(first.memory_ids) == 2
    assert engine.last_add_extracted_kwargs["language"] == "zh-Hans"
    assert engine.last_add_extracted_kwargs["contents"] == ["偏好深烘咖啡; 不加糖", "计划周六慢跑五公里"]

    # Idempotent re-ingest
    second = await gateway.ingest(policies["user_a"], inp)
    assert second.status == "unchanged"
    assert second.memory_ids == first.memory_ids

    # Replay re-ingests via add_extracted (still 2 facts, NOT split by ';')
    engine.last_add_extracted_kwargs = {}
    replay_res = await gateway.replay(policies["user_a"], owner="user:a", re_route=False, clear_engine=True)
    assert replay_res.processed == 1
    assert replay_res.succeeded == 1
    assert engine.last_add_extracted_kwargs["contents"] == ["偏好深烘咖啡; 不加糖", "计划周六慢跑五公里"]

    store.close()


async def test_advanced_search_and_unified_engine_list(tmp_path: Path) -> None:
    policies = _make_policies()
    store = GovernanceStore(tmp_path / "app.db")
    engine = FakeMemoryEngine()
    gateway = MemoryGateway(store=store, engine=engine)

    created = await gateway.ingest(
        policies["user_a"],
        IngestionInput(
            source_type="memos",
            source_ref="memos/recent",
            text="近期计划去成都出差",
            recorded_at="2026-08-20T10:00:00+08:00",
        ),
    )
    await gateway.ingest(
        policies["user_a"],
        IngestionInput(
            source_type="memos",
            source_ref="memos/old",
            text="去年计划去成都旅游",
            recorded_at="2025-01-01T10:00:00+08:00",
        ),
    )
    # Seed L6 schema & L7 intention nodes directly in engine
    engine.seed_item(
        EngineMemoryItem(
            memory_id="schema_a1",
            content="用户习惯制定结构化出差计划",
            owner="user:a",
            domain="thought",
            layer="l6_schema",
            status="active",
        )
    )
    engine.seed_item(
        EngineMemoryItem(
            memory_id="intent_a1",
            content="下周预订成都机票",
            owner="user:a",
            domain="thought",
            layer="l7_intention",
            status="active",
        )
    )
    engine.seed_item(
        EngineMemoryItem(
            memory_id="schema_b1",
            content="其他用户的 schema",
            owner="user:b",
            domain="thought",
            layer="l6_schema",
            status="active",
        )
    )

    # Advanced search: created_after filters out 2025 memo; intention_limit enables L7; layer populated
    res = await gateway.search(
        policies["user_a"],
        query="成都",
        search_mode="agentic",
        intention_limit=5,
        created_after="2026-01-01T00:00:00+08:00",
        rerank=False,
    )
    assert engine.last_search_kwargs["search_mode"] == "agentic"
    assert engine.last_search_kwargs["rerank"] is False
    assert {i.layer for i in res.items} >= {"l2_fact", "l7_intention"}
    assert all(i.source_ref != "memos/old" for i in res.items)

    # Invalid layer/search_mode rejected
    with pytest.raises(ValueError, match="search_mode"):
        await gateway.search(policies["user_a"], query="成都", search_mode="invalid")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="layer"):
        await gateway.search(policies["user_a"], query="成都", layers=["l99_bogus"])

    # Default list_memories uses v1 SQLite path (returns only linked records: 2)
    v1_list = await gateway.list_memories(policies["user_a"])
    assert len(v1_list) == 2

    # Engine-layer list_memories filters by layers + with_evolution and stays isolated to user:a
    schema_list = await gateway.list_memories(
        policies["user_a"],
        layers=["l6_schema"],
        with_evolution=True,
    )
    assert [i.memory_id for i in schema_list] == ["schema_a1"]
    assert schema_list[0].layer == "l6_schema"
    assert schema_list[0].status == "active"
    assert schema_list[0].evolution is not None

    # Linked item enriched with source_ref even in engine-layer mode
    fact_list = await gateway.list_memories(
        policies["user_a"],
        layers=["l2_fact"],
        source_ref="memos/recent",
    )
    assert [i.memory_id for i in fact_list] == created.memory_ids
    assert fact_list[0].source_ref == "memos/recent"

    store.close()


async def test_profile_cognition_stats_and_history_governance(tmp_path: Path) -> None:
    policies = _make_policies()
    store = GovernanceStore(tmp_path / "app.db")
    engine = FakeMemoryEngine(mode="pro", enable_graph=False)
    engine.set_profile(
        "user:a",
        profile={"summary": "技术工程师"},
        basic_info=[{"memory_id": "bi_1", "content": "常驻成都"}],
    )
    gateway = MemoryGateway(store=store, engine=engine)

    ing_a = await gateway.ingest(
        policies["user_a"],
        IngestionInput(source_type="memos", source_ref="memos/a1", text="初始内容"),
    )
    await gateway.update_memory(policies["user_a"], memory_id=ing_a.memory_ids[0], content="修改后内容")
    await gateway.ingest(
        policies["user_a"],
        IngestionInput(source_type="memos", source_ref="memos/work1", domain="work", text="工作记录"),
    )
    ing_b = await gateway.ingest(
        policies["user_b"],
        IngestionInput(source_type="memos", source_ref="memos/b1", text="B 内容"),
    )

    # Profile: authorized ok; write-only & cross-owner rejected
    prof = await gateway.get_profile(policies["user_a"])
    assert prof.profile == {"summary": "技术工程师"}
    assert len(prof.basic_info) == 1
    with pytest.raises(AuthorizationError):
        await gateway.get_profile(policies["user_a_write_only"])
    with pytest.raises(AuthorizationError):
        await gateway.get_profile(policies["user_b"], owner="user:a")

    # Stats: limited token sees only thought+voice, NOT work
    stats = await gateway.get_stats(policies["user_a_limited"])
    assert stats.active_records == 1
    assert stats.linked_memories == 1
    assert stats.by_domain == {"thought": 1}
    assert "work" not in stats.by_domain
    with pytest.raises(AuthorizationError):
        await gateway.get_stats(policies["user_a_write_only"])

    # Per-memory history: authorized ok, cross-owner 403, missing 404
    hist = await gateway.get_memory_history(policies["user_a"], memory_id=ing_a.memory_ids[0])
    assert [e.event for e in hist.entries] == ["ADD", "UPDATE"]
    with pytest.raises(AuthorizationError):
        await gateway.get_memory_history(policies["user_a"], memory_id=ing_b.memory_ids[0])
    with pytest.raises(AuthorizationError):
        await gateway.get_memory_history(policies["user_a_write_only"], memory_id=ing_a.memory_ids[0])
    with pytest.raises(NotFoundError):
        await gateway.get_memory_history(policies["user_a"], memory_id="missing_id")

    # Global recent history: limited token sees only thought+voice (no work, no user:b)
    recent = await gateway.get_recent_history(policies["user_a_limited"], limit=20)
    assert all(e.domain in {"thought", "voice"} for e in recent.entries)
    assert len(recent.entries) == 2
    with pytest.raises(AuthorizationError):
        await gateway.get_recent_history(policies["user_a_limited"], domains=["work"])
    with pytest.raises(AuthorizationError):
        await gateway.get_recent_history(policies["user_a_write_only"])

    # Evolve / sweep / build_graph preconditions & authorization
    with pytest.raises(PreconditionError, match="ultra"):
        await gateway.evolve(policies["user_a"], domain="thought")
    with pytest.raises(PreconditionError, match="ultra"):
        await gateway.sweep(policies["user_a"], domains=["thought"])
    with pytest.raises(PreconditionError, match="HY_MEMORY_ENABLE_GRAPH"):
        await gateway.build_memory_graph(policies["user_a"], domain="thought")
    with pytest.raises(AuthorizationError):
        await gateway.evolve(policies["user_a_limited"], domain="work")

    # Enable ultra + graph
    engine.mode = "ultra"
    engine.enable_graph = True
    ev = await gateway.evolve(policies["user_a"], domain="thought", max_batches=2, language="zh-Hans")
    assert ev.success is True and ev.tasks_processed == 1
    assert engine.last_evolve_kwargs["language"] == "zh-Hans"

    sw = await gateway.sweep(policies["user_a"], domains=["thought", "work"], language="zh-Hans")
    assert sw.success is True and len(sw.results) == 2

    gb = await gateway.build_memory_graph(policies["user_a"], domain="thought", clear_first=True)
    assert gb.success is True and gb.nodes == 1

    # Restricted token calling build_memory_graph(domain=None) must be rejected when unauthorized domains exist
    with pytest.raises(AuthorizationError):
        await gateway.build_memory_graph(policies["user_a_limited"], domain=None, clear_first=True)

    store.close()


async def test_ownership_verified_s3_archive_retrieval(tmp_path: Path) -> None:
    policies = _make_policies()
    store = GovernanceStore(tmp_path / "app.db")
    engine = FakeMemoryEngine()

    class _CountingS3Client:
        def __init__(self) -> None:
            self.get_calls: list[tuple[str, str]] = []
            self.data: dict[tuple[str, str], bytes] = {
                ("personal-memory", "voice/2026/10/a.md"): "# 归档正文\n内容".encode(),
                ("personal-memory", "secrets/unlinked.txt"): b"TOP SECRET",
            }

        def get_object(self, *, Bucket: str, Key: str) -> dict[str, object]:
            self.get_calls.append((Bucket, Key))
            import io

            return {"Body": io.BytesIO(self.data[(Bucket, Key)])}

    # Unconfigured S3 -> ServiceUnavailableError (503)
    gw_no_s3 = MemoryGateway(store=store, engine=engine, s3_archive=None)
    with pytest.raises(ServiceUnavailableError):
        await gw_no_s3.get_archive_text(policies["user_a"], uri="s3://personal-memory/voice/2026/10/a.md")

    fake_boto = _CountingS3Client()
    s3_client = S3ArchiveClient(client=fake_boto, bucket="personal-memory", prefix="voice")
    gateway = MemoryGateway(store=store, engine=engine, s3_archive=s3_client)

    md_key = "voice/2026/10/a.md"
    md_uri = f"s3://personal-memory/{md_key}"
    await gateway.ingest(
        policies["user_a"],
        IngestionInput(
            source_type="anker_voice",
            source_ref="lark:minute:m_a",
            text="语音内容",
            metadata={"raw_ref": {"provider": "s3", "doc_token": md_key, "url": md_uri}},
        ),
    )
    # Non-S3 raw_ref whose doc_token matches an unlinked S3 key must NOT authorize S3 reads
    await gateway.ingest(
        policies["user_a"],
        IngestionInput(
            source_type="anker_voice",
            source_ref="lark:doc:spoof",
            text="非 S3 引用",
            metadata={"raw_ref": {"provider": "lark", "doc_token": "secrets/unlinked.txt"}},
        ),
    )

    # Reject arbitrary unlinked key (even with spoofed non-S3 raw_ref), foreign bucket, cross-owner, and write-only
    with pytest.raises(AuthorizationError):
        await gateway.get_archive_text(policies["user_a"], uri="s3://personal-memory/secrets/unlinked.txt")
    with pytest.raises(AuthorizationError):
        await gateway.get_archive_text(policies["user_a"], uri="s3://other-bucket/voice/2026/10/a.md")
    with pytest.raises(AuthorizationError):
        await gateway.get_archive_text(policies["user_b"], uri=md_uri)
    with pytest.raises(AuthorizationError):
        await gateway.get_archive_text(policies["user_a_write_only"], uri=md_uri)
    assert fake_boto.get_calls == [], "S3 must NEVER be contacted on unauthorized requests"

    # Authorized owner reads by full URI and bare key
    res1 = await gateway.get_archive_text(policies["user_a"], uri=md_uri)
    assert res1.content == "# 归档正文\n内容"
    assert res1.owner == "user:a" and res1.domain == "voice" and res1.source_ref == "lark:minute:m_a"

    res2 = await gateway.get_archive_text(policies["user_a"], uri=md_key)
    assert res2.uri == md_uri and res2.content == "# 归档正文\n内容"
    assert len(fake_boto.get_calls) == 2

    # Audit log recorded
    archive_logs = store.list_audit_logs(owner="user:a", action="archive_read")
    assert len(archive_logs) == 2

    store.close()

