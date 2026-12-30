"""MemoryEngine protocol, HyMemoryAdapter (wrapping HyMemoryClient), and FakeMemoryEngine."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import threading
import uuid
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, Literal, Protocol, runtime_checkable

from pydantic import BaseModel, Field

from personal_memory.config import Settings

logger = logging.getLogger(__name__)

MemoryLayerName = Literal[
    "l0_basic_info",
    "l1_raw",
    "l2_fact",
    "l3_summary",
    "l4_identity",
    "l5_knowledge",
    "l6_schema",
    "l7_intention",
]
VALID_MEMORY_LAYERS: frozenset[str] = frozenset(
    {
        "l0_basic_info",
        "l1_raw",
        "l2_fact",
        "l3_summary",
        "l4_identity",
        "l5_knowledge",
        "l6_schema",
        "l7_intention",
    }
)

MemoryStatusName = Literal[
    "active",
    "superseded",
    "negated",
    "conflicted",
    "shadow",
    "archived",
]
VALID_MEMORY_STATUSES: frozenset[str] = frozenset(
    {
        "active",
        "superseded",
        "negated",
        "conflicted",
        "shadow",
        "archived",
    }
)

SearchModeName = Literal["default", "agentic"]
VALID_SEARCH_MODES: frozenset[str] = frozenset({"default", "agentic"})


class EnginePreconditionError(RuntimeError):
    """Raised when an engine operation requires a disabled runtime mode or feature flag."""


class EngineUpstreamError(RuntimeError):
    """Raised when an upstream LLM/System2 engine call fails (e.g. truncated/invalid JSON)."""


_ULTRA_PRECONDITION_MARKERS: tuple[str, ...] = (
    "requires mode='ultra'",
    'requires mode="ultra"',
    "mode='ultra'",
    'mode="ultra"',
    "ultra mode",
    "hy_memory_mode=ultra",
    "system2 is not enabled",
    "system2writer not available",
    "system2 writer not available",
    "system2 not available",
)


def _is_ultra_mode_precondition_error(err: str) -> bool:
    """Return True only when an error string indicates ultra mode / System2 is disabled."""
    lower = (err or "").strip().lower()
    if not lower:
        return False
    return any(marker in lower for marker in _ULTRA_PRECONDITION_MARKERS)


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _epoch_or_str_to_iso(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        dt = value if value.tzinfo else value.replace(tzinfo=UTC)
        return dt.isoformat()
    if isinstance(value, (int, float)):
        try:
            return datetime.fromtimestamp(float(value), tz=UTC).isoformat()
        except (OSError, OverflowError, ValueError):
            return str(value)
    text = str(value).strip()
    return text or None


def _iso_to_epoch(value: str | None) -> float | None:
    if not value:
        return None
    try:
        iso_candidate = value[:-1] + "+00:00" if value.endswith("Z") else value
        dt = datetime.fromisoformat(iso_candidate)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return dt.timestamp()
    except ValueError:
        return None


def _normalize_meta_field(raw_meta: Any) -> dict[str, Any]:
    """Flatten hy-memory's meta field (which may be a dict or a list of dicts)."""
    if isinstance(raw_meta, dict):
        return dict(raw_meta)
    if isinstance(raw_meta, list):
        merged: dict[str, Any] = {}
        for entry in raw_meta:
            if isinstance(entry, dict):
                merged.update(entry)
        return merged
    return {}


def _extract_memory_ids(
    resp: dict[str, Any],
    *,
    allow_raw_fallback: bool | None = None,
) -> tuple[list[str], dict[str, str]]:
    """Extract created/stored memory IDs (and any inline content previews) from Hy-Memory add().

    In hy-memory pro/ultra mode, `memory_ids` holds the extracted L2+ fact IDs that are
    readable/updatable/deletable, whereas `memory_id` is the internal L1_RAW node ID.
    Prefer extracted `memory_ids` when present and avoid falling back to `memory_id`
    in pro/ultra mode or when an explicit extracted list (e.g. `memory_ids: []`) is returned.
    """
    ids: list[str] = []
    contents: dict[str, str] = {}

    def _add_id(candidate: Any, content: Any = None) -> None:
        if candidate is None:
            return
        mid = str(candidate).strip()
        if not mid:
            return
        if mid not in ids:
            ids.append(mid)
        if isinstance(content, str) and content.strip():
            contents[mid] = content.strip()

    raw_ids = resp.get("memory_ids")
    has_extracted_list = isinstance(raw_ids, list)
    if isinstance(raw_ids, list):
        for item in raw_ids:
            if isinstance(item, dict):
                _add_id(item.get("memory_id") or item.get("id"), item.get("content") or item.get("memory"))
            else:
                _add_id(item)

    for key in ("results", "memories", "facts"):
        seq = resp.get(key)
        if isinstance(seq, list):
            has_extracted_list = True
            for item in seq:
                if isinstance(item, dict):
                    _add_id(item.get("memory_id") or item.get("id"), item.get("content") or item.get("memory"))

    if not ids:
        should_fallback = (
            allow_raw_fallback if allow_raw_fallback is not None else (not has_extracted_list)
        )
        if should_fallback:
            _add_id(resp.get("memory_id"))
    return ids, contents


class EngineAddResult(BaseModel):
    """Normalized result returned by MemoryEngine.add() and add_extracted()."""

    memory_ids: list[str] = Field(default_factory=list)
    contents: dict[str, str] = Field(default_factory=dict)
    raw: dict[str, Any] = Field(default_factory=dict)


class EngineMemoryItem(BaseModel):
    """Normalized memory entry returned by search/get/list."""

    memory_id: str
    content: str
    owner: str
    domain: str
    score: float | None = None
    layer: str | None = None
    status: str | None = None
    evolution: list[dict[str, Any]] | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: str | None = None
    memory_at: str | None = None


@runtime_checkable
class MemoryEngine(Protocol):
    """Abstract async interface over the underlying cognitive memory engine."""

    async def add(
        self,
        *,
        owner: str,
        domain: str,
        text: str,
        source: str = "default",
        meta: dict[str, Any] | None = None,
        memory_at: datetime | None = None,
        language: str | None = None,
    ) -> EngineAddResult: ...

    async def add_extracted(
        self,
        *,
        owner: str,
        domain: str,
        contents: Sequence[str],
        source: str = "default",
        metadata: dict[str, Any] | None = None,
        memory_at: datetime | None = None,
        language: str | None = None,
    ) -> EngineAddResult: ...

    async def search(
        self,
        *,
        owner: str,
        domains: Sequence[str],
        query: str,
        limit: int = 10,
        min_score: float = 0.0,
        search_mode: SearchModeName = "default",
        intention_limit: int = 0,
        created_after: float | None = None,
        layers: Sequence[str] | None = None,
        queries: Sequence[str] | None = None,
        rerank: bool = True,
    ) -> list[EngineMemoryItem]: ...

    async def get(self, *, memory_id: str) -> EngineMemoryItem | None: ...

    async def list_memories(
        self,
        *,
        owner: str,
        domains: Sequence[str] | None = None,
        include_sources: Sequence[str] | None = None,
        layers: Sequence[str] | None = None,
        statuses: Sequence[str] | None = None,
        with_evolution: bool = False,
        limit: int = 100,
        offset: int = 0,
    ) -> list[EngineMemoryItem]: ...

    async def update(self, *, memory_id: str, content: str) -> bool: ...

    async def delete(self, *, memory_id: str) -> bool: ...

    async def delete_all(
        self,
        *,
        owner: str,
        domains: Sequence[str] | None = None,
    ) -> int: ...

    async def get_user_profile(self, *, owner: str) -> dict[str, Any] | None: ...

    async def get_user_basic_info(self, *, owner: str) -> list[dict[str, Any]]: ...

    async def evolve(
        self,
        *,
        owner: str,
        domain: str,
        max_batches: int | None = None,
        language: str | None = None,
    ) -> dict[str, Any]: ...

    async def sweep(
        self,
        *,
        owner: str,
        domains: Sequence[str],
        language: str | None = None,
    ) -> dict[str, Any]: ...

    async def memory_stats(
        self,
        *,
        owner: str,
        statuses: Sequence[str] | None = None,
    ) -> dict[str, Any]: ...

    async def history(self, *, memory_id: str) -> list[dict[str, Any]]: ...

    async def get_recent_history(
        self,
        *,
        owner: str,
        domains: Sequence[str],
        limit: int = 50,
    ) -> list[dict[str, Any]]: ...

    async def build_memory_graph(
        self,
        *,
        owner: str,
        domain: str | None = None,
        limit: int = 10000,
        clear_first: bool = False,
    ) -> dict[str, Any]: ...

    async def build_entity_store(
        self,
        *,
        owner: str,
        domain: str,
        rebuild: bool = False,
    ) -> dict[str, Any]: ...

    async def export_user_memories(
        self,
        *,
        owner: str,
        layers: Sequence[str] | None = None,
        include_embeddings: bool = True,
        limit: int = 1000000,
    ) -> dict[str, Any]: ...

    async def import_user_memories(
        self,
        *,
        owner: str,
        nodes: Sequence[dict[str, Any]],
        require_empty: bool = True,
    ) -> dict[str, Any]: ...

    async def close(self) -> None: ...



def _node_has_raw_sources(node: Any) -> bool:
    """Return True when an L2 node carries explicit L1 raw source IDs."""
    custom = getattr(node, "custom", None) or {}
    if any(str(value) for value in (custom.get("source_raw_memory_ids") or [])):
        return True
    return bool(str(getattr(node, "source_raw_memory_id", "") or ""))


def _install_hy_memory_s2_review_guard() -> bool:
    """Align Hy-Memory System2Writer._mark_batch_reviewed with fact_source_keys.

    Upstream hy-memory counts session_id as a fallback source inside
    fact_source_keys(), while _mark_batch_reviewed() only counts raw L1 source
    IDs. Pre-extracted facts (e.g. extracted_facts imports) have no L1 raw ID,
    so s2_reviewed_source_count stays 0 and evolve() loops forever on the same
    cluster. This wrapper runs the original method first and only bumps
    s2_reviewed_source_count when it is strictly below len(fact_source_keys),
    so it becomes a zero-write no-op once upstream fixes the bug.
    """
    try:
        from hy_memory.pipelines.system2_agent import fact_source_keys
        from hy_memory.pipelines.system2_writer import System2Writer
    except Exception as exc:  # pragma: no cover - defensive against upstream refactors
        logger.debug("Skipping hy-memory S2 review guard installation: %s", exc)
        return False

    orig = getattr(System2Writer, "_mark_batch_reviewed", None)
    if orig is None:
        logger.debug("Skipping hy-memory S2 review guard: _mark_batch_reviewed missing")
        return False
    if getattr(orig, "_pm_s2_source_count_guard", False):
        return True

    async def _guarded_mark_batch_reviewed(
        self: Any,
        batch: dict[str, Any],
        vector_store: Any,
        handled_node_ids: set[str] | None = None,
    ) -> int:
        updated = await orig(self, batch, vector_store, handled_node_ids=handled_node_ids)
        for cluster in batch.get("clusters") or []:
            for fact in cluster.get("facts") or []:
                node_id = fact.get("node_id")
                if not node_id:
                    continue
                if handled_node_ids is not None and node_id not in handled_node_ids:
                    continue
                try:
                    node = await vector_store.get_by_id(node_id)
                    if node is None:
                        continue
                    custom = dict(getattr(node, "custom", None) or {})
                    if int(custom.get("s2_reviewed_count") or 0) <= 0:
                        continue
                    expected = len(fact_source_keys(node))
                    current = int(custom.get("s2_reviewed_source_count") or 0)
                    if current < expected:
                        custom["s2_reviewed_source_count"] = expected
                        await vector_store.update_payload(node_id, {"custom": custom})
                except Exception as exc:
                    logger.warning(
                        "[S2] source count guard failed node_id=%s: %s",
                        node_id,
                        exc,
                    )
        return updated

    _guarded_mark_batch_reviewed._pm_s2_source_count_guard = True  # type: ignore[attr-defined]
    System2Writer._mark_batch_reviewed = _guarded_mark_batch_reviewed
    return True


