"""MemoryGateway governance service orchestrating auth, routing, archive, engine, audit, and replay."""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

from personal_memory.auth import AuthorizationError, TokenPolicy
from personal_memory.db import AuditLogEntry, GovernanceStore, IngestionRecord
from personal_memory.engine import (
    VALID_MEMORY_LAYERS,
    VALID_MEMORY_STATUSES,
    VALID_SEARCH_MODES,
    EngineMemoryItem,
    EnginePreconditionError,
    EngineUpstreamError,
    MemoryEngine,
    SearchModeName,
)
from personal_memory.router import DefaultSourceRouter, DomainRouter, RoutingContext
from personal_memory.s3_archive import S3ArchiveClient, S3ArchiveError, parse_s3_uri


class NotFoundError(Exception):
    """Raised when a targeted memory_id or resource does not exist (HTTP 404)."""


class PreconditionError(Exception):
    """Raised when an operation requires a disabled runtime mode or feature flag (HTTP 409)."""


class ServiceUnavailableError(Exception):
    """Raised when an optional external backend such as S3 archive is unavailable (HTTP 503)."""


class UpstreamEngineError(Exception):
    """Raised when an upstream LLM/System2 engine operation fails (HTTP 502)."""


def _normalize_timestamp(value: str | datetime | None) -> tuple[str | None, datetime | None]:
    if value is None:
        return None, None
    if isinstance(value, datetime):
        dt = value if value.tzinfo else value.replace(tzinfo=UTC)
        return dt.isoformat(), dt
    text = str(value).strip()
    if not text:
        return None, None
    try:
        iso_candidate = text[:-1] + "+00:00" if text.endswith("Z") else text
        dt = datetime.fromisoformat(iso_candidate)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return dt.isoformat(), dt
    except ValueError:
        return text, None


def _parse_created_after_epoch(value: str | datetime | int | float | None) -> float | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, datetime):
        dt = value if value.tzinfo else value.replace(tzinfo=UTC)
        return dt.timestamp()
    text = str(value).strip()
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        pass
    try:
        iso_candidate = text[:-1] + "+00:00" if text.endswith("Z") else text
        dt = datetime.fromisoformat(iso_candidate)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return dt.timestamp()
    except ValueError as exc:
        raise ValueError(f"Invalid created_after timestamp: {value!r}") from exc


def _validate_layers(layers: Sequence[str] | None) -> list[str] | None:
    if layers is None:
        return None
    normalized: list[str] = []
    for raw in layers:
        ly = str(raw).strip().lower()
        if not ly:
            continue
        if ly not in VALID_MEMORY_LAYERS:
            raise ValueError(
                f"Invalid memory layer '{raw}'; expected one of {sorted(VALID_MEMORY_LAYERS)}"
            )
        if ly not in normalized:
            normalized.append(ly)
    return normalized or None


def _validate_statuses(statuses: Sequence[str] | None) -> list[str] | None:
    if statuses is None:
        return None
    normalized: list[str] = []
    for raw in statuses:
        st = str(raw).strip().lower()
        if not st:
            continue
        if st not in VALID_MEMORY_STATUSES:
            raise ValueError(
                f"Invalid memory status '{raw}'; expected one of {sorted(VALID_MEMORY_STATUSES)}"
            )
        if st not in normalized:
            normalized.append(st)
    return normalized or None


def compute_content_hash(
    *,
    domain: str,
    text: str,
    tags: Sequence[str],
    recorded_at: str | None,
    metadata: dict[str, Any],
    ingest_mode: str = "raw",
    extracted_facts: Sequence[str] | None = None,
) -> str:
    """Compute a deterministic SHA-256 content hash for source-level idempotency."""
    payload: dict[str, Any] = {
        "domain": domain,
        "text": text,
        "tags": sorted(str(t) for t in tags),
        "recorded_at": recorded_at,
        "metadata": metadata,
    }
    if ingest_mode != "raw" or extracted_facts is not None:
        payload["ingest_mode"] = ingest_mode
        payload["extracted_facts"] = list(extracted_facts or [])
    canonical = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        default=str,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class IngestionInput(BaseModel):
    """Canonical ingestion payload accepted by MemoryGateway.ingest()."""

    source_type: str = Field(min_length=1)
    source_ref: str = Field(min_length=1)
    text: str | None = None
    extracted_facts: list[str] | None = None
    owner: str | None = None
    domain: str | None = None
    tags: list[str] = Field(default_factory=list)
    recorded_at: str | datetime | None = None
    raw_payload: dict[str, Any] | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    content_hash: str | None = None
    language: str | None = None

    @model_validator(mode="after")
    def _validate_text_or_extracted_facts(self) -> IngestionInput:
        cleaned_text = self.text.strip() if isinstance(self.text, str) else None
        if cleaned_text == "":
            cleaned_text = None

        cleaned_facts: list[str] | None = None
        if self.extracted_facts is not None:
            cleaned_facts = [str(f).strip() for f in self.extracted_facts if str(f).strip()]
            if not cleaned_facts:
                raise ValueError("extracted_facts must contain at least one non-empty fact string")

        if cleaned_text is not None and cleaned_facts is not None:
            raise ValueError("Provide either 'text' or 'extracted_facts', not both")
        if cleaned_text is None and cleaned_facts is None:
            raise ValueError("Either 'text' or 'extracted_facts' must be provided")

        self.text = cleaned_text
        self.extracted_facts = cleaned_facts
        if isinstance(self.language, str):
            self.language = self.language.strip() or None
        return self


class IngestResult(BaseModel):
    """Result returned by MemoryGateway.ingest()."""

    status: Literal["created", "updated", "unchanged"]
    ingestion_record_id: str
    owner: str
    domain: str
    source_type: str
    source_ref: str
    content_hash: str
    memory_ids: list[str] = Field(default_factory=list)
    replaced_memory_ids: list[str] = Field(default_factory=list)


