"""Unit tests for the two-stage Memos gatekeeper and webhook integration."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pydantic import SecretStr

from personal_memory.auth import TokenPolicy
from personal_memory.db import GovernanceStore
from personal_memory.engine import FakeMemoryEngine
from personal_memory.memos_gatekeeper import (
    QUOTE_FRAMING_PREFIX,
    MemosGatekeeper,
    apply_quote_framing,
)
from personal_memory.memos_webhook import handle_memos_webhook
from personal_memory.service import MemoryGateway


def _policy(*write_domains: str) -> TokenPolicy:
    domains = write_domains or ("thought", "work", "health", "finance", "emotion_private")
    return TokenPolicy(
        id="memos-scarleast",
        secret=SecretStr("tok"),
        owners=("user:scarleast",),
        read_domains=(),
        write_domains=tuple(domains),
        memos_creator="users/scarleast",
    )


def _gateway(tmp_path: Path) -> MemoryGateway:
    return MemoryGateway(store=GovernanceStore(tmp_path / "app.db"), engine=FakeMemoryEngine())


async def test_rule_blacklist_boilerplate_short_and_force_allow() -> None:
    gk = MemosGatekeeper(enabled=True, ai_enabled=False, min_chars=12)

    joke = await gk.evaluate(content="一个很长很好笑的网络段子哈哈哈真的笑死我了", tags=["言论/段子"])
    assert joke.ingest is False and joke.stage == "rule" and joke.kind == "blacklisted"

    dream = await gk.evaluate(content="昨晚梦见我在华山后山看到三扇门都被封死了", tags=["随想/梦境"])
    assert dream.ingest is False and dream.kind == "blacklisted"

    bill = await gk.evaluate(content="本月外卖餐饮账单合计两千元整", tags=["账单/餐饮"])
    assert bill.ingest is False and bill.kind == "blacklisted"

    explicit_skip = await gk.evaluate(content="这是一条我不想进入记忆库的个人想法测试", tags=["不入记忆"])
    assert explicit_skip.ingest is False and explicit_skip.kind == "blacklisted"

    flomo_card = await gk.evaluate(
        content="**👋，吾友** 今天有什么想法？在 flomo 写下第一条记录吧 https://help.flomoapp.com/",
        tags=["技术/工具"],
    )
    assert flomo_card.ingest is False and flomo_card.kind == "boilerplate"

    short_checkin = await gk.evaluate(content="好 #随想/生活 https://example.com [表情118]", tags=["随想/生活"])
    assert short_checkin.ingest is False and short_checkin.kind == "trivial"

    forced = await gk.evaluate(content="去成都", tags=["入记忆", "言论/段子"])
    assert forced.ingest is True and forced.stage == "force_allow"


async def test_tag_domain_routing_and_policy_clamping() -> None:
    gk = MemosGatekeeper(enabled=True, ai_enabled=False)
    all_domains = ("thought", "work", "health", "finance", "emotion_private")

    d_work = await gk.evaluate(
        content="今天排查了 eBPF 容器网络性能问题并梳理了后续压测方案",
        tags=["技术/安全"],
        allowed_domains=all_domains,
    )
    assert d_work.ingest is True and d_work.domain == "work"

    d_health = await gk.evaluate(
        content="最近体检指标出来了，计划接下来一个月恢复每周三次慢跑",
        tags=["健康/运动"],
        allowed_domains=all_domains,
    )
    assert d_health.domain == "health"

    d_finance = await gk.evaluate(
        content="复盘了上半年家庭现金流与定投配置，决定提高应急金比例",
        tags=["金融/宏观"],
        allowed_domains=all_domains,
    )
    assert d_finance.domain == "finance"

    d_private = await gk.evaluate(
        content="记录一段非常私密的家庭沟通感受，不想混进日常检索",
        tags=["私密/情绪"],
        allowed_domains=all_domains,
    )
    assert d_private.domain == "emotion_private"

    clamped = await gk.evaluate(
        content="今天排查了 eBPF 容器网络性能问题并梳理了后续压测方案",
        tags=["技术/安全"],
        allowed_domains=("thought",),
    )
    assert clamped.ingest is True and clamped.domain == "thought"


async def test_quote_framing_and_ai_gatekeeper_modes() -> None:
    async def _fake_ai(content: str, tags: list[str], attachment_count: int) -> dict[str, Any]:
        if "订单号" in content:
            return {"ingest": False, "kind": "bill_or_receipt", "domain": "finance", "reason": "hotel bill"}
        if "罗曼罗兰" in content and "我今年" not in content:
            return {"ingest": False, "kind": "quote_only", "domain": "thought", "reason": "pure quote"}
        if "罗曼罗兰" in content:
            return {
                "ingest": True,
                "kind": "quote_with_reflection",
                "domain": "thought",
                "needs_quote_framing": True,
                "reason": "quote with personal reflection",
            }
        return {"ingest": True, "kind": "self_thought", "domain": "work", "reason": "untagged work note"}

    gk = MemosGatekeeper(enabled=True, ai_enabled=True, ai_classifier=_fake_ai)

    bill = await gk.evaluate(
        content="今天酒店住宿单间 830 元一晚，订单号 987654321，已付款",
        tags=["随想/生活"],
    )
    assert bill.ingest is False and bill.stage == "ai" and bill.kind == "bill_or_receipt"

    pure_quote = await gk.evaluate(
        content="罗曼罗兰说世界上只有一种英雄主义就是看清生活真相后依然热爱生活",
        tags=["言论/金句"],
    )
    assert pure_quote.ingest is False and pure_quote.kind == "quote_only"

    reflected = await gk.evaluate(
        content="罗曼罗兰说看清生活真相依然热爱生活，我今年经历低谷后才真正理解这句话",
        tags=["言论/金句"],
    )
    assert reflected.ingest is True and reflected.needs_quote_framing is True
    framed = apply_quote_framing("正文内容", reflected)
    assert framed.startswith(QUOTE_FRAMING_PREFIX)
    assert apply_quote_framing(framed, reflected) == framed

    tag_wins = await gk.evaluate(
        content="这是一段没有技术词但明确打了健康标签的个人作息记录",
        tags=["健康/睡眠"],
        allowed_domains=("thought", "work", "health"),
    )
    assert tag_wins.ingest is True and tag_wins.domain == "health"

    ai_routed = await gk.evaluate(
        content="明天要把资产收集模块的接口契约和上游研发同事先固定下来",
        tags=[],
        allowed_domains=("thought", "work"),
    )
    assert ai_routed.ingest is True and ai_routed.domain == "work"


async def test_ai_gatekeeper_fails_open_on_error() -> None:
    async def _broken_ai(content: str, tags: list[str], attachment_count: int) -> dict[str, Any]:
        raise RuntimeError("timeout")

    gk = MemosGatekeeper(enabled=True, ai_enabled=True, ai_classifier=_broken_ai)
    res = await gk.evaluate(
        content="这是一个很好的想法，记录下来避免 AI 超时导致笔记丢失",
        tags=["技术/工具"],
        allowed_domains=("thought", "work"),
    )
    assert res.ingest is True and res.stage == "rule" and res.domain == "work"


async def test_webhook_routing_framing_and_update_cascade_delete(tmp_path: Path) -> None:
    gw = _gateway(tmp_path)
    pol = _policy()
    gk = MemosGatekeeper(enabled=True, ai_enabled=False)

    created = await handle_memos_webhook(
        raw_body={
            "activityType": "memos.memo.created",
            "creator": "users/scarleast",
            "memo": {
                "name": "memos/tech1",
                "creator": "users/scarleast",
                "state": "NORMAL",
                "content": "今天测试了 eBPF 网络抓包方案，准备周末搭一套实验环境 #技术/安全",
            },
        },
        policy=pol,
        gateway=gw,
        gatekeeper=gk,
    )
    assert created.status == "created"
    assert created.domain == "work"
    assert created.memory_ids

    quoted = await handle_memos_webhook(
        raw_body={
            "activityType": "memos.memo.created",
            "creator": "users/scarleast",
            "memo": {
                "name": "memos/quote1",
                "creator": "users/scarleast",
                "state": "NORMAL",
                "content": "保持好奇，但也要允许自己笨拙地开始 #言论/金句",
            },
        },
        policy=pol,
        gateway=gw,
        gatekeeper=gk,
    )
    assert quoted.status == "created" and quoted.domain == "thought"
    recs = [
        r
        for r in gw.store.list_ingestion_records(
            owner="user:scarleast", source_type="memos", status="active"
        )
        if r.source_ref == "memos/quote1"
    ]
    assert len(recs) == 1
    assert recs[0].normalized_text.startswith(QUOTE_FRAMING_PREFIX)
    assert recs[0].metadata["gatekeeper_quoted"] is True

    downgraded = await handle_memos_webhook(
        raw_body={
            "activityType": "memos.memo.updated",
            "creator": "users/scarleast",
            "memo": {
                "name": "memos/tech1",
                "creator": "users/scarleast",
                "state": "NORMAL",
                "content": "今天测试了 eBPF 网络抓包方案，准备周末搭一套实验环境 #技术/安全 #不入记忆",
            },
        },
        policy=pol,
        gateway=gw,
        gatekeeper=gk,
    )
    assert downgraded.status == "skipped"
    assert downgraded.deleted_memory_ids == created.memory_ids
    assert [
        r
        for r in gw.store.list_ingestion_records(
            owner="user:scarleast", source_type="memos", status="active"
        )
        if r.source_ref == "memos/tech1"
    ] == []