def _reconcile_s2_reviewed_source_counts(
    client: Any,
    *,
    owner: str,
    domain: str,
) -> int:
    """Repair legacy raw-less L2 nodes stuck with s2_reviewed_source_count=0."""
    loop_thread = getattr(client, "_loop_thread", None)
    vector_store = getattr(client, "_vector_store", None)
    if loop_thread is None or vector_store is None:
        return 0
    try:
        from hy_memory.models.memory import MemoryLayer, MemoryStatus
        from hy_memory.pipelines.system2_agent import fact_source_keys
    except Exception as exc:  # pragma: no cover - defensive against upstream refactors
        logger.debug("Skipping hy-memory S2 review reconciliation: %s", exc)
        return 0

    async def _reconcile() -> int:
        l2_nodes = await vector_store.list_by_user(
            user_id=owner,
            agent_id=domain,
            layers=[MemoryLayer.L2_FACT],
            status_filter=[MemoryStatus.ACTIVE],
            limit=10000,
            with_vectors=False,
        )
        repaired = 0
        for node in l2_nodes:
            custom = dict(getattr(node, "custom", None) or {})
            reviewed = int(custom.get("s2_reviewed_count") or 0)
            evidenced = int(custom.get("s2_evidence_count") or 0)
            if (reviewed > 0 or evidenced > 0) and custom.get("s2_reviewed_source_count") == 0:
                if _node_has_raw_sources(node):
                    continue
                expected = len(fact_source_keys(node))
                if expected > 0:
                    custom["s2_reviewed_source_count"] = expected
                    await vector_store.update_payload(node.node_id, {"custom": custom})
                    repaired += 1
        return repaired

    repaired = int(loop_thread.run(_reconcile()))
    if repaired > 0:
        logger.info(
            "Reconciled s2_reviewed_source_count for %d raw-less reviewed L2 node(s) (owner=%s, domain=%s)",
            repaired,
            owner,
            domain,
        )
    return repaired



_KUZU_MEMORY_FALLBACK_COLUMNS: frozenset[str] = frozenset(
    {
        "node_id",
        "isolation_key",
        "user_id",
        "agent_id",
        "source",
        "layer",
        "content",
        "content_type",
        "status",
        "version",
        "confidence",
        "source_type",
        "emotional_valence",
        "emotional_arousal",
        "specificity_score",
        "rarity_score",
        "longtail_flag",
        "meta_tags",
        "source_session_id",
        "source_turn_index",
        "temporal_anchor",
        "access_count",
        "created_at",
        "valid_from",
        "valid_until",
        "last_accessed_at",
        "previous_version_id",
        "superseded_by_id",
        "change_reason",
        "evidence_chain",
        "custom_json",
        "tags",
        "extra_json",
        "embedding",
        "beh_embedding",
    }
)


def _install_hy_memory_kuzu_update_node_guard() -> bool:
    """Filter unsupported columns (e.g. is_latest) in KuzuGraphStore.update_node.

    Upstream hy-memory's Kuzu Memory DDL omits is_latest, yet callers such as
    balanced_catalog pass is_latest=False when retiring superseded catalog
    nodes. Kuzu rejects the whole UPDATE with a binder exception, causing catalog
    refresh and evolve() to roll back. This wrapper inspects table_info('Memory')
    once per store instance (falling back to the known DDL column set) and drops
    only columns absent from the table, so it automatically becomes a no-op once
    upstream adds is_latest to the Kuzu schema.
    """
    try:
        from hy_memory.data.graph_store_kuzu import KuzuGraphStore
    except Exception as exc:  # pragma: no cover - defensive against upstream refactors
        logger.debug("Skipping hy-memory Kuzu update_node guard installation: %s", exc)
        return False

    orig = getattr(KuzuGraphStore, "update_node", None)
    if orig is None:
        logger.debug("Skipping hy-memory Kuzu update_node guard: update_node missing")
        return False
    if getattr(orig, "_pm_kuzu_update_node_guard", False):
        return True

    async def _guarded_update_node(
        self: Any,
        node_id: str,
        updates: dict[str, Any],
    ) -> bool:
        if not updates:
            return await orig(self, node_id, updates)
        cols: frozenset[str] | None = getattr(self, "_pm_memory_columns", None)
        if cols is None:
            resolved: frozenset[str] = _KUZU_MEMORY_FALLBACK_COLUMNS
            if getattr(self, "_available", False) and hasattr(self, "_run"):
                try:
                    rows = await self._run("CALL table_info('Memory') RETURN *;")
                    if rows:
                        extracted = {
                            str(row[1])
                            for row in rows
                            if isinstance(row, (list, tuple)) and len(row) >= 2 and row[1]
                        }
                        if extracted:
                            resolved = frozenset(extracted)
                except Exception as exc:
                    logger.debug(
                        "Falling back to known Kuzu Memory columns for update_node guard: %s",
                        exc,
                    )
            self._pm_memory_columns = resolved
            cols = resolved

        filtered = {k: v for k, v in updates.items() if k.replace("-", "_") in cols}
        dropped = [k for k in updates if k.replace("-", "_") not in cols]
        if dropped:
            logger.debug(
                "Filtered unsupported Kuzu Memory columns for %s: %s",
                node_id,
                dropped,
            )
        if not filtered:
            return True
        return await orig(self, node_id, filtered)

    _guarded_update_node._pm_kuzu_update_node_guard = True  # type: ignore[attr-defined]
    KuzuGraphStore.update_node = _guarded_update_node
    return True

_LLM_TIER_LOCK = threading.Lock()
_LLM_STREAM_GUARD_STATE: dict[str, Any] = {
    "stream_enabled": True,
    "min_max_tokens": None,
    "s2_min_max_tokens": None,
    "s1_reasoning_effort": None,
    "s2_model": None,
    "s2_reasoning_effort": None,
    "s2_depth": 0,
}


@contextmanager
def _llm_tier_scope(tier: Literal["s1", "s2"]) -> Iterator[None]:
    """Mark active Hy-Memory execution tier (S2 for evolve/sweep, S1 otherwise)."""
    if tier != "s2":
        yield
        return
    with _LLM_TIER_LOCK:
        _LLM_STREAM_GUARD_STATE["s2_depth"] = int(_LLM_STREAM_GUARD_STATE.get("s2_depth", 0)) + 1
    try:
        yield
    finally:
        with _LLM_TIER_LOCK:
            _LLM_STREAM_GUARD_STATE["s2_depth"] = max(
                0, int(_LLM_STREAM_GUARD_STATE.get("s2_depth", 1)) - 1
            )


def _extract_delta_reasoning(delta: Any) -> str:
    """Extract reasoning text fragment from an OpenAI-compatible stream delta."""
    rc = getattr(delta, "reasoning_content", None)
    if isinstance(rc, str) and rc:
        return rc
    psf = getattr(delta, "provider_specific_fields", None)
    if isinstance(psf, dict):
        prc = psf.get("reasoning_content")
        if isinstance(prc, str) and prc:
            return prc
    alt = getattr(delta, "reasoning", None)
    if isinstance(alt, str) and alt:
        return alt
    return ""


def _merge_stream_tool_calls(
    acc: dict[int, dict[str, Any]],
    raw_tool_calls: Any,
) -> None:
    """Merge incremental OpenAI stream tool_call deltas into an index-keyed map."""
    if not raw_tool_calls:
        return
    for pos, tc in enumerate(raw_tool_calls):
        raw_index = getattr(tc, "index", None)
        idx = int(raw_index) if isinstance(raw_index, int) else pos
        entry = acc.setdefault(
            idx,
            {
                "id": "",
                "type": "function",
                "function": {"name": "", "arguments": ""},
            },
        )
        tc_id = getattr(tc, "id", None)
        if tc_id:
            entry["id"] = str(tc_id)
        tc_type = getattr(tc, "type", None)
        if tc_type:
            entry["type"] = str(tc_type)
        fn = getattr(tc, "function", None)
        if fn is not None:
            fn_name = getattr(fn, "name", None)
            if fn_name:
                entry["function"]["name"] += str(fn_name)
            fn_args = getattr(fn, "arguments", None)
            if fn_args:
                entry["function"]["arguments"] += str(fn_args)