class SearchResultItem(BaseModel):
    """Single recalled memory item with provenance metadata."""

    memory_id: str
    content: str
    owner: str
    domain: str
    score: float | None = None
    layer: str | None = None
    source_type: str | None = None
    source_ref: str | None = None
    recorded_at: str | None = None
    tags: list[str] = Field(default_factory=list)
    raw_ref: dict[str, Any] | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: str | None = None


class SearchResult(BaseModel):
    """Structured search response returned by MemoryGateway.search()."""

    owner: str
    domains: list[str]
    query: str
    items: list[SearchResultItem] = Field(default_factory=list)


class MemoryRecordItem(BaseModel):
    """Memory item representation returned by list_memories() and update_memory()."""

    memory_id: str
    content: str
    owner: str
    domain: str
    layer: str | None = None
    status: str | None = None
    evolution: list[dict[str, Any]] | None = None
    source_type: str | None = None
    source_ref: str | None = None
    recorded_at: str | None = None
    tags: list[str] = Field(default_factory=list)
    raw_ref: dict[str, Any] | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: str | None = None


class DeleteResult(BaseModel):
    """Result returned by delete_memory() and delete_by_source()."""

    deleted: bool
    owner: str
    deleted_memory_ids: list[str] = Field(default_factory=list)
    source_type: str | None = None
    source_ref: str | None = None


class ReplayResult(BaseModel):
    """Summary returned by MemoryGateway.replay()."""

    processed: int = 0
    succeeded: int = 0
    failed: int = 0
    cleared_count: int = 0
    errors: list[str] = Field(default_factory=list)


class ProfileResult(BaseModel):
    """L0 personal profile and basic info returned by get_profile()."""

    owner: str
    profile: dict[str, Any] | None = None
    basic_info: list[dict[str, Any]] = Field(default_factory=list)


class EvolveResult(BaseModel):
    """Summary returned by manually triggered System 2 evolve()."""

    owner: str
    domain: str
    success: bool = True
    tasks_processed: int = 0
    results: dict[str, Any] = Field(default_factory=dict)
    cross_domain_sweeper: dict[str, Any] = Field(default_factory=dict)
    elapsed_ms: float = 0.0


class SweepResult(BaseModel):
    """Summary returned by manually triggered cross-domain sweep()."""

    owner: str
    domains: list[str] = Field(default_factory=list)
    success: bool = True
    results: list[dict[str, Any]] = Field(default_factory=list)
    elapsed_ms: float = 0.0


class GraphBuildResult(BaseModel):
    """Summary returned by manually triggered Kuzu graph backfill."""

    owner: str
    domain: str | None = None
    success: bool = True
    memories_scanned: int = 0
    nodes: int = 0
    tags: int = 0
    semantic: int = 0
    errors: int = 0
    cleared: dict[str, Any] = Field(default_factory=dict)
    elapsed_ms: float = 0.0


class MemoryStatsResult(BaseModel):
    """Policy-scoped aggregate memory statistics."""

    owner: str
    domains: list[str] = Field(default_factory=list)
    active_records: int = 0
    linked_memories: int = 0
    by_domain: dict[str, int] = Field(default_factory=dict)
    by_source_type: dict[str, int] = Field(default_factory=dict)
    engine_total: int = 0
    engine_scenes: dict[str, Any] = Field(default_factory=dict)


class HistoryEntry(BaseModel):
    """Single mutation history record returned by history / recent_history."""

    event: str = ""
    memory_id: str | None = None
    old_memory: str | None = None
    new_memory: str | None = None
    created_at: str | None = None
    domain: str | None = None
    extra: dict[str, Any] = Field(default_factory=dict)


class MemoryHistoryResult(BaseModel):
    """Chronological mutation history for a single memory_id."""

    memory_id: str
    owner: str
    domain: str
    entries: list[HistoryEntry] = Field(default_factory=list)


class RecentHistoryResult(BaseModel):
    """Reverse-chronological recent mutation history across authorized domains."""

    owner: str
    domains: list[str] = Field(default_factory=list)
    entries: list[HistoryEntry] = Field(default_factory=list)


class ArchiveTextResult(BaseModel):
    """Ownership-verified S3/MinIO text provenance document returned by get_archive_text()."""

    uri: str
    key: str
    bucket: str
    owner: str
    domain: str
    source_type: str
    source_ref: str
    content: str


def _normalize_history_entry(raw: dict[str, Any]) -> HistoryEntry:
    known = {"event", "memory_id", "old_memory", "new_memory", "created_at", "agent_id", "domain", "user_id"}
    extra = {k: v for k, v in raw.items() if k not in known}
    created = raw.get("created_at")
    return HistoryEntry(
        event=str(raw.get("event") or ""),
        memory_id=str(raw["memory_id"]) if raw.get("memory_id") is not None else None,
        old_memory=str(raw["old_memory"]) if raw.get("old_memory") is not None else None,
        new_memory=str(raw["new_memory"]) if raw.get("new_memory") is not None else None,
        created_at=str(created) if created is not None else None,
        domain=str(raw.get("agent_id") or raw.get("domain"))
        if (raw.get("agent_id") or raw.get("domain"))
        else None,
        extra=extra,
    )


