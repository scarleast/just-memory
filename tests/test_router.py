"""Unit tests for router.py (DomainRouter protocol and DefaultSourceRouter)."""

from __future__ import annotations

from personal_memory.router import (
    DefaultSourceRouter,
    DomainRouter,
    RoutingContext,
    RoutingDecision,
)


def test_default_source_mapping_and_tag_preservation() -> None:
    router = DefaultSourceRouter()
    assert isinstance(router, DomainRouter)

    memos_decision = router.resolve(
        RoutingContext(
            owner="user:scarleast",
            source_type="memos",
            source_ref="memos/abc",
            tags=["reflection", "career"],
        )
    )
    assert memos_decision.domain == "thought"
    assert memos_decision.tags == ["reflection", "career"]

    voice_decision = router.resolve(
        RoutingContext(
            owner="user:scarleast",
            source_type="anker_voice",
            source_ref="lark:doc1",
            tags=["meeting", "q4"],
        )
    )
    assert voice_decision.domain == "voice"
    assert voice_decision.tags == ["meeting", "q4"]


def test_explicit_domain_override_preserves_tags() -> None:
    router = DefaultSourceRouter()
    decision = router.resolve(
        RoutingContext(
            owner="user:scarleast",
            source_type="memos",
            source_ref="memos/work1",
            explicit_domain="work",
            tags=["architecture"],
        )
    )
    assert decision.domain == "work"
    assert decision.tags == ["architecture"]
    assert decision.reason == "explicit_override"


def test_custom_pluggable_router_implementation() -> None:
    class TagBasedRouter:
        def resolve(self, ctx: RoutingContext) -> RoutingDecision:
            if "finance" in ctx.tags:
                return RoutingDecision(domain="finance", tags=list(ctx.tags), reason="tag_rule")
            return DefaultSourceRouter().resolve(ctx)

    custom = TagBasedRouter()
    assert isinstance(custom, DomainRouter)
    res = custom.resolve(
        RoutingContext(owner="user:a", source_type="memos", source_ref="memos/f1", tags=["finance"])
    )
    assert res.domain == "finance"
    assert res.tags == ["finance"]