def _strip_empty_system_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Drop empty/whitespace-only system messages rejected by strict gateways (e.g. WorkBuddy)."""
    cleaned: list[dict[str, Any]] = []
    for msg in messages:
        if msg.get("role") == "system":
            content = msg.get("content")
            if content is None or (isinstance(content, str) and not content.strip()):
                continue
        cleaned.append(msg)
    return cleaned or list(messages)

def _install_hy_memory_llm_stream_guard(
    *,
    stream_enabled: bool = True,
    min_max_tokens: int | None = None,
    s2_min_max_tokens: int | None = None,
    s1_reasoning_effort: str | None = None,
    s2_model: str | None = None,
    s2_reasoning_effort: str | None = None,
) -> bool:
    """Patch hy-memory LLMProvider._chat_completions to stream, enforce max_tokens floor,
    and apply tier-specific model / reasoning_effort (S1 ingest vs S2 evolve/sweep).

    Re-calling updates the active settings while keeping the wrapper idempotent.
    """
    _LLM_STREAM_GUARD_STATE["stream_enabled"] = bool(stream_enabled)
    _LLM_STREAM_GUARD_STATE["min_max_tokens"] = (
        int(min_max_tokens) if min_max_tokens is not None else None
    )
    _LLM_STREAM_GUARD_STATE["s2_min_max_tokens"] = (
        int(s2_min_max_tokens) if s2_min_max_tokens is not None else None
    )
    _LLM_STREAM_GUARD_STATE["s1_reasoning_effort"] = s1_reasoning_effort
    _LLM_STREAM_GUARD_STATE["s2_model"] = s2_model
    _LLM_STREAM_GUARD_STATE["s2_reasoning_effort"] = s2_reasoning_effort

    try:
        from hy_memory.agent import llm_provider as llm_mod
    except Exception as exc:  # pragma: no cover - defensive against upstream refactors
        logger.debug("Skipping hy-memory LLM stream guard installation: %s", exc)
        return False

    llm_cls = getattr(llm_mod, "LLMProvider", None)
    orig = getattr(llm_cls, "_chat_completions", None) if llm_cls is not None else None
    if llm_cls is None or orig is None:
        logger.debug("Skipping hy-memory LLM stream guard: LLMProvider._chat_completions missing")
        return False
    if getattr(orig, "_pm_llm_stream_guard", False):
        return True

    async def _guarded_chat_completions(
        self: Any,
        messages: list[dict[str, Any]],
        *,
        max_tokens: int,
        temperature: float | None = None,
        stop: list[str] | None = None,
        tools: list[dict[str, Any]] | None = None,
        tool_choice: Any | None = None,
    ) -> Any:
        with _LLM_TIER_LOCK:
            is_s2 = int(_LLM_STREAM_GUARD_STATE.get("s2_depth", 0)) > 0
            s2_model = _LLM_STREAM_GUARD_STATE.get("s2_model")
            effective_effort = (
                _LLM_STREAM_GUARD_STATE.get("s2_reasoning_effort")
                if is_s2
                else _LLM_STREAM_GUARD_STATE.get("s1_reasoning_effort")
            )
            s2_floor = _LLM_STREAM_GUARD_STATE.get("s2_min_max_tokens") if is_s2 else None

        configured_floor = _LLM_STREAM_GUARD_STATE.get("min_max_tokens")
        if configured_floor is None:
            configured_floor = getattr(getattr(self, "config", None), "llm", None)
            configured_floor = getattr(configured_floor, "max_tokens", 0) or 0
        effective_max_tokens = max(
            int(max_tokens or 0),
            int(configured_floor or 0),
            int(s2_floor or 0),
        )

        messages = _strip_empty_system_messages(list(messages))

        if not _LLM_STREAM_GUARD_STATE.get("stream_enabled", True):
            return await orig(
                self,
                messages,
                max_tokens=effective_max_tokens,
                temperature=temperature,
                stop=stop,
                tools=tools,
                tool_choice=tool_choice,
            )

        from openai import AsyncOpenAI

        api_key, base_url = self._resolve_endpoint()
        loop = asyncio.get_running_loop()
        base_api_key = (api_key or "").split("?", 1)[0]
        client_key = (base_url or "", base_api_key, self._llm_config.timeout)
        clients = self._clients.setdefault(loop, {})
        client = clients.get(client_key)
        if client is None:
            client_options: dict[str, Any] = {
                "api_key": base_api_key,
                "base_url": base_url,
                "timeout": self._llm_config.timeout,
                "max_retries": 0,
            }
            transport_factory = getattr(self.config, "http_transport_factory", None)
            if callable(transport_factory):
                import httpx

                client_options["http_client"] = httpx.AsyncClient(
                    transport=transport_factory()
                )
            client = AsyncOpenAI(**client_options)
            clients[client_key] = client

        effective_model = (s2_model or self._llm_config.model) if is_s2 else self._llm_config.model

        kwargs: dict[str, Any] = {
            "model": effective_model,
            "messages": messages,
            self._llm_config.output_token_parameter: effective_max_tokens,
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        existing_extra_body = self._llm_config.extra_body or {}
        if effective_effort is not None and "reasoning_effort" not in existing_extra_body:
            kwargs["reasoning_effort"] = effective_effort
        _temp = self._resolve_temperature(temperature)
        if _temp is not None:
            kwargs["temperature"] = _temp
        if stop:
            kwargs["stop"] = stop
        if tools:
            kwargs["tools"] = tools
            if tool_choice is not None:
                kwargs["tool_choice"] = tool_choice
        request_headers = dict(self._llm_config.extra_headers or {})
        if api_key:
            request_headers["Authorization"] = f"Bearer {api_key}"
        if request_headers:
            kwargs["extra_headers"] = request_headers
        if self._llm_config.extra_body:
            kwargs["extra_body"] = self._llm_config.extra_body

        users = self._client_users.setdefault(loop, {})
        retired = self._retired_clients.setdefault(loop, set())
        users[client] = users.get(client, 0) + 1

        content_parts: list[str] = []
        reasoning_parts: list[str] = []
        tool_call_acc: dict[int, dict[str, Any]] = {}
        usage: Any = None
        response_id = ""
        model_name = ""
        finish_reason = ""
        choices_count = 0

        try:
            async with llm_mod.llm_slot():
                create_kwargs = dict(kwargs)
                for _retry_idx in range(4):
                    try:
                        stream = await client.chat.completions.create(**create_kwargs)
                        break
                    except Exception as exc:
                        status = getattr(exc, "status_code", None)
                        err_lower = str(exc).lower()
                        if status == 400 and _retry_idx < 3:
                            if "stream_options" in err_lower and "stream_options" in create_kwargs:
                                create_kwargs.pop("stream_options", None)
                                continue
                            if "reasoning_effort" in err_lower and "reasoning_effort" in create_kwargs:
                                if create_kwargs.get("reasoning_effort") == "none":
                                    create_kwargs["reasoning_effort"] = "low"
                                else:
                                    create_kwargs.pop("reasoning_effort", None)
                                continue
                        raise

                async for chunk in stream:
                    chunk_id = getattr(chunk, "id", None)
                    if chunk_id and not response_id:
                        response_id = str(chunk_id)
                    chunk_model = getattr(chunk, "model", None)
                    if chunk_model:
                        model_name = str(chunk_model)
                    chunk_usage = getattr(chunk, "usage", None)
                    if chunk_usage is not None:
                        usage = chunk_usage
                    choices = getattr(chunk, "choices", None) or []
                    if not choices:
                        continue
                    choices_count = max(choices_count, len(choices))
                    choice0 = choices[0]
                    ch_finish = getattr(choice0, "finish_reason", None)
                    if ch_finish:
                        finish_reason = str(ch_finish)
                    delta = getattr(choice0, "delta", None)
                    if delta is None:
                        continue
                    delta_content = getattr(delta, "content", None)
                    if isinstance(delta_content, str) and delta_content:
                        content_parts.append(delta_content)
                    delta_reasoning = _extract_delta_reasoning(delta)
                    if delta_reasoning:
                        reasoning_parts.append(delta_reasoning)
                    _merge_stream_tool_calls(tool_call_acc, getattr(delta, "tool_calls", None))
        except Exception:
            if clients.get(client_key) is client:
                clients.pop(client_key)
            retired.add(client)
            raise
        finally:
            users[client] -= 1
            if users[client] == 0:
                users.pop(client)
                if client in retired:
                    try:
                        closed = client.close()
                        if asyncio.iscoroutine(closed):
                            await closed
                    except Exception:
                        pass
                    else:
                        retired.discard(client)

        if choices_count == 0 and not content_parts and not reasoning_parts and not tool_call_acc:
            raise ValueError("LLM stream returned empty choices (no completion).")

        reasoning_text = "".join(reasoning_parts)
        reasoning_content, reasoning_tokens = self._extract_reasoning(
            SimpleNamespace(reasoning_content=reasoning_text),
            usage,
        )
        tool_calls = (
            [tool_call_acc[k] for k in sorted(tool_call_acc)]
            if tool_call_acc
            else None
        )
        return llm_mod.LLMResponse(
            content="".join(content_parts),
            tokens_used=getattr(usage, "total_tokens", 0) or 0 if usage else 0,
            prompt_tokens=getattr(usage, "prompt_tokens", 0) or 0 if usage else 0,
            completion_tokens=getattr(usage, "completion_tokens", 0) or 0 if usage else 0,
            model=model_name or self._llm_config.model,
            finish_reason=finish_reason,
            response_id=response_id,
            choices_count=choices_count,
            reasoning_content=reasoning_content,
            reasoning_tokens=reasoning_tokens,
            tool_calls=tool_calls,
        )

    _guarded_chat_completions._pm_llm_stream_guard = True  # type: ignore[attr-defined]
    llm_cls._chat_completions = _guarded_chat_completions
    return True


_EMBED_TRUNCATE_GUARD_STATE: dict[str, int | None] = {
    "max_tokens": None,
}


def _install_hy_memory_embed_truncate_guard(*, max_tokens: int) -> bool:
    """Cap hy-memory embedding truncation below provider hard limits (e.g. Zhipu embedding-3).

    hy_memory.core.embed_service binds _EMBED_MAX_TOKENS=8128 as the default argument
    of _truncate_for_embedding at import time, which exceeds Zhipu embedding-3's
    3072-token limit and causes deterministic HTTP 400 errors on long documents.
    Re-calling updates the active cap while keeping the wrapper idempotent.
    """
    configured_limit = max(256, int(max_tokens))
    _EMBED_TRUNCATE_GUARD_STATE["max_tokens"] = configured_limit

    try:
        from hy_memory.core import embed_service as embed_mod
    except Exception as exc:  # pragma: no cover - defensive against upstream refactors
        logger.debug("Skipping hy-memory embed truncate guard installation: %s", exc)
        return False

    embed_mod._EMBED_MAX_TOKENS = configured_limit
    orig = getattr(embed_mod, "_truncate_for_embedding", None)
    if orig is None:
        logger.debug("Skipping hy-memory embed truncate guard: _truncate_for_embedding missing")
        return False
    if getattr(orig, "_pm_embed_truncate_guard", False):
        return True

    def _guarded_truncate(text: str, limit: int | None = None) -> str:
        cap = _EMBED_TRUNCATE_GUARD_STATE.get("max_tokens") or configured_limit
        effective_limit = cap if limit is None else min(int(limit), cap)
        return orig(text, limit=effective_limit)

    _guarded_truncate._pm_embed_truncate_guard = True  # type: ignore[attr-defined]
    embed_mod._truncate_for_embedding = _guarded_truncate
    return True


def _recover_partial_operations_json(text: str) -> list[dict[str, Any]] | None:
    """Recover complete top-level operation dicts from a truncated JSON array response."""
    if not isinstance(text, str) or not text.strip():
        return None

    search_regions: list[str] = []
    fence_match = re.search(r"```(?:json)?\s*([\s\S]*)$", text, flags=re.IGNORECASE)
    if fence_match:
        search_regions.append(fence_match.group(1))
    search_regions.append(text)

    decoder = json.JSONDecoder()
    for region in search_regions:
        search_pos = 0
        while True:
            array_start = region.find("[", search_pos)
            if array_start < 0:
                break
            pos = array_start + 1
            length = len(region)
            recovered: list[dict[str, Any]] = []
            while pos < length:
                while pos < length and region[pos] in " \t\r\n,":
                    pos += 1
                if pos >= length or region[pos] == "]":
                    break
                try:
                    obj, end_pos = decoder.raw_decode(region, pos)
                except json.JSONDecodeError:
                    # Truncated trailing object or non-JSON text: stop scanning this array.
                    break
                if (
                    isinstance(obj, dict)
                    and isinstance(obj.get("op"), str)
                    and bool(obj["op"].strip())
                ):
                    recovered.append(obj)
                if end_pos <= pos:
                    break
                pos = end_pos
            if recovered:
                return recovered
            search_pos = array_start + 1
    return None


def _is_s2_truncation_or_json_failure(result: Any) -> bool:
    """Return True when a run_system2_agent() result failed due to truncation or invalid JSON."""
    if not isinstance(result, dict) or result.get("success") is True:
        return False
    failure_kind = str(result.get("failure_kind") or "").strip().lower()
    error_text = str(result.get("error") or result.get("error_message") or "").strip().lower()
    finish_reason = str(result.get("finish_reason") or "").strip().lower()
    truncated = bool(result.get("truncated"))
    return (
        failure_kind == "invalid_operations_json"
        or error_text == "invalid_operations_json"
        or "not a complete json operation array" in error_text
        or truncated
        or finish_reason == "length"
    )


def _current_s2_max_tokens(config: Any) -> int:
    raw_env = os.environ.get("MEMORY_EVOLING_MAX_TOKENS")
    if raw_env and raw_env.strip().isdigit():
        return int(raw_env.strip())
    llm_cfg = getattr(config, "llm", None)
    agent_mt = getattr(llm_cfg, "agent_max_tokens", None)
    if isinstance(agent_mt, int) and agent_mt > 0:
        return agent_mt
    return 8192


def _make_sub_materials(materials: dict[str, Any], facts_slice: list[dict[str, Any]]) -> dict[str, Any]:
    clusters = list(materials.get("clusters") or [])
    sub_cluster = dict(clusters[0])
    sub_cluster["facts"] = list(facts_slice)
    sub_materials = dict(materials)
    sub_materials["clusters"] = [sub_cluster]
    if isinstance(materials.get("stats"), dict):
        sub_stats = dict(materials["stats"])
        sub_stats["clustered_facts_count"] = len(facts_slice)
        sub_materials["stats"] = sub_stats
    return sub_materials


def _collect_handled_ids_for_half(
    half_result: dict[str, Any],
    half_facts: list[dict[str, Any]],
) -> list[str]:
    explicit = half_result.get("handled_candidate_ids")
    if isinstance(explicit, list):
        return [str(nid) for nid in explicit if str(nid)]
    return [str(fact.get("node_id") or "") for fact in half_facts if fact.get("node_id")]


def _install_hy_memory_s2_resilience_guard() -> bool:
    """Add partial JSON recovery, single retry, and batch bisection to hy-memory System 2."""
    try:
        from hy_memory.pipelines import system2_agent as s2_mod
    except Exception as exc:  # pragma: no cover - defensive against upstream refactors
        logger.debug("Skipping hy-memory S2 resilience guard installation: %s", exc)
        return False

    orig_parse = getattr(s2_mod, "_parse_operations_json", None)
    orig_run = getattr(s2_mod, "run_system2_agent", None)
    if orig_parse is None or orig_run is None:
        logger.debug("Skipping hy-memory S2 resilience guard: target functions missing")
        return False

    if not getattr(orig_parse, "_pm_s2_resilience_guard", False):
        def _guarded_parse_operations_json(text: str) -> list[dict[str, Any]] | None:
            parsed = orig_parse(text)
            if parsed is not None:
                return parsed
            recovered = _recover_partial_operations_json(text)
            if recovered:
                logger.warning(
                    "[S2-resilience] recovered %d complete ops from truncated JSON",
                    len(recovered),
                )
                return recovered
            return None

        _guarded_parse_operations_json._pm_s2_resilience_guard = True  # type: ignore[attr-defined]
        s2_mod._parse_operations_json = _guarded_parse_operations_json

    if getattr(orig_run, "_pm_s2_resilience_guard", False):
        return True

    async def _run_with_resilience(
        materials: dict[str, Any],
        tool_executor: Any,
        config: Any,
        max_iterations: int = 10,
        language: str | None = None,
        *,
        _depth: int = 0,
    ) -> dict[str, Any]:
        clusters = list(materials.get("clusters") or [])
        cluster_count = len(clusters)
        fact_count = sum(len(c.get("facts") or []) for c in clusters)

        result = await orig_run(
            materials=materials,
            tool_executor=tool_executor,
            config=config,
            max_iterations=max_iterations,
            language=language,
        )
        if not isinstance(result, dict) or result.get("success") is True:
            return result

        logger.warning(
            "[S2-resilience] S2 call failed (depth=%d, clusters=%d, facts=%d, "
            "finish_reason=%r, truncated=%s, completion_tokens=%s, failure_kind=%r, error=%r)",
            _depth,
            cluster_count,
            fact_count,
            result.get("finish_reason", ""),
            bool(result.get("truncated", False)),
            result.get("total_completion_tokens", 0),
            result.get("failure_kind", ""),
            result.get("error") or result.get("error_message") or "",
        )

        if not _is_s2_truncation_or_json_failure(result):
            return result

        # Step 1: Retry once with downgraded reasoning effort and bumped max_tokens
        current_tokens = _current_s2_max_tokens(config)
        bumped_tokens = min(32768, max(current_tokens * 2, 24576))
        logger.warning(
            "[S2-resilience] Retrying S2 call (depth=%d, facts=%d) with reasoning_effort='none', max_tokens=%d",
            _depth,
            fact_count,
            bumped_tokens,
        )
        prev_env = os.environ.get("MEMORY_EVOLING_MAX_TOKENS")
        with _LLM_TIER_LOCK:
            prev_effort = _LLM_STREAM_GUARD_STATE.get("s2_reasoning_effort")
            prev_s2_floor = _LLM_STREAM_GUARD_STATE.get("s2_min_max_tokens")
            _LLM_STREAM_GUARD_STATE["s2_reasoning_effort"] = "none"
            _LLM_STREAM_GUARD_STATE["s2_min_max_tokens"] = bumped_tokens
        os.environ["MEMORY_EVOLING_MAX_TOKENS"] = str(bumped_tokens)
        try:
            retry_result = await orig_run(
                materials=materials,
                tool_executor=tool_executor,
                config=config,
                max_iterations=max_iterations,
                language=language,
            )
        finally:
            if prev_env is None:
                os.environ.pop("MEMORY_EVOLING_MAX_TOKENS", None)
            else:
                os.environ["MEMORY_EVOLING_MAX_TOKENS"] = prev_env
            with _LLM_TIER_LOCK:
                _LLM_STREAM_GUARD_STATE["s2_reasoning_effort"] = prev_effort
                _LLM_STREAM_GUARD_STATE["s2_min_max_tokens"] = prev_s2_floor

        first_prompt = int(result.get("total_prompt_tokens") or 0)
        first_comp = int(result.get("total_completion_tokens") or 0)
        first_elapsed = float(result.get("elapsed_ms") or 0.0)

        if isinstance(retry_result, dict) and retry_result.get("success") is True:
            merged_retry = dict(retry_result)
            merged_retry["total_prompt_tokens"] = first_prompt + int(retry_result.get("total_prompt_tokens") or 0)
            merged_retry["total_completion_tokens"] = first_comp + int(retry_result.get("total_completion_tokens") or 0)
            merged_retry["total_tokens"] = (
                merged_retry["total_prompt_tokens"] + merged_retry["total_completion_tokens"]
            )
            merged_retry["elapsed_ms"] = first_elapsed + float(retry_result.get("elapsed_ms") or 0.0)
            return merged_retry

        if isinstance(retry_result, dict):
            logger.warning(
                "[S2-resilience] S2 retry failed (depth=%d, facts=%d, finish_reason=%r, "
                "truncated=%s, completion_tokens=%s, failure_kind=%r, error=%r)",
                _depth,
                fact_count,
                retry_result.get("finish_reason", ""),
                bool(retry_result.get("truncated", False)),
                retry_result.get("total_completion_tokens", 0),
                retry_result.get("failure_kind", ""),
                retry_result.get("error") or retry_result.get("error_message") or "",
            )

        retry_prompt = int((retry_result or {}).get("total_prompt_tokens") or 0)
        retry_comp = int((retry_result or {}).get("total_completion_tokens") or 0)
        retry_elapsed = float((retry_result or {}).get("elapsed_ms") or 0.0)

        # Step 2: Automatic batch bisection for single cluster with > 4 facts
        facts = list(clusters[0].get("facts") or []) if cluster_count == 1 else []
        if (
            _depth < 3
            and cluster_count == 1
            and len(facts) > 4
            and _is_s2_truncation_or_json_failure(retry_result)
        ):
            mid = len(facts) // 2
            left_facts = facts[:mid]
            right_facts = facts[mid:]
            logger.warning(
                "[S2-resilience] Bisecting S2 batch (depth=%d): %d facts -> %d + %d",
                _depth,
                len(facts),
                len(left_facts),
                len(right_facts),
            )
            left_res = await _run_with_resilience(
                _make_sub_materials(materials, left_facts),
                tool_executor,
                config,
                max_iterations=max_iterations,
                language=language,
                _depth=_depth + 1,
            )
            right_res = await _run_with_resilience(
                _make_sub_materials(materials, right_facts),
                tool_executor,
                config,
                max_iterations=max_iterations,
                language=language,
                _depth=_depth + 1,
            )

            left_ok = isinstance(left_res, dict) and left_res.get("success") is True
            right_ok = isinstance(right_res, dict) and right_res.get("success") is True

            left_log = list((left_res or {}).get("tool_call_log") or [])
            right_log = list((right_res or {}).get("tool_call_log") or [])
            if (
                isinstance(left_res, dict)
                and isinstance(right_res, dict)
                and left_res.get("tool_call_log") is right_res.get("tool_call_log")
            ):
                merged_tool_call_log = right_log
            else:
                merged_tool_call_log = [*left_log, *right_log]

            merged_tool_calls = [
                *((left_res or {}).get("tool_calls") or []),
                *((right_res or {}).get("tool_calls") or []),
            ]
            merged_prompt = (
                first_prompt
                + retry_prompt
                + int((left_res or {}).get("total_prompt_tokens") or 0)
                + int((right_res or {}).get("total_prompt_tokens") or 0)
            )
            merged_comp = (
                first_comp
                + retry_comp
                + int((left_res or {}).get("total_completion_tokens") or 0)
                + int((right_res or {}).get("total_completion_tokens") or 0)
            )
            merged_elapsed = (
                first_elapsed
                + retry_elapsed
                + float((left_res or {}).get("elapsed_ms") or 0.0)
                + float((right_res or {}).get("elapsed_ms") or 0.0)
            )
            merged_state_changes = (
                int((left_res or {}).get("state_change_count") or 0)
                + int((right_res or {}).get("state_change_count") or 0)
            )
            merged_ops = (
                int((left_res or {}).get("operations_count") or 0)
                + int((right_res or {}).get("operations_count") or 0)
            )
            merged_op_failures = (
                int((left_res or {}).get("operation_failures") or 0)
                + int((right_res or {}).get("operation_failures") or 0)
            )
            merged_rejected = sorted(
                {
                    *map(str, (left_res or {}).get("rejected_candidate_ids") or []),
                    *map(str, (right_res or {}).get("rejected_candidate_ids") or []),
                }
            )

            handled_ids: list[str] = []
            if left_ok:
                handled_ids.extend(_collect_handled_ids_for_half(left_res, left_facts))
            if right_ok:
                handled_ids.extend(_collect_handled_ids_for_half(right_res, right_facts))
            deduped_handled = sorted(set(handled_ids))

            if left_ok and right_ok:
                return {
                    "success": True,
                    "tool_calls": merged_tool_calls,
                    "tool_call_log": merged_tool_call_log,
                    "agent_reasoning": "\n".join(
                        part
                        for part in (
                            str(left_res.get("agent_reasoning") or "").strip(),
                            str(right_res.get("agent_reasoning") or "").strip(),
                        )
                        if part
                    ),
                    "total_prompt_tokens": merged_prompt,
                    "total_completion_tokens": merged_comp,
                    "total_tokens": merged_prompt + merged_comp,
                    "elapsed_ms": merged_elapsed,
                    "iterations": int(left_res.get("iterations") or 1) + int(right_res.get("iterations") or 1),
                    "operations_count": merged_ops,
                    "state_change_count": merged_state_changes,
                    "operation_failures": merged_op_failures,
                    "handled_candidate_ids": deduped_handled or None,
                    "rejected_candidate_ids": merged_rejected,
                    "finish_reason": str(right_res.get("finish_reason") or left_res.get("finish_reason") or ""),
                    "truncated": False,
                    "bisected": True,
                }

            if (left_ok or right_ok) and deduped_handled:
                # Partial progress: mark ONLY the succeeded half's handled_candidate_ids as reviewed
                # so system2_writer checkpoints them safely and picks up the remaining facts on re-scan.
                failed_half = right_res if left_ok else left_res
                logger.warning(
                    "[S2-resilience] Partial bisection progress (depth=%d): %d handled, remaining deferred",
                    _depth,
                    len(deduped_handled),
                )
                return {
                    "success": True,
                    "partial_bisection": True,
                    "tool_calls": merged_tool_calls,
                    "tool_call_log": merged_tool_call_log,
                    "agent_reasoning": str((left_res if left_ok else right_res).get("agent_reasoning") or "").strip(),
                    "total_prompt_tokens": merged_prompt,
                    "total_completion_tokens": merged_comp,
                    "total_tokens": merged_prompt + merged_comp,
                    "elapsed_ms": merged_elapsed,
                    "iterations": int((left_res or {}).get("iterations") or 1)
                    + int((right_res or {}).get("iterations") or 1),
                    "operations_count": merged_ops,
                    "state_change_count": merged_state_changes,
                    "operation_failures": merged_op_failures,
                    "handled_candidate_ids": deduped_handled,
                    "rejected_candidate_ids": merged_rejected,
                    "finish_reason": str((failed_half or {}).get("finish_reason") or ""),
                    "truncated": False,
                    "bisected": True,
                }

            # Both halves failed
            failed_base = dict(right_res if isinstance(right_res, dict) else (retry_result or result))
            failed_base["success"] = False
            failed_base["tool_calls"] = merged_tool_calls
            failed_base["tool_call_log"] = merged_tool_call_log
            failed_base["total_prompt_tokens"] = merged_prompt
            failed_base["total_completion_tokens"] = merged_comp
            failed_base["total_tokens"] = merged_prompt + merged_comp
            failed_base["elapsed_ms"] = merged_elapsed
            failed_base["state_change_count"] = merged_state_changes
            failed_base["bisected"] = True
            return failed_base

        return retry_result if isinstance(retry_result, dict) else result

    async def _guarded_run_system2_agent(
        materials: dict[str, Any],
        tool_executor: Any,
        config: Any,
        max_iterations: int = 10,
        language: str | None = None,
    ) -> dict[str, Any]:
        return await _run_with_resilience(
            materials,
            tool_executor,
            config,
            max_iterations=max_iterations,
            language=language,
            _depth=0,
        )

    _guarded_run_system2_agent._pm_s2_resilience_guard = True  # type: ignore[attr-defined]
    s2_mod.run_system2_agent = _guarded_run_system2_agent
    return True


def _install_hy_memory_sweeper_kuzu_guard() -> bool:
    """Fix CrossDomainSweeper._fetch_basics_with_beh for KuzuGraphStore list rows.

    KuzuGraphStore implements async `_run()` returning list-of-list rows rather than
    Neo4j's list-of-dict rows, causing `_fetch_basics_with_beh` to fail with
    `TypeError: list indices must be integers or slices, not str`.
    """
    try:
        from hy_memory.pipelines.cross_domain_sweeper import CrossDomainSweeper
    except Exception as exc:  # pragma: no cover - defensive against upstream refactors
        logger.debug("Skipping hy-memory sweeper Kuzu guard installation: %s", exc)
        return False

    orig = getattr(CrossDomainSweeper, "_fetch_basics_with_beh", None)
    if orig is None:
        logger.debug("Skipping hy-memory sweeper Kuzu guard: _fetch_basics_with_beh missing")
        return False
    if getattr(orig, "_pm_sweeper_kuzu_guard", False):
        return True

    async def _guarded_fetch_basics_with_beh(self: Any) -> list[dict[str, Any]]:
        gs = self.graph_store
        if hasattr(gs, "_run"):
            rows = await gs._run(
                "MATCH (m:Memory) WHERE m.isolation_key = $ik "
                "AND m.layer = 'l6_schema' AND m.status = 'active' "
                "AND m.beh_embedding IS NOT NULL "
                "RETURN m.node_id AS node_id, m.content AS content, "
                "m.embedding AS embedding, m.beh_embedding AS beh_embedding",
                {"ik": self._isolation_key},
            )
            results: list[dict[str, Any]] = []
            for r in rows or []:
                if isinstance(r, dict):
                    results.append(
                        {
                            "node_id": r["node_id"],
                            "content": r["content"],
                            "embedding": r["embedding"],
                            "beh_embedding": r["beh_embedding"],
                        }
                    )
                elif isinstance(r, (list, tuple)) and len(r) >= 4:
                    results.append(
                        {
                            "node_id": r[0],
                            "content": r[1],
                            "embedding": r[2],
                            "beh_embedding": r[3],
                        }
                    )
            return results
        return await orig(self)

    _guarded_fetch_basics_with_beh._pm_sweeper_kuzu_guard = True  # type: ignore[attr-defined]
    CrossDomainSweeper._fetch_basics_with_beh = _guarded_fetch_basics_with_beh
    return True


class HyMemoryAdapter:
    """Async adapter wrapping Tencent Hunyuan's synchronous HyMemoryClient.

    Namespace mapping:
      - owner  -> user_id / user_ids
      - domain -> agent_id / agent_ids
    All blocking SDK calls are offloaded via asyncio.to_thread and writes are serialized
    by an asyncio.Lock to prevent Chroma / SQLite lock contention.
    """

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        client: Any | None = None,
        collection_name: str = "personal_memories",
    ) -> None:
        self._settings = settings
        self._collection_name = collection_name
        self._client = client
        self._write_lock = asyncio.Lock()

    @classmethod
    def build_config_dict(
        cls,
        settings: Settings,
        *,
        collection_name: str = "personal_memories",
    ) -> dict[str, Any]:
        api_key = settings.require_magpie_api_key()
        settings.ensure_data_dirs()
        cfg: dict[str, Any] = {
            "mode": settings.hy_memory_mode,
            "enable_graph": settings.hy_memory_enable_graph,
            "vector_store": {
                "provider": "chroma",
                "collection_name": collection_name,
                "persist_directory": str(settings.chroma_dir.resolve()),
                "embedding_dims": settings.memory_embedding_dims,
                "on_disk": True,
            },
            "history": {
                "enable": True,
                "db_path": str((settings.hy_memory_dir / "history.db").resolve()),
                "record_searches": False,
            },
            "graph_store": {
                "provider": "kuzu",
                "db_path": str((settings.hy_memory_dir / "graph_db").resolve()),
            },
            "llm": {
                "provider": "openai",
                "model": settings.memory_llm_model,
                "api_key": api_key,
                "base_url": settings.magpie_base_url,
                "max_tokens": settings.memory_llm_max_tokens,
                "agent_max_tokens": settings.memory_agent_max_tokens,
                "timeout": settings.memory_llm_timeout,
            },
            "embedder": {
                "provider": "openai",
                "model": settings.memory_embedder_model,
                "api_key": api_key,
                "base_url": settings.magpie_base_url,
                "embedding_dims": settings.memory_embedding_dims,
            },
        }
        if settings.hy_memory_language:
            cfg["language"] = settings.hy_memory_language
        return cfg

    def _get_client(self) -> Any:
        if self._client is None:
            if self._settings is None:
                raise RuntimeError("HyMemoryAdapter requires either settings or a prebuilt client")
            self._settings.ensure_data_dirs()
            os.environ["MEMORY_DATA_DIR"] = str(self._settings.hy_memory_dir.resolve())
            from hy_memory import HyMemoryClient

            raw_evoling_mt = os.environ.get("MEMORY_EVOLING_MAX_TOKENS", "").strip()
            effective_s2_max_tokens = (
                int(raw_evoling_mt)
                if raw_evoling_mt.isdigit() and int(raw_evoling_mt) >= 256
                else self._settings.memory_agent_max_tokens
            )
            _install_hy_memory_s2_review_guard()
            _install_hy_memory_s2_resilience_guard()
            _install_hy_memory_kuzu_update_node_guard()
            _install_hy_memory_sweeper_kuzu_guard()
            _install_hy_memory_llm_stream_guard(
                stream_enabled=self._settings.memory_llm_stream,
                min_max_tokens=self._settings.memory_llm_max_tokens,
                s2_min_max_tokens=effective_s2_max_tokens,
                s1_reasoning_effort=self._settings.memory_llm_reasoning_effort,
                s2_model=self._settings.memory_evolve_llm_model,
                s2_reasoning_effort=self._settings.memory_evolve_llm_reasoning_effort,
            )
            _install_hy_memory_embed_truncate_guard(
                max_tokens=self._settings.memory_embedder_max_tokens,
            )
            cfg = self.build_config_dict(self._settings, collection_name=self._collection_name)
            self._client = HyMemoryClient.from_config(cfg, mode=self._settings.hy_memory_mode)
        return self._client

    @staticmethod
    def _normalize_item(
        raw: dict[str, Any],
        *,
        default_owner: str = "",
        default_domain: str = "",
    ) -> EngineMemoryItem | None:
        memory_id = str(raw.get("memory_id") or raw.get("id") or "").strip()
        if not memory_id:
            return None
        content = str(raw.get("content") or raw.get("memory") or raw.get("statement") or "").strip()
        meta = _normalize_meta_field(raw.get("meta"))
        owner = str(raw.get("user_id") or meta.get("owner") or default_owner).strip()
        domain = str(raw.get("agent_id") or meta.get("domain") or default_domain).strip()
        raw_score = raw.get("score")
        score = float(raw_score) if isinstance(raw_score, (int, float)) else None
        raw_layer = raw.get("layer")
        layer = str(raw_layer).strip() if raw_layer is not None and str(raw_layer).strip() else None
        raw_status = raw.get("status")
        status = str(raw_status).strip() if raw_status is not None and str(raw_status).strip() else None
        raw_evo = raw.get("evolution_chain")
        evolution = [e for e in raw_evo if isinstance(e, dict)] if isinstance(raw_evo, list) else None
        return EngineMemoryItem(
            memory_id=memory_id,
            content=content,
            owner=owner,
            domain=domain,
            score=score,
            layer=layer,
            status=status,
            evolution=evolution,
            metadata=meta,
            created_at=_epoch_or_str_to_iso(raw.get("created_at") or raw.get("gmt_created")),
            memory_at=_epoch_or_str_to_iso(raw.get("memory_at") or meta.get("recorded_at")),
        )

    def _allow_raw_fallback(self, client: Any | None = None) -> bool | None:
        mode = getattr(self._settings, "hy_memory_mode", None) or getattr(client, "mode", None)
        if mode is None:
            return None
        return str(mode).strip().lower() == "lite"

    @staticmethod
    def _fetch_content_previews(
        client: Any,
        resp: dict[str, Any],
        *,
        allow_raw_fallback: bool | None = None,
    ) -> dict[str, str]:
        fetched_contents: dict[str, str] = {}
        if isinstance(resp, dict) and resp.get("success") is not False:
            ids, inline_contents = _extract_memory_ids(resp, allow_raw_fallback=allow_raw_fallback)
            fetched_contents.update(inline_contents)
            for mid in ids:
                if mid not in fetched_contents and hasattr(client, "get"):
                    try:
                        item = client.get(mid)
                        if isinstance(item, dict):
                            body = str(item.get("content") or item.get("memory") or "").strip()
                            if body:
                                fetched_contents[mid] = body
                    except Exception:
                        pass
        return fetched_contents

    async def add(
        self,
        *,
        owner: str,
        domain: str,
        text: str,
        source: str = "default",
        meta: dict[str, Any] | None = None,
        memory_at: datetime | None = None,
        language: str | None = None,
    ) -> EngineAddResult:
        payload_meta = dict(meta or {})
        payload_meta.setdefault("owner", owner)
        payload_meta.setdefault("domain", domain)

        def _sync_add() -> tuple[dict[str, Any], dict[str, str]]:
            client = self._get_client()
            kwargs: dict[str, Any] = {
                "user_id": owner,
                "agent_id": domain,
                "session_id": f"{owner}:{domain}",
                "source": source,
                "meta": payload_meta,
                "memory_at": memory_at,
                "scene": "chat",
            }
            if language is not None:
                kwargs["language"] = language
            resp = client.add(text, **kwargs)
            allow_raw = self._allow_raw_fallback(client)
            return resp, self._fetch_content_previews(client, resp, allow_raw_fallback=allow_raw), allow_raw

        async with self._write_lock:
            resp, fetched_contents, allow_raw = await asyncio.to_thread(_sync_add)

        if not isinstance(resp, dict) or resp.get("success") is False:
            err = resp.get("error_message") if isinstance(resp, dict) else "Unknown error"
            raise RuntimeError(f"Hy-Memory add() failed: {err}")

        memory_ids, contents = _extract_memory_ids(resp, allow_raw_fallback=allow_raw)
        contents.update(fetched_contents)
        return EngineAddResult(memory_ids=memory_ids, contents=contents, raw=resp)

    async def add_extracted(
        self,
        *,
        owner: str,
        domain: str,
        contents: Sequence[str],
        source: str = "default",
        metadata: dict[str, Any] | None = None,
        memory_at: datetime | None = None,
        language: str | None = None,
    ) -> EngineAddResult:
        payload_meta = dict(metadata or {})
        payload_meta.setdefault("owner", owner)
        payload_meta.setdefault("domain", domain)
        facts = [str(c).strip() for c in contents if str(c).strip()]

        def _sync_add_extracted() -> tuple[dict[str, Any], dict[str, str]]:
            client = self._get_client()
            kwargs: dict[str, Any] = {
                "user_id": owner,
                "agent_id": domain,
                "session_id": f"{owner}:{domain}",
                "source": source,
                "metadata": payload_meta,
                "memory_at": memory_at,
            }
            if language is not None:
                kwargs["language"] = language
            resp = client.add_extracted(facts, **kwargs)
            allow_raw = self._allow_raw_fallback(client)
            return resp, self._fetch_content_previews(client, resp, allow_raw_fallback=allow_raw), allow_raw

        async with self._write_lock:
            resp, fetched_contents, allow_raw = await asyncio.to_thread(_sync_add_extracted)

        if not isinstance(resp, dict) or resp.get("success") is False:
            err = resp.get("error_message") if isinstance(resp, dict) else "Unknown error"
            raise RuntimeError(f"Hy-Memory add_extracted() failed: {err}")

        memory_ids, inline_contents = _extract_memory_ids(resp, allow_raw_fallback=allow_raw)
        inline_contents.update(fetched_contents)
        return EngineAddResult(memory_ids=memory_ids, contents=inline_contents, raw=resp)

    @staticmethod
    def _unpack_search_candidates(resp: dict[str, Any]) -> list[dict[str, Any]]:
        """Unpack hy-memory search responses across channel-dict and flat-list formats."""
        candidates: list[dict[str, Any]] = []
        raw_memories = resp.get("memories")
        if isinstance(raw_memories, dict):
            preferred_channels = ("normal", "schema", "proactive")
            seen_channels: set[str] = set()
            for ch in preferred_channels:
                seq = raw_memories.get(ch)
                if isinstance(seq, list):
                    candidates.extend(entry for entry in seq if isinstance(entry, dict))
                seen_channels.add(ch)
            for ch, seq in raw_memories.items():
                if ch not in seen_channels and isinstance(seq, list):
                    candidates.extend(entry for entry in seq if isinstance(entry, dict))
        elif isinstance(raw_memories, list):
            candidates.extend(entry for entry in raw_memories if isinstance(entry, dict))

        for key in ("results", "facts"):
            seq = resp.get(key)
            if isinstance(seq, list):
                candidates.extend(entry for entry in seq if isinstance(entry, dict))
        return candidates

    async def search(
        self,
        *,
        owner: str,
        domains: Sequence[str],
        query: str,
        limit: int = 10,
        min_score: float = 0.0,
        search_mode: SearchModeName = "default",
        intention_limit: int = 0,
        created_after: float | None = None,
        layers: Sequence[str] | None = None,
        queries: Sequence[str] | None = None,
        rerank: bool = True,
    ) -> list[EngineMemoryItem]:
        domain_list = [d for d in domains if d]
        if not domain_list:
            return []
        query_list = [str(q).strip() for q in (queries or []) if str(q).strip()] or None
        layer_list = [str(ly).strip() for ly in (layers or []) if str(ly).strip()] or None

        def _sync_search() -> dict[str, Any]:
            client = self._get_client()
            kwargs: dict[str, Any] = {
                "scene": "chat",
                "search_mode": search_mode,
                "user_ids": [owner],
                "agent_ids": domain_list,
                "limit": limit,
                "min_score": min_score,
                "intention_limit": intention_limit,
                "rerank": rerank,
            }
            if created_after is not None:
                kwargs["created_after"] = created_after
            if layer_list is not None:
                kwargs["layers"] = layer_list
            if query_list is not None:
                kwargs["queries"] = query_list
                return client.search(None, **kwargs)
            return client.search(query, **kwargs)

        resp = await asyncio.to_thread(_sync_search)
        if not isinstance(resp, dict):
            return []

        candidates = self._unpack_search_candidates(resp)
        items: list[EngineMemoryItem] = []
        seen: set[str] = set()
        for raw in candidates:
            item = self._normalize_item(raw, default_owner=owner)
            if item is None or item.memory_id in seen:
                continue
            if item.owner != owner or item.domain not in domain_list:
                continue
            seen.add(item.memory_id)
            items.append(item)
        return items[:limit]

    async def get(self, *, memory_id: str) -> EngineMemoryItem | None:
        def _sync_get() -> dict[str, Any] | None:
            client = self._get_client()
            return client.get(memory_id)

        raw = await asyncio.to_thread(_sync_get)
        if not isinstance(raw, dict):
            return None
        return self._normalize_item(raw)

    async def list_memories(
        self,
        *,
        owner: str,
        domains: Sequence[str] | None = None,
        include_sources: Sequence[str] | None = None,
        layers: Sequence[str] | None = None,
        statuses: Sequence[str] | None = None,
        with_evolution: bool = False,
        limit: int = 100,
        offset: int = 0,
    ) -> list[EngineMemoryItem]:
        domain_list = [d for d in (domains or []) if d] or None
        source_list = [s for s in (include_sources or []) if s] or None
        layer_list = [ly for ly in (layers or []) if ly] or None
        status_list = [st for st in (statuses or []) if st] or None

        def _sync_list() -> dict[str, Any]:
            client = self._get_client()
            kwargs: dict[str, Any] = {
                "user_id": owner,
                "agent_ids": domain_list,
                "limit": limit,
                "offset": offset,
                "order": "desc",
                "with_evolution": with_evolution,
            }
            if source_list is not None:
                kwargs["include_sources"] = source_list
            if layer_list is not None:
                kwargs["layers"] = layer_list
            if status_list is not None:
                kwargs["statuses"] = status_list
            return client.list_memories(**kwargs)

        resp = await asyncio.to_thread(_sync_list)
        if not isinstance(resp, dict):
            return []

        raw_entries: list[dict[str, Any]] = []
        if isinstance(resp.get("memories"), list):
            raw_entries.extend(e for e in resp["memories"] if isinstance(e, dict))
        vdb = resp.get("vdb")
        if isinstance(vdb, dict):
            for key in ("memories", "items", "nodes"):
                if isinstance(vdb.get(key), list):
                    raw_entries.extend(e for e in vdb[key] if isinstance(e, dict))

        items: list[EngineMemoryItem] = []
        seen: set[str] = set()
        for raw in raw_entries:
            item = self._normalize_item(raw, default_owner=owner)
            if item is None or item.memory_id in seen:
                continue
            if item.owner != owner:
                continue
            if domain_list is not None and item.domain not in domain_list:
                continue
            seen.add(item.memory_id)
            items.append(item)
        return items

    async def update(self, *, memory_id: str, content: str) -> bool:
        def _sync_update() -> dict[str, Any]:
            client = self._get_client()
            return client.update(memory_id, content)

        async with self._write_lock:
            resp = await asyncio.to_thread(_sync_update)
        return bool(isinstance(resp, dict) and resp.get("success", False))

    async def delete(self, *, memory_id: str) -> bool:
        def _sync_delete() -> dict[str, Any]:
            client = self._get_client()
            return client.delete(memory_id)

        async with self._write_lock:
            resp = await asyncio.to_thread(_sync_delete)
        return bool(isinstance(resp, dict) and resp.get("success", False))

    async def delete_all(
        self,
        *,
        owner: str,
        domains: Sequence[str] | None = None,
    ) -> int:
        domain_list = [d for d in (domains or []) if d] or None

        def _sync_delete_all() -> dict[str, Any]:
            client = self._get_client()
            return client.delete_all(user_id=owner, agent_ids=domain_list)

        async with self._write_lock:
            resp = await asyncio.to_thread(_sync_delete_all)
        if isinstance(resp, dict):
            return int(resp.get("deleted_count", 0))
        return 0

    async def get_user_profile(self, *, owner: str) -> dict[str, Any] | None:
        def _sync_profile() -> dict[str, Any]:
            client = self._get_client()
            return client.get_user_profile(user_id=owner)

        resp = await asyncio.to_thread(_sync_profile)
        if not isinstance(resp, dict):
            return None
        profile = resp.get("profile")
        return dict(profile) if isinstance(profile, dict) else None

    async def get_user_basic_info(self, *, owner: str) -> list[dict[str, Any]]:
        def _sync_basic_info() -> dict[str, Any]:
            client = self._get_client()
            return client.get_user_basic_info(user_id=owner)

        resp = await asyncio.to_thread(_sync_basic_info)
        if not isinstance(resp, dict):
            return []
        raw = resp.get("memories")
        return [dict(m) for m in raw if isinstance(m, dict)] if isinstance(raw, list) else []

    async def evolve(
        self,
        *,
        owner: str,
        domain: str,
        max_batches: int | None = None,
        language: str | None = None,
    ) -> dict[str, Any]:
        if self._settings is not None and self._settings.hy_memory_mode != "ultra":
            raise EnginePreconditionError("HY_MEMORY_MODE=ultra is required for evolve()")

        def _sync_evolve() -> dict[str, Any]:
            client = self._get_client()
            _reconcile_s2_reviewed_source_counts(client, owner=owner, domain=domain)
            with _llm_tier_scope("s2"):
                return client.evolve(
                    user_id=owner,
                    agent_id=domain,
                    max_batches=max_batches,
                    language=language,
                )

        try:
            async with self._write_lock:
                resp = await asyncio.to_thread(_sync_evolve)
        except RuntimeError as exc:
            msg = str(exc)
            if _is_ultra_mode_precondition_error(msg):
                raise EnginePreconditionError(
                    "HY_MEMORY_MODE=ultra is required for evolve()"
                ) from exc
            raise

        if not isinstance(resp, dict):
            raise EngineUpstreamError("Unexpected response from Hy-Memory evolve()")
        if resp.get("success") is False:
            err = str(resp.get("error") or resp.get("error_message") or "evolve failed")
            if _is_ultra_mode_precondition_error(err):
                raise EnginePreconditionError(f"HY_MEMORY_MODE=ultra is required for evolve(): {err}")
            raise EngineUpstreamError(f"Hy-Memory evolve() failed: {err}")
        return resp

    async def sweep(
        self,
        *,
        owner: str,
        domains: Sequence[str],
        language: str | None = None,
    ) -> dict[str, Any]:
        domain_list = [d for d in domains if d]
        if self._settings is not None and self._settings.hy_memory_mode != "ultra":
            raise EnginePreconditionError("HY_MEMORY_MODE=ultra is required for sweep()")

        def _sync_sweep() -> dict[str, Any]:
            client = self._get_client()
            with _llm_tier_scope("s2"):
                return client.sweep(
                    user_ids=[owner],
                    agent_ids=domain_list,
                    language=language,
                )

        try:
            async with self._write_lock:
                resp = await asyncio.to_thread(_sync_sweep)
        except RuntimeError as exc:
            if _is_ultra_mode_precondition_error(str(exc)):
                raise EnginePreconditionError("HY_MEMORY_MODE=ultra is required for sweep()") from exc
            raise

        if not isinstance(resp, dict):
            raise EngineUpstreamError("Unexpected response from Hy-Memory sweep()")
        if resp.get("success") is False:
            err = str(resp.get("error") or resp.get("error_message") or "sweep failed")
            if _is_ultra_mode_precondition_error(err):
                raise EnginePreconditionError(f"HY_MEMORY_MODE=ultra is required for sweep(): {err}")
            raise EngineUpstreamError(f"Hy-Memory sweep() failed: {err}")
        return resp

    async def memory_stats(
        self,
        *,
        owner: str,
        statuses: Sequence[str] | None = None,
    ) -> dict[str, Any]:
        status_list = [s for s in (statuses or []) if s] or None

        def _sync_stats() -> dict[str, Any]:
            client = self._get_client()
            return client.memory_stats(user_id=owner, statuses=status_list)

        resp = await asyncio.to_thread(_sync_stats)
        return dict(resp) if isinstance(resp, dict) else {"total": 0, "scenes": {}}

    async def history(self, *, memory_id: str) -> list[dict[str, Any]]:
        def _sync_history() -> list[dict[str, Any]]:
            client = self._get_client()
            return client.history(memory_id)

        rows = await asyncio.to_thread(_sync_history)
        return [dict(r) for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []

    async def get_recent_history(
        self,
        *,
        owner: str,
        domains: Sequence[str],
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        domain_list = [d for d in domains if d]
        if not domain_list:
            return []

        def _sync_recent() -> list[dict[str, Any]]:
            client = self._get_client()
            return client.get_recent_history(user_id=owner, agent_ids=domain_list, limit=limit)

        rows = await asyncio.to_thread(_sync_recent)
        return [dict(r) for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []

    async def build_memory_graph(
        self,
        *,
        owner: str,
        domain: str | None = None,
        limit: int = 10000,
        clear_first: bool = False,
    ) -> dict[str, Any]:
        if self._settings is not None and not self._settings.hy_memory_enable_graph:
            raise EnginePreconditionError(
                "HY_MEMORY_ENABLE_GRAPH=true is required for build_memory_graph()"
            )

        def _sync_build_graph() -> dict[str, Any]:
            client = self._get_client()
            return client.build_memory_graph(
                user_id=owner,
                agent_id=domain,
                limit=limit,
                clear_first=clear_first,
            )

        async with self._write_lock:
            resp = await asyncio.to_thread(_sync_build_graph)

        if not isinstance(resp, dict):
            raise RuntimeError("Unexpected response from Hy-Memory build_memory_graph()")
        if resp.get("success") is False:
            err = str(resp.get("error") or resp.get("error_message") or "build_memory_graph failed")
            if "graph store not enabled" in err.lower() or "enable_graph" in err.lower():
                raise EnginePreconditionError(
                    f"HY_MEMORY_ENABLE_GRAPH=true is required for build_memory_graph(): {err}"
                )
            raise RuntimeError(f"Hy-Memory build_memory_graph() failed: {err}")
        return resp

    async def build_entity_store(
        self,
        *,
        owner: str,
        domain: str,
        rebuild: bool = False,
    ) -> dict[str, Any]:
        def _sync_build_entity() -> dict[str, Any]:
            client = self._get_client()
            return client.build_entity_store(user_id=owner, agent_id=domain, rebuild=rebuild)

        async with self._write_lock:
            resp = await asyncio.to_thread(_sync_build_entity)

        if not isinstance(resp, dict) or resp.get("success") is False:
            err = resp.get("error") or resp.get("error_message") if isinstance(resp, dict) else "unknown"
            raise RuntimeError(f"Hy-Memory build_entity_store() failed: {err}")
        return resp

    async def export_user_memories(
        self,
        *,
        owner: str,
        layers: Sequence[str] | None = None,
        include_embeddings: bool = True,
        limit: int = 1000000,
    ) -> dict[str, Any]:
        layer_list = [ly for ly in (layers or []) if ly] or None

        def _sync_export() -> dict[str, Any]:
            client = self._get_client()
            return client.export_user_memories(
                user_id=owner,
                layers=layer_list,
                include_embeddings=include_embeddings,
                limit=limit,
            )

        resp = await asyncio.to_thread(_sync_export)
        if not isinstance(resp, dict) or resp.get("success") is False:
            err = resp.get("error_message") if isinstance(resp, dict) else "unknown"
            raise RuntimeError(f"Hy-Memory export_user_memories() failed: {err}")
        return resp

    async def import_user_memories(
        self,
        *,
        owner: str,
        nodes: Sequence[dict[str, Any]],
        require_empty: bool = True,
    ) -> dict[str, Any]:
        node_list = [dict(n) for n in nodes]

        def _sync_import() -> dict[str, Any]:
            client = self._get_client()
            return client.import_user_memories(
                user_id=owner,
                nodes=node_list,
                require_empty=require_empty,
            )

        async with self._write_lock:
            resp = await asyncio.to_thread(_sync_import)

        if not isinstance(resp, dict) or resp.get("success") is False:
            err = resp.get("error_message") if isinstance(resp, dict) else "unknown"
            raise RuntimeError(f"Hy-Memory import_user_memories() failed: {err}")
        return resp

    async def close(self) -> None:
        if self._client is not None and hasattr(self._client, "close"):
            await asyncio.to_thread(self._client.close)
            self._client = None


def _tokenize_for_fake_search(text: str) -> set[str]:
    """Build word tokens + CJK bigrams (unigrams for length-1 runs) for offline test matching."""
    lowered = text.lower()
    tokens: set[str] = set(re.findall(r"[a-z0-9_]+", lowered))
    cjk_runs = re.findall(r"[\u4e00-\u9fff]+", lowered)
    for run in cjk_runs:
        if len(run) == 1:
            tokens.add(run)
        else:
            for idx in range(len(run) - 1):
                tokens.add(run[idx : idx + 2])
    return tokens


class FakeMemoryEngine:
    """Deterministic in-memory MemoryEngine for offline unit & integration tests."""

    def __init__(
        self,
        *,
        extract_fn: Callable[[str], list[str]] | None = None,
        mode: str = "pro",
        enable_graph: bool = False,
        default_language: str | None = None,
    ) -> None:
        self._items: dict[str, EngineMemoryItem] = {}
        self._extract_fn = extract_fn
        self.mode = mode
        self.enable_graph = enable_graph
        self.default_language = default_language
        self._counter = 0

        self._profiles: dict[str, dict[str, Any]] = {}
        self._basic_info: dict[str, list[dict[str, Any]]] = {}
        self._history_by_id: dict[str, list[dict[str, Any]]] = {}
        self._recent_history: list[dict[str, Any]] = []

        # Inspection hooks for unit tests
        self.last_add_kwargs: dict[str, Any] = {}
        self.last_add_extracted_kwargs: dict[str, Any] = {}
        self.last_search_kwargs: dict[str, Any] = {}
        self.last_evolve_kwargs: dict[str, Any] = {}
        self.last_sweep_kwargs: dict[str, Any] = {}

    @property
    def items(self) -> dict[str, EngineMemoryItem]:
        return dict(self._items)

    def set_profile(
        self,
        owner: str,
        *,
        profile: dict[str, Any] | None = None,
        basic_info: list[dict[str, Any]] | None = None,
    ) -> None:
        if profile is not None:
            self._profiles[owner] = dict(profile)
        if basic_info is not None:
            self._basic_info[owner] = [dict(x) for x in basic_info]

    def seed_item(self, item: EngineMemoryItem) -> EngineMemoryItem:
        self._items[item.memory_id] = item.model_copy()
        return item

    def _record_history(
        self,
        *,
        memory_id: str,
        owner: str,
        domain: str,
        event: str,
        old_memory: str | None,
        new_memory: str | None,
    ) -> None:
        entry = {
            "event": event,
            "memory_id": memory_id,
            "user_id": owner,
            "agent_id": domain,
            "old_memory": old_memory,
            "new_memory": new_memory,
            "created_at": _utc_now_iso(),
        }
        self._history_by_id.setdefault(memory_id, []).append(entry)
        self._recent_history.append(entry)

    async def add(
        self,
        *,
        owner: str,
        domain: str,
        text: str,
        source: str = "default",
        meta: dict[str, Any] | None = None,
        memory_at: datetime | None = None,
        language: str | None = None,
    ) -> EngineAddResult:
        self.last_add_kwargs = {
            "owner": owner,
            "domain": domain,
            "source": source,
            "language": language or self.default_language,
        }
        extracted = self._extract_fn(text) if self._extract_fn else [text.strip()]
        facts = [fact.strip() for fact in extracted if fact and fact.strip()]
        if not facts:
            facts = [text.strip()]

        payload_meta = dict(meta or {})
        payload_meta["owner"] = owner
        payload_meta["domain"] = domain
        payload_meta.setdefault("source", source)

        return self._store_facts(
            owner=owner,
            domain=domain,
            facts=facts,
            payload_meta=payload_meta,
            memory_at=memory_at,
        )

    async def add_extracted(
        self,
        *,
        owner: str,
        domain: str,
        contents: Sequence[str],
        source: str = "default",
        metadata: dict[str, Any] | None = None,
        memory_at: datetime | None = None,
        language: str | None = None,
    ) -> EngineAddResult:
        facts = [str(c).strip() for c in contents if str(c).strip()]
        self.last_add_extracted_kwargs = {
            "owner": owner,
            "domain": domain,
            "contents": facts,
            "source": source,
            "language": language or self.default_language,
        }
        payload_meta = dict(metadata or {})
        payload_meta["owner"] = owner
        payload_meta["domain"] = domain
        payload_meta.setdefault("source", source)

        return self._store_facts(
            owner=owner,
            domain=domain,
            facts=facts,
            payload_meta=payload_meta,
            memory_at=memory_at,
        )

    def _store_facts(
        self,
        *,
        owner: str,
        domain: str,
        facts: list[str],
        payload_meta: dict[str, Any],
        memory_at: datetime | None,
    ) -> EngineAddResult:
        created_ids: list[str] = []
        contents: dict[str, str] = {}
        now_iso = _utc_now_iso()
        mem_at_iso = _epoch_or_str_to_iso(memory_at) or payload_meta.get("recorded_at") or now_iso

        for fact in facts:
            self._counter += 1
            mid = f"mem_{self._counter}_{uuid.uuid4().hex[:8]}"
            self._items[mid] = EngineMemoryItem(
                memory_id=mid,
                content=fact,
                owner=owner,
                domain=domain,
                layer="l2_fact",
                status="active",
                metadata=dict(payload_meta),
                created_at=now_iso,
                memory_at=mem_at_iso,
            )
            self._record_history(
                memory_id=mid,
                owner=owner,
                domain=domain,
                event="ADD",
                old_memory=None,
                new_memory=fact,
            )
            created_ids.append(mid)
            contents[mid] = fact

        return EngineAddResult(
            memory_ids=created_ids,
            contents=contents,
            raw={"success": True, "memory_id": created_ids[0] if created_ids else "", "memory_ids": created_ids},
        )

    async def search(
        self,
        *,
        owner: str,
        domains: Sequence[str],
        query: str,
        limit: int = 10,
        min_score: float = 0.0,
        search_mode: SearchModeName = "default",
        intention_limit: int = 0,
        created_after: float | None = None,
        layers: Sequence[str] | None = None,
        queries: Sequence[str] | None = None,
        rerank: bool = True,
    ) -> list[EngineMemoryItem]:
        self.last_search_kwargs = {
            "owner": owner,
            "domains": list(domains),
            "query": query,
            "limit": limit,
            "min_score": min_score,
            "search_mode": search_mode,
            "intention_limit": intention_limit,
            "created_after": created_after,
            "layers": list(layers) if layers is not None else None,
            "queries": list(queries) if queries is not None else None,
            "rerank": rerank,
        }
        allowed = set(domains)
        allowed_layers = set(layers) if layers else None
        effective_query = queries[-1] if queries else query
        q_lower = effective_query.strip().lower()
        q_tokens = _tokenize_for_fake_search(effective_query)
        scored: list[tuple[float, EngineMemoryItem]] = []

        for item in self._items.values():
            if item.owner != owner or item.domain not in allowed:
                continue
            if (item.status or "active") != "active":
                continue
            item_layer = item.layer or "l2_fact"
            if allowed_layers is not None:
                if item_layer not in allowed_layers:
                    continue
            elif item_layer == "l7_intention" and intention_limit <= 0:
                continue
            if created_after is not None:
                item_epoch = _iso_to_epoch(item.memory_at) or _iso_to_epoch(item.created_at)
                if item_epoch is not None and item_epoch < created_after:
                    continue

            c_lower = item.content.lower()
            if not q_lower:
                score = 1.0
            elif q_lower in c_lower:
                score = 0.95
            else:
                c_tokens = _tokenize_for_fake_search(item.content)
                overlap = len(q_tokens & c_tokens)
                score = overlap / max(len(q_tokens), 1) if q_tokens else 0.0
            if score >= min_score and (score > 0.0 or not q_lower):
                scored.append((round(score, 4), item.model_copy(update={"score": round(score, 4)})))

        scored.sort(key=lambda pair: (-pair[0], pair[1].created_at or ""))
        return [item for _, item in scored[:limit]]

    async def get(self, *, memory_id: str) -> EngineMemoryItem | None:
        item = self._items.get(memory_id)
        return item.model_copy() if item is not None else None

    async def list_memories(
        self,
        *,
        owner: str,
        domains: Sequence[str] | None = None,
        include_sources: Sequence[str] | None = None,
        layers: Sequence[str] | None = None,
        statuses: Sequence[str] | None = None,
        with_evolution: bool = False,
        limit: int = 100,
        offset: int = 0,
    ) -> list[EngineMemoryItem]:
        allowed = set(domains) if domains is not None else None
        allowed_sources = set(include_sources) if include_sources else None
        allowed_layers = set(layers) if layers else None
        allowed_statuses = set(statuses) if statuses else {"active"}

        matched: list[EngineMemoryItem] = []
        for item in self._items.values():
            if item.owner != owner:
                continue
            if allowed is not None and item.domain not in allowed:
                continue
            item_source = str(item.metadata.get("source_type") or item.metadata.get("source") or "")
            if allowed_sources is not None and item_source not in allowed_sources:
                continue
            item_layer = item.layer or "l2_fact"
            if allowed_layers is not None and item_layer not in allowed_layers:
                continue
            if allowed_layers is None and item_layer == "l1_raw":
                continue
            item_status = item.status or "active"
            if item_status not in allowed_statuses:
                continue
            copy = item.model_copy()
            if with_evolution and copy.evolution is None:
                copy = copy.model_copy(update={"evolution": list(self._history_by_id.get(item.memory_id, []))})
            elif not with_evolution:
                copy = copy.model_copy(update={"evolution": None})
            matched.append(copy)

        matched.sort(key=lambda item: item.created_at or "", reverse=True)
        return matched[offset : offset + limit]

    async def update(self, *, memory_id: str, content: str) -> bool:
        item = self._items.get(memory_id)
        if item is None:
            return False
        old_content = item.content
        self._items[memory_id] = item.model_copy(update={"content": content})
        self._record_history(
            memory_id=memory_id,
            owner=item.owner,
            domain=item.domain,
            event="UPDATE",
            old_memory=old_content,
            new_memory=content,
        )
        return True

    async def delete(self, *, memory_id: str) -> bool:
        item = self._items.pop(memory_id, None)
        if item is None:
            return False
        self._record_history(
            memory_id=memory_id,
            owner=item.owner,
            domain=item.domain,
            event="DELETE",
            old_memory=item.content,
            new_memory=None,
        )
        return True

    async def delete_all(
        self,
        *,
        owner: str,
        domains: Sequence[str] | None = None,
    ) -> int:
        allowed = set(domains) if domains is not None else None
        to_delete = [
            mid
            for mid, item in self._items.items()
            if item.owner == owner and (allowed is None or item.domain in allowed)
        ]
        for mid in to_delete:
            del self._items[mid]
        return len(to_delete)

    async def get_user_profile(self, *, owner: str) -> dict[str, Any] | None:
        profile = self._profiles.get(owner)
        return dict(profile) if profile is not None else None

    async def get_user_basic_info(self, *, owner: str) -> list[dict[str, Any]]:
        return [dict(x) for x in self._basic_info.get(owner, [])]

    async def evolve(
        self,
        *,
        owner: str,
        domain: str,
        max_batches: int | None = None,
        language: str | None = None,
    ) -> dict[str, Any]:
        if self.mode != "ultra":
            raise EnginePreconditionError("HY_MEMORY_MODE=ultra is required for evolve()")
        self.last_evolve_kwargs = {
            "owner": owner,
            "domain": domain,
            "max_batches": max_batches,
            "language": language or self.default_language,
        }
        return {
            "success": True,
            "tasks_processed": 1,
            "results": {"owner": owner, "domain": domain},
            "cross_domain_sweeper": {"swept": True},
            "elapsed_ms": 1.0,
        }

    async def sweep(
        self,
        *,
        owner: str,
        domains: Sequence[str],
        language: str | None = None,
    ) -> dict[str, Any]:
        if self.mode != "ultra":
            raise EnginePreconditionError("HY_MEMORY_MODE=ultra is required for sweep()")
        domain_list = list(domains)
        self.last_sweep_kwargs = {
            "owner": owner,
            "domains": domain_list,
            "language": language or self.default_language,
        }
        return {
            "success": True,
            "results": [{"user_id": owner, "agent_id": d, "swept": True} for d in domain_list],
            "elapsed_ms": 1.0,
        }

    async def memory_stats(
        self,
        *,
        owner: str,
        statuses: Sequence[str] | None = None,
    ) -> dict[str, Any]:
        allowed_statuses = set(statuses) if statuses else {"active"}
        owned = [
            item
            for item in self._items.values()
            if item.owner == owner and (item.status or "active") in allowed_statuses
        ]
        epochs = [e for item in owned if (e := _iso_to_epoch(item.created_at)) is not None]
        latest = int(max(epochs)) if epochs else None
        return {
            "total": len(owned),
            "scenes": {
                "chat": {
                    "count": len(owned),
                    "latest_created_at": latest,
                    "latest_updated_at": latest,
                }
            },
            "elapsed_ms": 0.5,
        }

    async def history(self, *, memory_id: str) -> list[dict[str, Any]]:
        return [dict(e) for e in self._history_by_id.get(memory_id, [])]

    async def get_recent_history(
        self,
        *,
        owner: str,
        domains: Sequence[str],
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        allowed = set(domains)
        filtered = [
            dict(e)
            for e in reversed(self._recent_history)
            if e.get("user_id") == owner and e.get("agent_id") in allowed
        ]
        return filtered[:limit]

    async def build_memory_graph(
        self,
        *,
        owner: str,
        domain: str | None = None,
        limit: int = 10000,
        clear_first: bool = False,
    ) -> dict[str, Any]:
        if not self.enable_graph:
            raise EnginePreconditionError("HY_MEMORY_ENABLE_GRAPH=true is required for build_memory_graph()")
        matched = [
            item
            for item in self._items.values()
            if item.owner == owner
            and (domain is None or item.domain == domain)
            and (item.layer or "l2_fact") == "l2_fact"
        ][:limit]
        return {
            "success": True,
            "memories_scanned": len(matched),
            "nodes": len(matched),
            "tags": len(matched),
            "semantic": max(len(matched) - 1, 0),
            "errors": 0,
            "cleared": {"nodes": len(matched)} if clear_first else {},
            "elapsed_ms": 1.0,
        }

    async def build_entity_store(
        self,
        *,
        owner: str,
        domain: str,
        rebuild: bool = False,
    ) -> dict[str, Any]:
        matched = [
            item
            for item in self._items.values()
            if item.owner == owner and item.domain == domain and (item.layer or "l2_fact") == "l2_fact"
        ]
        return {
            "success": True,
            "memories_scanned": len(matched),
            "entities_indexed": len(matched),
            "rebuild": rebuild,
            "elapsed_ms": 1.0,
        }

    async def export_user_memories(
        self,
        *,
        owner: str,
        layers: Sequence[str] | None = None,
        include_embeddings: bool = True,
        limit: int = 1000000,
    ) -> dict[str, Any]:
        allowed_layers = set(layers) if layers else None
        nodes: list[dict[str, Any]] = []
        by_layer: dict[str, int] = {}
        for item in self._items.values():
            if item.owner != owner:
                continue
            ly = item.layer or "l2_fact"
            if allowed_layers is not None and ly not in allowed_layers:
                continue
            node = item.model_dump()
            node["user_id"] = item.owner
            node["agent_id"] = item.domain
            if include_embeddings:
                node["embedding"] = [0.0, 1.0]
            nodes.append(node)
            by_layer[ly] = by_layer.get(ly, 0) + 1
            if len(nodes) >= limit:
                break
        return {
            "success": True,
            "user_id": owner,
            "nodes": nodes,
            "count": len(nodes),
            "by_layer": by_layer,
            "embedding_dims": 2048,
            "embedding_model": "fake-embedder",
            "elapsed_ms": 1.0,
        }

    async def import_user_memories(
        self,
        *,
        owner: str,
        nodes: Sequence[dict[str, Any]],
        require_empty: bool = True,
    ) -> dict[str, Any]:
        existing = [item for item in self._items.values() if item.owner == owner]
        if require_empty and existing:
            raise RuntimeError(f"Target user '{owner}' already has {len(existing)} memories (require_empty=True)")
        by_layer: dict[str, int] = {}
        imported = 0
        for node in nodes:
            node_owner = str(node.get("user_id") or node.get("owner") or owner)
            if node_owner != owner:
                raise RuntimeError(f"Node user_id '{node_owner}' does not match target owner '{owner}'")
            item = EngineMemoryItem(
                memory_id=str(node.get("memory_id") or f"imp_{uuid.uuid4().hex[:8]}"),
                content=str(node.get("content") or ""),
                owner=owner,
                domain=str(node.get("agent_id") or node.get("domain") or "thought"),
                layer=str(node.get("layer") or "l2_fact"),
                status=str(node.get("status") or "active"),
                metadata=dict(node.get("metadata") or {}),
                created_at=node.get("created_at"),
                memory_at=node.get("memory_at"),
            )
            self._items[item.memory_id] = item
            ly = item.layer or "l2_fact"
            by_layer[ly] = by_layer.get(ly, 0) + 1
            imported += 1
        return {
            "success": True,
            "user_id": owner,
            "imported_count": imported,
            "by_layer": by_layer,
            "re_embedded": 0,
            "elapsed_ms": 1.0,
        }

    async def close(self) -> None:
        return None
