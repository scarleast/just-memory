"""Pluggable domain routing for ingested memory items."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Protocol, runtime_checkable

from pydantic import BaseModel, Field

DEFAULT_SOURCE_DOMAIN_MAP: dict[str, str] = {
    "memos": "thought",
    "anker_voice": "voice",
}


class RoutingContext(BaseModel):
    """Inputs considered by a DomainRouter when selecting a target domain."""

    owner: str
    source_type: str
    source_ref: str
    explicit_domain: str | None = None
    tags: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


class RoutingDecision(BaseModel):
    """Resolved target domain and preserved tags."""

    domain: str
    tags: list[str] = Field(default_factory=list)
    reason: str = "default"


@runtime_checkable
class DomainRouter(Protocol):
    """Protocol for pluggable domain routers (source-based, tag-based, or LLM-assisted)."""

    def resolve(self, ctx: RoutingContext) -> RoutingDecision: ...


class DefaultSourceRouter:
    """Deterministic v1 router: explicit override > source_type default > fallback.

    Preserves original tags unchanged in the returned RoutingDecision.
    Authorization of the resolved domain is enforced separately by TokenPolicy.
    """

    def __init__(
        self,
        source_domain_map: Mapping[str, str] | None = None,
        fallback_domain: str = "thought",
    ) -> None:
        merged = dict(DEFAULT_SOURCE_DOMAIN_MAP)
        if source_domain_map:
            merged.update(source_domain_map)
        self._source_domain_map = merged
        self._fallback_domain = fallback_domain

    def resolve(self, ctx: RoutingContext) -> RoutingDecision:
        preserved_tags = [str(tag) for tag in ctx.tags if str(tag).strip()]
        if ctx.explicit_domain is not None and ctx.explicit_domain.strip():
            return RoutingDecision(
                domain=ctx.explicit_domain.strip(),
                tags=preserved_tags,
                reason="explicit_override",
            )
        mapped = self._source_domain_map.get(ctx.source_type.strip())
        if mapped:
            return RoutingDecision(
                domain=mapped,
                tags=preserved_tags,
                reason=f"source_default:{ctx.source_type.strip()}",
            )
        return RoutingDecision(
            domain=self._fallback_domain,
            tags=preserved_tags,
            reason="fallback",
        )