class MemoryGateway:
    """Core governance facade coordinating auth, domain routing, archive, engine, audit, and replay."""

    def __init__(
        self,
        *,
        store: GovernanceStore,
        engine: MemoryEngine,
        router: DomainRouter | None = None,
        s3_archive: S3ArchiveClient | None = None,
    ) -> None:
        self._store = store
        self._engine = engine
        self._router: DomainRouter = router or DefaultSourceRouter()
        self._s3_archive = s3_archive

    @property
    def store(self) -> GovernanceStore:
        return self._store

    @property
    def engine(self) -> MemoryEngine:
        return self._engine

    @property
    def router(self) -> DomainRouter:
        return self._router

    @property
    def s3_archive(self) -> S3ArchiveClient | None:
        return self._s3_archive

    @staticmethod
    def _build_record_metadata(
        *,
        owner: str,
        domain: str,
        source_type: str,
        source_ref: str,
        tags: list[str],
        recorded_at: str | None,
        extra: dict[str, Any],
    ) -> dict[str, Any]:
        merged = dict(extra)
        merged["owner"] = owner
        merged["domain"] = domain
        merged["source_type"] = source_type
        merged["source_ref"] = source_ref
        merged["tags"] = list(tags)
        if recorded_at is not None:
            merged["recorded_at"] = recorded_at
        return merged

    @staticmethod
    def _enrich_item(
        *,
        memory_id: str,
        content: str,
        owner: str,
        domain: str,
        score: float | None,
        layer: str | None,
        engine_meta: dict[str, Any],
        created_at: str | None,
        record: IngestionRecord | None,
    ) -> SearchResultItem:
        merged_meta: dict[str, Any] = {}
        if record is not None:
            merged_meta.update(record.metadata)
        merged_meta.update(engine_meta)

        source_type = record.source_type if record else merged_meta.get("source_type")
        source_ref = record.source_ref if record else merged_meta.get("source_ref")
        recorded_at = (record.recorded_at if record else None) or merged_meta.get("recorded_at")
        raw_tags = merged_meta.get("tags")
        tags = [str(t) for t in raw_tags] if isinstance(raw_tags, list) else []
        raw_ref = merged_meta.get("raw_ref")
        if not isinstance(raw_ref, dict):
            raw_ref = None

        return SearchResultItem(
            memory_id=memory_id,
            content=content,
            owner=owner,
            domain=domain,
            score=score,
            layer=layer,
            source_type=str(source_type) if source_type else None,
            source_ref=str(source_ref) if source_ref else None,
            recorded_at=str(recorded_at) if recorded_at else None,
            tags=tags,
            raw_ref=raw_ref,
            metadata=merged_meta,
            created_at=created_at,
        )

    async def ingest(self, policy: TokenPolicy, item: IngestionInput) -> IngestResult:
        """Route, authorize, deduplicate, archive, and write an item to the memory engine."""
        started = time.perf_counter()
        owner = policy.resolve_owner(item.owner)
        decision = self._router.resolve(
            RoutingContext(
                owner=owner,
                source_type=item.source_type,
                source_ref=item.source_ref,
                explicit_domain=item.domain,
                tags=item.tags,
                metadata=item.metadata,
            )
        )
        policy.require_write(owner, decision.domain)

        is_extracted = item.extracted_facts is not None
        ingest_mode = "extracted" if is_extracted else "raw"
        normalized_text = "\n".join(item.extracted_facts) if is_extracted else (item.text or "")

        recorded_at_iso, memory_dt = _normalize_timestamp(item.recorded_at)
        extra_meta = dict(item.metadata)
        if is_extracted:
            extra_meta["ingest_mode"] = "extracted"
        merged_meta = self._build_record_metadata(
            owner=owner,
            domain=decision.domain,
            source_type=item.source_type,
            source_ref=item.source_ref,
            tags=decision.tags,
            recorded_at=recorded_at_iso,
            extra=extra_meta,
        )
        content_hash = item.content_hash or compute_content_hash(
            domain=decision.domain,
            text=normalized_text,
            tags=decision.tags,
            recorded_at=recorded_at_iso,
            metadata=merged_meta,
            ingest_mode=ingest_mode,
            extracted_facts=item.extracted_facts,
        )

        existing = self._store.get_ingestion_by_source(owner, item.source_type, item.source_ref)
        if existing is not None and existing.status == "active" and existing.content_hash == content_hash:
            links = self._store.get_links_for_ingestion(existing.id)
            linked_ids = [link.hy_memory_id for link in links]
            self._store.write_audit_log(
                AuditLogEntry(
                    token_id=policy.id,
                    action="ingest",
                    owner=owner,
                    domains=[existing.domain],
                    source_ref=item.source_ref,
                    memory_ids=linked_ids,
                    status="unchanged",
                    latency_ms=(time.perf_counter() - started) * 1000.0,
                )
            )
            return IngestResult(
                status="unchanged",
                ingestion_record_id=existing.id,
                owner=owner,
                domain=existing.domain,
                source_type=item.source_type,
                source_ref=item.source_ref,
                content_hash=content_hash,
                memory_ids=linked_ids,
                replaced_memory_ids=[],
            )

        replaced_ids: list[str] = []
        status_label: Literal["created", "updated"] = "created"
        if existing is not None:
            policy.require_write(owner, existing.domain)
            old_links = self._store.get_links_for_ingestion(existing.id)
            for link in old_links:
                await self._engine.delete(memory_id=link.hy_memory_id)
                replaced_ids.append(link.hy_memory_id)
            self._store.delete_links_for_ingestion(existing.id)
            if existing.status == "active":
                status_label = "updated"

        if is_extracted:
            assert item.extracted_facts is not None
            add_res = await self._engine.add_extracted(
                owner=owner,
                domain=decision.domain,
                contents=item.extracted_facts,
                source=item.source_type,
                metadata=merged_meta,
                memory_at=memory_dt,
                language=item.language,
            )
            raw_payload = dict(item.raw_payload) if item.raw_payload is not None else {}
            raw_payload["ingest_mode"] = "extracted"
            raw_payload["extracted_facts"] = list(item.extracted_facts)
        else:
            add_res = await self._engine.add(
                owner=owner,
                domain=decision.domain,
                text=normalized_text,
                source=item.source_type,
                meta=merged_meta,
                memory_at=memory_dt,
                language=item.language,
            )
            raw_payload = item.raw_payload if item.raw_payload is not None else {"text": normalized_text}

        record = self._store.upsert_ingestion_record(
            owner=owner,
            domain=decision.domain,
            source_type=item.source_type,
            source_ref=item.source_ref,
            content_hash=content_hash,
            raw_payload=raw_payload,
            normalized_text=normalized_text,
            metadata=merged_meta,
            recorded_at=recorded_at_iso,
            status="active",
        )

        previews = {
            mid: add_res.contents.get(mid) or normalized_text[:500]
            for mid in add_res.memory_ids
        }
        self._store.replace_memory_links(
            ingestion_record_id=record.id,
            owner=owner,
            domain=decision.domain,
            memory_ids=add_res.memory_ids,
            content_previews=previews,
        )

        self._store.write_audit_log(
            AuditLogEntry(
                token_id=policy.id,
                action="ingest",
                owner=owner,
                domains=[decision.domain],
                source_ref=item.source_ref,
                memory_ids=add_res.memory_ids,
                status=status_label,
                latency_ms=(time.perf_counter() - started) * 1000.0,
            )
        )

        return IngestResult(
            status=status_label,
            ingestion_record_id=record.id,
            owner=owner,
            domain=decision.domain,
            source_type=item.source_type,
            source_ref=item.source_ref,
            content_hash=content_hash,
            memory_ids=add_res.memory_ids,
            replaced_memory_ids=replaced_ids,
        )

    async def search(
        self,
        policy: TokenPolicy,
        *,
        query: str,
        owner: str | None = None,
        domains: Sequence[str] | None = None,
        limit: int = 10,
        min_score: float = 0.0,
        search_mode: SearchModeName = "default",
        intention_limit: int = 0,
        created_after: str | datetime | int | float | None = None,
        layers: Sequence[str] | None = None,
        queries: Sequence[str] | None = None,
        rerank: bool = True,
    ) -> SearchResult:
        """Search memories strictly within the caller's authorized owner and read_domains."""
        started = time.perf_counter()
        if search_mode not in VALID_SEARCH_MODES:
            raise ValueError(
                f"Invalid search_mode '{search_mode}'; expected one of {sorted(VALID_SEARCH_MODES)}"
            )
        if intention_limit < 0:
            raise ValueError("intention_limit must be >= 0")
        validated_layers = _validate_layers(layers)
        created_after_epoch = _parse_created_after_epoch(created_after)

        resolved_owner = policy.resolve_owner(owner)
        allowed_domains = policy.resolve_read_domains(resolved_owner, domains)

        raw_items = await self._engine.search(
            owner=resolved_owner,
            domains=allowed_domains,
            query=query,
            limit=limit,
            min_score=min_score,
            search_mode=search_mode,
            intention_limit=intention_limit,
            created_after=created_after_epoch,
            layers=validated_layers,
            queries=queries,
            rerank=rerank,
        )

        scoped_items = [
            item
            for item in raw_items
            if item.owner == resolved_owner and item.domain in allowed_domains
        ]

        links_by_mid = self._store.get_links_by_memory_ids([item.memory_id for item in scoped_items])
        records_cache: dict[str, IngestionRecord | None] = {}
        enriched: list[SearchResultItem] = []

        for item in scoped_items:
            link = links_by_mid.get(item.memory_id)
            record: IngestionRecord | None = None
            if link is not None:
                if link.ingestion_record_id not in records_cache:
                    records_cache[link.ingestion_record_id] = self._store.get_ingestion_by_id(
                        link.ingestion_record_id
                    )
                record = records_cache[link.ingestion_record_id]

            enriched.append(
                self._enrich_item(
                    memory_id=item.memory_id,
                    content=item.content,
                    owner=item.owner,
                    domain=item.domain,
                    score=item.score,
                    layer=item.layer,
                    engine_meta=item.metadata,
                    created_at=item.created_at,
                    record=record,
                )
            )

        self._store.write_audit_log(
            AuditLogEntry(
                token_id=policy.id,
                action="search",
                owner=resolved_owner,
                domains=allowed_domains,
                query_preview=query[:200],
                memory_ids=[item.memory_id for item in enriched],
                status="ok",
                latency_ms=(time.perf_counter() - started) * 1000.0,
            )
        )

        return SearchResult(
            owner=resolved_owner,
            domains=allowed_domains,
            query=query,
            items=enriched,
        )

    async def list_memories(
        self,
        policy: TokenPolicy,
        *,
        owner: str | None = None,
        domains: Sequence[str] | None = None,
        source_type: str | None = None,
        source_ref: str | None = None,
        layers: Sequence[str] | None = None,
        statuses: Sequence[str] | None = None,
        with_evolution: bool = False,
        limit: int = 50,
        offset: int = 0,
    ) -> list[MemoryRecordItem]:
        """List memories within caller's authorized owner and read_domains.

        When layers, statuses, and with_evolution are all unset/False, uses the v1 SQLite
        memory_links path. When any engine-layer filter is supplied, queries Hy-Memory's
        native list_memories() strictly scoped to (owner, allowed_domains) and enriches
        linked records with provenance metadata.
        """
        validated_layers = _validate_layers(layers)
        validated_statuses = _validate_statuses(statuses)
        resolved_owner = policy.resolve_owner(owner)
        allowed_domains = policy.resolve_read_domains(resolved_owner, domains)

        use_engine_view = bool(validated_layers or validated_statuses or with_evolution)
        if use_engine_view:
            engine_items = await self._engine.list_memories(
                owner=resolved_owner,
                domains=allowed_domains,
                include_sources=[source_type] if source_type else None,
                layers=validated_layers,
                statuses=validated_statuses,
                with_evolution=with_evolution,
                limit=limit,
                offset=offset,
            )
            scoped = [
                item
                for item in engine_items
                if item.owner == resolved_owner and item.domain in allowed_domains
            ]
            links_by_mid = self._store.get_links_by_memory_ids([i.memory_id for i in scoped])
            records_cache: dict[str, IngestionRecord | None] = {}
            results: list[MemoryRecordItem] = []
            for item in scoped:
                link = links_by_mid.get(item.memory_id)
                record: IngestionRecord | None = None
                if link is not None:
                    if link.ingestion_record_id not in records_cache:
                        records_cache[link.ingestion_record_id] = self._store.get_ingestion_by_id(
                            link.ingestion_record_id
                        )
                    record = records_cache[link.ingestion_record_id]

                enriched = self._enrich_item(
                    memory_id=item.memory_id,
                    content=item.content,
                    owner=item.owner,
                    domain=item.domain,
                    score=None,
                    layer=item.layer,
                    engine_meta=item.metadata,
                    created_at=item.created_at,
                    record=record,
                )
                if source_ref is not None and enriched.source_ref != source_ref:
                    continue
                results.append(
                    MemoryRecordItem(
                        memory_id=enriched.memory_id,
                        content=enriched.content,
                        owner=enriched.owner,
                        domain=enriched.domain,
                        layer=item.layer,
                        status=item.status,
                        evolution=item.evolution,
                        source_type=enriched.source_type,
                        source_ref=enriched.source_ref,
                        recorded_at=enriched.recorded_at,
                        tags=enriched.tags,
                        raw_ref=enriched.raw_ref,
                        metadata=enriched.metadata,
                        created_at=enriched.created_at,
                    )
                )
            return results

        pairs = self._store.list_memory_links(
            owner=resolved_owner,
            domains=allowed_domains,
            source_type=source_type,
            source_ref=source_ref,
            limit=limit,
            offset=offset,
        )

        items: list[MemoryRecordItem] = []
        for link, record in pairs:
            content = link.content_preview or record.normalized_text
            engine_item = await self._engine.get(memory_id=link.hy_memory_id)
            if engine_item is not None and engine_item.content:
                content = engine_item.content
            enriched = self._enrich_item(
                memory_id=link.hy_memory_id,
                content=content,
                owner=link.owner,
                domain=link.domain,
                score=None,
                layer=engine_item.layer if engine_item else None,
                engine_meta=engine_item.metadata if engine_item else {},
                created_at=link.created_at,
                record=record,
            )
            items.append(
                MemoryRecordItem(
                    memory_id=enriched.memory_id,
                    content=enriched.content,
                    owner=enriched.owner,
                    domain=enriched.domain,
                    layer=enriched.layer,
                    status=engine_item.status if engine_item else None,
                    source_type=enriched.source_type,
                    source_ref=enriched.source_ref,
                    recorded_at=enriched.recorded_at,
                    tags=enriched.tags,
                    raw_ref=enriched.raw_ref,
                    metadata=enriched.metadata,
                    created_at=enriched.created_at,
                )
            )
        return items

    async def _resolve_memory_ownership(
        self,
        memory_id: str,
    ) -> tuple[str, str, IngestionRecord | None, EngineMemoryItem | None]:
        link = self._store.get_link_by_memory_id(memory_id)
        engine_item = await self._engine.get(memory_id=memory_id)
        if link is None and engine_item is None:
            raise NotFoundError(f"Memory '{memory_id}' not found")

        if link is not None:
            record = self._store.get_ingestion_by_id(link.ingestion_record_id)
            return link.owner, link.domain, record, engine_item

        assert engine_item is not None
        return engine_item.owner, engine_item.domain, None, engine_item

    async def update_memory(
        self,
        policy: TokenPolicy,
        *,
        memory_id: str,
        content: str,
    ) -> MemoryRecordItem:
        """Update an individual memory's text after verifying owner and write_domains."""
        started = time.perf_counter()
        mem_owner, mem_domain, record, engine_item = await self._resolve_memory_ownership(memory_id)
        policy.require_write(mem_owner, mem_domain)

        updated = await self._engine.update(memory_id=memory_id, content=content)
        if not updated:
            raise NotFoundError(f"Memory '{memory_id}' not found in engine")

        self._store.update_link_preview(memory_id, content[:500])

        self._store.write_audit_log(
            AuditLogEntry(
                token_id=policy.id,
                action="update",
                owner=mem_owner,
                domains=[mem_domain],
                source_ref=record.source_ref if record else None,
                memory_ids=[memory_id],
                status="ok",
                latency_ms=(time.perf_counter() - started) * 1000.0,
            )
        )

        enriched = self._enrich_item(
            memory_id=memory_id,
            content=content,
            owner=mem_owner,
            domain=mem_domain,
            score=None,
            layer=engine_item.layer if engine_item else None,
            engine_meta=engine_item.metadata if engine_item else {},
            created_at=engine_item.created_at if engine_item else None,
            record=record,
        )
        return MemoryRecordItem(
            memory_id=enriched.memory_id,
            content=enriched.content,
            owner=enriched.owner,
            domain=enriched.domain,
            layer=enriched.layer,
            status=engine_item.status if engine_item else None,
            source_type=enriched.source_type,
            source_ref=enriched.source_ref,
            recorded_at=enriched.recorded_at,
            tags=enriched.tags,
            raw_ref=enriched.raw_ref,
            metadata=enriched.metadata,
            created_at=enriched.created_at,
        )

    async def delete_memory(
        self,
        policy: TokenPolicy,
        *,
        memory_id: str,
    ) -> DeleteResult:
        """Delete an individual memory after verifying owner and write_domains."""
        started = time.perf_counter()
        mem_owner, mem_domain, record, _ = await self._resolve_memory_ownership(memory_id)
        policy.require_write(mem_owner, mem_domain)

        await self._engine.delete(memory_id=memory_id)
        self._store.delete_link_by_memory_id(memory_id)

        self._store.write_audit_log(
            AuditLogEntry(
                token_id=policy.id,
                action="delete",
                owner=mem_owner,
                domains=[mem_domain],
                source_ref=record.source_ref if record else None,
                memory_ids=[memory_id],
                status="ok",
                latency_ms=(time.perf_counter() - started) * 1000.0,
            )
        )

        return DeleteResult(
            deleted=True,
            owner=mem_owner,
            deleted_memory_ids=[memory_id],
            source_type=record.source_type if record else None,
            source_ref=record.source_ref if record else None,
        )

    async def delete_by_source(
        self,
        policy: TokenPolicy,
        *,
        source_type: str,
        source_ref: str,
        owner: str | None = None,
    ) -> DeleteResult:
        """Cascade-delete all memories linked to (owner, source_type, source_ref)."""
        started = time.perf_counter()
        resolved_owner = policy.resolve_owner(owner)
        record = self._store.get_ingestion_by_source(resolved_owner, source_type, source_ref)

        if record is None:
            decision = self._router.resolve(
                RoutingContext(owner=resolved_owner, source_type=source_type, source_ref=source_ref)
            )
            policy.require_write(resolved_owner, decision.domain)
            self._store.write_audit_log(
                AuditLogEntry(
                    token_id=policy.id,
                    action="delete_source",
                    owner=resolved_owner,
                    domains=[decision.domain],
                    source_ref=source_ref,
                    memory_ids=[],
                    status="not_found",
                    latency_ms=(time.perf_counter() - started) * 1000.0,
                )
            )
            return DeleteResult(
                deleted=False,
                owner=resolved_owner,
                deleted_memory_ids=[],
                source_type=source_type,
                source_ref=source_ref,
            )

        policy.require_write(record.owner, record.domain)
        links = self._store.get_links_for_ingestion(record.id)
        deleted_ids: list[str] = []
        for link in links:
            await self._engine.delete(memory_id=link.hy_memory_id)
            deleted_ids.append(link.hy_memory_id)

        self._store.delete_links_for_ingestion(record.id)
        self._store.mark_ingestion_deleted(record.id)

        self._store.write_audit_log(
            AuditLogEntry(
                token_id=policy.id,
                action="delete_source",
                owner=resolved_owner,
                domains=[record.domain],
                source_ref=source_ref,
                memory_ids=deleted_ids,
                status="ok",
                latency_ms=(time.perf_counter() - started) * 1000.0,
            )
        )

        return DeleteResult(
            deleted=True,
            owner=resolved_owner,
            deleted_memory_ids=deleted_ids,
            source_type=source_type,
            source_ref=source_ref,
        )

    async def replay(
        self,
        policy: TokenPolicy,
        *,
        owner: str | None = None,
        source_type: str | None = None,
        re_route: bool = True,
        clear_engine: bool = True,
    ) -> ReplayResult:
        """Rebuild engine memories from active archived ingestion_records."""
        started = time.perf_counter()
        target_owners = [policy.resolve_owner(owner)] if owner else list(policy.owners)
        result = ReplayResult()

        all_records: list[IngestionRecord] = []
        for target_owner in target_owners:
            offset = 0
            page_size = 500
            while True:
                batch = self._store.list_ingestion_records(
                    owner=target_owner,
                    source_type=source_type,
                    status="active",
                    limit=page_size,
                    offset=offset,
                )
                if not batch:
                    break
                all_records.extend(batch)
                if len(batch) < page_size:
                    break
                offset += page_size

        resolved_targets: list[tuple[IngestionRecord, str, list[str]]] = []
        for record in all_records:
            policy.require_write(record.owner, record.domain)
            raw_tags = record.metadata.get("tags")
            tags = [str(t) for t in raw_tags] if isinstance(raw_tags, list) else []
            if re_route:
                decision = self._router.resolve(
                    RoutingContext(
                        owner=record.owner,
                        source_type=record.source_type,
                        source_ref=record.source_ref,
                        explicit_domain=None,
                        tags=tags,
                        metadata=record.metadata,
                    )
                )
                target_domain = decision.domain
                target_tags = decision.tags
            else:
                target_domain = record.domain
                target_tags = tags
            policy.require_write(record.owner, target_domain)
            resolved_targets.append((record, target_domain, target_tags))

        if clear_engine:
            if source_type is None:
                for target_owner in target_owners:
                    result.cleared_count += await self._engine.delete_all(owner=target_owner)
            else:
                for record, _, _ in resolved_targets:
                    old_links = self._store.get_links_for_ingestion(record.id)
                    for link in old_links:
                        if await self._engine.delete(memory_id=link.hy_memory_id):
                            result.cleared_count += 1

        for record, target_domain, target_tags in resolved_targets:
            result.processed += 1
            try:
                recorded_at_iso, memory_dt = _normalize_timestamp(record.recorded_at)
                rebuilt_meta = self._build_record_metadata(
                    owner=record.owner,
                    domain=target_domain,
                    source_type=record.source_type,
                    source_ref=record.source_ref,
                    tags=target_tags,
                    recorded_at=recorded_at_iso,
                    extra=record.metadata,
                )

                is_extracted = (
                    record.metadata.get("ingest_mode") == "extracted"
                    or record.raw_payload.get("ingest_mode") == "extracted"
                )
                raw_facts = record.raw_payload.get("extracted_facts")
                if is_extracted and isinstance(raw_facts, list) and raw_facts:
                    facts = [str(f).strip() for f in raw_facts if str(f).strip()]
                    add_res = await self._engine.add_extracted(
                        owner=record.owner,
                        domain=target_domain,
                        contents=facts,
                        source=record.source_type,
                        metadata=rebuilt_meta,
                        memory_at=memory_dt,
                    )
                    new_hash = compute_content_hash(
                        domain=target_domain,
                        text=record.normalized_text,
                        tags=target_tags,
                        recorded_at=recorded_at_iso,
                        metadata=rebuilt_meta,
                        ingest_mode="extracted",
                        extracted_facts=facts,
                    )
                else:
                    add_res = await self._engine.add(
                        owner=record.owner,
                        domain=target_domain,
                        text=record.normalized_text,
                        source=record.source_type,
                        meta=rebuilt_meta,
                        memory_at=memory_dt,
                    )
                    new_hash = compute_content_hash(
                        domain=target_domain,
                        text=record.normalized_text,
                        tags=target_tags,
                        recorded_at=recorded_at_iso,
                        metadata=rebuilt_meta,
                    )

                self._store.upsert_ingestion_record(
                    owner=record.owner,
                    domain=target_domain,
                    source_type=record.source_type,
                    source_ref=record.source_ref,
                    content_hash=new_hash,
                    raw_payload=record.raw_payload,
                    normalized_text=record.normalized_text,
                    metadata=rebuilt_meta,
                    recorded_at=recorded_at_iso,
                    status="active",
                )
                previews = {
                    mid: add_res.contents.get(mid) or record.normalized_text[:500]
                    for mid in add_res.memory_ids
                }
                self._store.replace_memory_links(
                    ingestion_record_id=record.id,
                    owner=record.owner,
                    domain=target_domain,
                    memory_ids=add_res.memory_ids,
                    content_previews=previews,
                )
                result.succeeded += 1
            except Exception as exc:
                result.failed += 1
                result.errors.append(f"{record.owner}/{record.source_type}/{record.source_ref}: {exc}")

        self._store.write_audit_log(
            AuditLogEntry(
                token_id=policy.id,
                action="replay",
                owner=owner or ",".join(target_owners),
                domains=sorted({d for _, d, _ in resolved_targets}),
                source_ref=source_type,
                memory_ids=[],
                status="ok" if result.failed == 0 else "partial",
                latency_ms=(time.perf_counter() - started) * 1000.0,
            )
        )
        return result

    # ------------------------------------------------------------------
    # v1.1 Cognition, Observability & Ownership-Verified S3 Archive
    # ------------------------------------------------------------------

    async def get_profile(
        self,
        policy: TokenPolicy,
        *,
        owner: str | None = None,
    ) -> ProfileResult:
        """Retrieve owner's L0 personal profile and basic info (zero LLM/embedding cost)."""
        started = time.perf_counter()
        resolved_owner = policy.resolve_owner(owner)
        allowed_domains = policy.resolve_read_domains(resolved_owner)

        profile = await self._engine.get_user_profile(owner=resolved_owner)
        basic_info = await self._engine.get_user_basic_info(owner=resolved_owner)

        self._store.write_audit_log(
            AuditLogEntry(
                token_id=policy.id,
                action="profile",
                owner=resolved_owner,
                domains=allowed_domains,
                status="ok",
                latency_ms=(time.perf_counter() - started) * 1000.0,
            )
        )
        return ProfileResult(owner=resolved_owner, profile=profile, basic_info=basic_info)

    async def evolve(
        self,
        policy: TokenPolicy,
        *,
        owner: str | None = None,
        domain: str | None = None,
        max_batches: int | None = None,
        language: str | None = None,
    ) -> EvolveResult:
        """Manually trigger one System 2 cognition evolution cycle (requires HY_MEMORY_MODE=ultra)."""
        started = time.perf_counter()
        resolved_owner = policy.resolve_owner(owner)
        if domain is not None and domain.strip():
            target_domain = domain.strip()
        elif len(policy.write_domains) == 1:
            target_domain = policy.write_domains[0]
        elif "thought" in policy.write_domains:
            target_domain = "thought"
        elif policy.write_domains:
            target_domain = policy.write_domains[0]
        else:
            raise AuthorizationError(f"Token '{policy.id}' has no write permissions")

        policy.require_write(resolved_owner, target_domain)

        try:
            raw = await self._engine.evolve(
                owner=resolved_owner,
                domain=target_domain,
                max_batches=max_batches,
                language=language,
            )
        except EnginePreconditionError as exc:
            raise PreconditionError(str(exc)) from exc
        except EngineUpstreamError as exc:
            raise UpstreamEngineError(str(exc)) from exc

        self._store.write_audit_log(
            AuditLogEntry(
                token_id=policy.id,
                action="evolve",
                owner=resolved_owner,
                domains=[target_domain],
                status="ok",
                latency_ms=(time.perf_counter() - started) * 1000.0,
            )
        )
        return EvolveResult(
            owner=resolved_owner,
            domain=target_domain,
            success=bool(raw.get("success", True)),
            tasks_processed=int(raw.get("tasks_processed", 0)),
            results=dict(raw.get("results") or {}),
            cross_domain_sweeper=dict(raw.get("cross_domain_sweeper") or {}),
            elapsed_ms=float(raw.get("elapsed_ms", 0.0)),
        )

    async def sweep(
        self,
        policy: TokenPolicy,
        *,
        owner: str | None = None,
        domains: Sequence[str] | None = None,
        language: str | None = None,
    ) -> SweepResult:
        """Manually trigger cross-domain sweeper (requires HY_MEMORY_MODE=ultra)."""
        started = time.perf_counter()
        resolved_owner = policy.resolve_owner(owner)
        if not policy.write_domains:
            raise AuthorizationError(f"Token '{policy.id}' has no write permissions")

        if domains:
            target_domains: list[str] = []
            for d in domains:
                cleaned = d.strip()
                if not cleaned:
                    continue
                policy.require_write(resolved_owner, cleaned)
                if cleaned not in target_domains:
                    target_domains.append(cleaned)
            if not target_domains:
                target_domains = list(policy.write_domains)
        else:
            target_domains = list(policy.write_domains)

        try:
            raw = await self._engine.sweep(
                owner=resolved_owner,
                domains=target_domains,
                language=language,
            )
        except EnginePreconditionError as exc:
            raise PreconditionError(str(exc)) from exc
        except EngineUpstreamError as exc:
            raise UpstreamEngineError(str(exc)) from exc

        self._store.write_audit_log(
            AuditLogEntry(
                token_id=policy.id,
                action="sweep",
                owner=resolved_owner,
                domains=target_domains,
                status="ok",
                latency_ms=(time.perf_counter() - started) * 1000.0,
            )
        )
        raw_results = raw.get("results")
        return SweepResult(
            owner=resolved_owner,
            domains=target_domains,
            success=bool(raw.get("success", True)),
            results=[dict(r) for r in raw_results if isinstance(r, dict)] if isinstance(raw_results, list) else [],
            elapsed_ms=float(raw.get("elapsed_ms", 0.0)),
        )

    async def build_memory_graph(
        self,
        policy: TokenPolicy,
        *,
        owner: str | None = None,
        domain: str | None = None,
        limit: int = 10000,
        clear_first: bool = False,
    ) -> GraphBuildResult:
        """Manually backfill Kuzu knowledge graph (requires HY_MEMORY_ENABLE_GRAPH=true)."""
        started = time.perf_counter()
        resolved_owner = policy.resolve_owner(owner)
        target_domain = domain.strip() if isinstance(domain, str) and domain.strip() else None

        if target_domain is not None:
            policy.require_write(resolved_owner, target_domain)
            audit_domains = [target_domain]
        else:
            if not policy.write_domains:
                raise AuthorizationError(f"Token '{policy.id}' has no write permissions")
            active_domains = self._store.list_active_domains(owner=resolved_owner)
            for active_domain in active_domains:
                policy.require_write(resolved_owner, active_domain)
            audit_domains = active_domains or list(policy.write_domains)

        try:
            raw = await self._engine.build_memory_graph(
                owner=resolved_owner,
                domain=target_domain,
                limit=limit,
                clear_first=clear_first,
            )
        except EnginePreconditionError as exc:
            raise PreconditionError(str(exc)) from exc

        self._store.write_audit_log(
            AuditLogEntry(
                token_id=policy.id,
                action="build_graph",
                owner=resolved_owner,
                domains=audit_domains,
                status="ok",
                latency_ms=(time.perf_counter() - started) * 1000.0,
            )
        )
        return GraphBuildResult(
            owner=resolved_owner,
            domain=target_domain,
            success=bool(raw.get("success", True)),
            memories_scanned=int(raw.get("memories_scanned", 0)),
            nodes=int(raw.get("nodes", 0)),
            tags=int(raw.get("tags", 0)),
            semantic=int(raw.get("semantic", 0)),
            errors=int(raw.get("errors", 0)),
            cleared=dict(raw.get("cleared") or {}),
            elapsed_ms=float(raw.get("elapsed_ms", 0.0)),
        )

    async def get_stats(
        self,
        policy: TokenPolicy,
        *,
        owner: str | None = None,
    ) -> MemoryStatsResult:
        """Return policy-scoped governance counts combined with engine memory statistics."""
        resolved_owner = policy.resolve_owner(owner)
        allowed_domains = policy.resolve_read_domains(resolved_owner)

        gov = self._store.count_by_domain_and_source(owner=resolved_owner, domains=allowed_domains)
        engine_raw = await self._engine.memory_stats(owner=resolved_owner)

        return MemoryStatsResult(
            owner=resolved_owner,
            domains=allowed_domains,
            active_records=gov.active_records,
            linked_memories=gov.linked_memories,
            by_domain=gov.by_domain,
            by_source_type=gov.by_source_type,
            engine_total=int(engine_raw.get("total", 0)),
            engine_scenes=dict(engine_raw.get("scenes") or {}),
        )

    async def get_recent_history(
        self,
        policy: TokenPolicy,
        *,
        owner: str | None = None,
        domains: Sequence[str] | None = None,
        limit: int = 50,
    ) -> RecentHistoryResult:
        """Return reverse-chronological recent mutation history scoped to authorized domains."""
        resolved_owner = policy.resolve_owner(owner)
        allowed_domains = policy.resolve_read_domains(resolved_owner, domains)

        raw_entries = await self._engine.get_recent_history(
            owner=resolved_owner,
            domains=allowed_domains,
            limit=limit,
        )
        entries = [_normalize_history_entry(r) for r in raw_entries]
        return RecentHistoryResult(
            owner=resolved_owner,
            domains=allowed_domains,
            entries=entries,
        )

    async def get_memory_history(
        self,
        policy: TokenPolicy,
        *,
        memory_id: str,
    ) -> MemoryHistoryResult:
        """Return chronological mutation history for a single memory_id after read authorization."""
        mem_owner, mem_domain, _, _ = await self._resolve_memory_ownership(memory_id)
        if not policy.can_read(mem_owner, mem_domain):
            raise AuthorizationError(
                f"Token '{policy.id}' is not authorized to read history for memory '{memory_id}'"
            )

        raw_entries = await self._engine.history(memory_id=memory_id)
        entries = [_normalize_history_entry(r) for r in raw_entries]
        return MemoryHistoryResult(
            memory_id=memory_id,
            owner=mem_owner,
            domain=mem_domain,
            entries=entries,
        )

    async def get_archive_text(
        self,
        policy: TokenPolicy,
        *,
        uri: str,
    ) -> ArchiveTextResult:
        """Retrieve an archived S3/MinIO text document after strict ownership verification.

        NEVER contacts S3 unless the canonicalized URI/key maps to an active ingestion_record
        whose (owner, domain) is authorized by policy.owners and policy.read_domains.
        """
        started = time.perf_counter()
        if self._s3_archive is None:
            raise ServiceUnavailableError("S3 archive storage is not configured on this server")
        if not policy.read_domains:
            raise AuthorizationError(
                f"Token '{policy.id}' has no read permissions (write-only token)"
            )

        try:
            bucket, key = parse_s3_uri(uri, self._s3_archive.bucket)
        except ValueError as exc:
            raise AuthorizationError(f"Invalid archive URI: {exc}") from exc

        if bucket != self._s3_archive.bucket:
            raise AuthorizationError(
                f"Archive bucket '{bucket}' is not permitted on this server"
            )

        canonical_uri = f"s3://{bucket}/{key}"
        candidates = self._store.find_ingestion_by_archive_uri(canonical_uri, key)
        authorized_record: IngestionRecord | None = None
        for rec in candidates:
            raw_ref = rec.metadata.get("raw_ref")
            if not isinstance(raw_ref, dict) or str(raw_ref.get("provider") or "").strip().lower() != "s3":
                continue
            if policy.can_read(rec.owner, rec.domain):
                authorized_record = rec
                break

        if authorized_record is None:
            raise AuthorizationError(
                f"Token '{policy.id}' is not authorized to access archive '{canonical_uri}'"
            )

        try:
            content = await asyncio.to_thread(self._s3_archive.get_text, canonical_uri)
        except S3ArchiveError as exc:
            raise ServiceUnavailableError(f"Failed to fetch S3 archive '{canonical_uri}': {exc}") from exc

        self._store.write_audit_log(
            AuditLogEntry(
                token_id=policy.id,
                action="archive_read",
                owner=authorized_record.owner,
                domains=[authorized_record.domain],
                source_ref=authorized_record.source_ref,
                query_preview=canonical_uri[:200],
                status="ok",
                latency_ms=(time.perf_counter() - started) * 1000.0,
            )
        )

        return ArchiveTextResult(
            uri=canonical_uri,
            key=key,
            bucket=bucket,
            owner=authorized_record.owner,
            domain=authorized_record.domain,
            source_type=authorized_record.source_type,
            source_ref=authorized_record.source_ref,
            content=content,
        )
