# Design: Personal Memory Service v1.1

## Context

See [proposal.md](./proposal.md) for motivation and capability scope.

With `personal-memory-v1` archived into `openspec/specs/`, the service wraps `hy-memory==2.0.17` (`mode="pro"`, `enable_graph=False`) behind `HyMemoryAdapter` (`src/personal_memory/engine.py`) and `MemoryGateway` (`src/personal_memory/service.py`), exposing REST (`api.py`), Streamable HTTP MCP (`mcp_server.py`), CLI (`cli.py`), and a MinIO/S3 archive client (`s3_archive.py`).

Direct inspection of `hy-memory==2.0.17` in `.venv` verified every SDK contract this design builds on:
1. **Profile (zero LLM/embedding)**: `get_user_profile(*, user_id)` returns `{"request_id", "profile": dict | None, "elapsed_ms"}`; `get_user_basic_info(*, user_id="")` returns `{"request_id", "memories": [...], "elapsed_ms"}`. Both are partitioned by `user_id` (`owner`), not `agent_id`.
2. **System 2 Cognition (`ultra`-only)**: `evolve(user_id, agent_id="default_agent", max_batches=None, language=None)` raises `RuntimeError` unless `self._mode == "ultra"`. `sweep(user_ids, agent_ids=None, language=None)` requires `System2Writer` (`ultra`-only) and returns `{"success": False, "error": "System2Writer not available."}` when unavailable.
3. **Graph Backfill (`enable_graph=True`)**: `build_memory_graph(user_id, *, agent_id=None, limit=10000, clear_first=False)` returns `{"success": False, "error": "graph store not enabled ..."}` when disabled, and `{"success": True, "memories_scanned", "nodes", "tags", "semantic", "errors", "elapsed_ms", "cleared"}` when enabled.
4. **Stats & History**: `memory_stats(*, user_id="", statuses=None)` returns `{"total", "scenes": {"chat": {...}, "coding": {...}, "working": {...}}, "request_id", "elapsed_ms"}`. `history(memory_id)` returns chronological `list[dict]`. `get_recent_history(user_id="", agent_ids=None, limit=50)` returns reverse-chronological `list[dict]` scoped by `user_id` and `agent_ids`.
5. **Advanced Search & Engine List**: `search(...)` natively accepts `search_mode="default"|"agentic"`, `intention_limit=0`, `created_after: float | None` (Unix epoch seconds), `layers: list[str] | None`, `queries: list[str] | None`, `rerank=True`. `list_memories(...)` natively accepts `user_id`, `agent_ids`, `include_sources`, `layers`, `statuses`, `with_evolution`, `limit`, `offset`, `order`. Valid enum values:
   - `MemoryLayer`: `l0_basic_info`, `l1_raw`, `l2_fact`, `l3_summary`, `l4_identity`, `l5_knowledge`, `l6_schema`, `l7_intention`
   - `MemoryStatus`: `active`, `superseded`, `negated`, `conflicted`, `shadow`, `archived`
6. **Pre-Extracted Write & Language**: `add_extracted(contents: str | list[str], *, user_id="", agent_id="default_agent", session_id="default_session", source="default", metadata=None, memory_at=None, request_id=None, language=None)` skips LLM extraction, runs reconcile directly into `L2_FACT`, and returns `{"success", "memory_id", "memory_ids", "ops_summary", ...}`. Note: `add_extracted` accepts `metadata=` (not `meta=`), whereas `add()` accepts `meta=`. `MemoryConfig.language` sets client default prompt/output language, overridable per-call on `add`, `add_extracted`, `evolve`, and `sweep`.
7. **Backup & Entity Store (CLI-only)**: `export_user_memories(user_id, *, layers=None, include_embeddings=True, limit=1000000)` exports all user nodes + embeddings (zero LLM calls); `import_user_memories(user_id, nodes, *, require_empty=True)` restores them with rollback on failure; `build_entity_store(user_id, *, agent_id="default_agent", rebuild=False)` indexes entities from existing `L2_FACT`s in both `pro` and `ultra` modes.

## Goals / Non-Goals

**Goals:**
- Expose Plan A personal-cognition, observability, advanced search, unified write (`extracted_facts`), unified engine-layer list, and ownership-verified cross-host S3 text archive retrieval across REST, MCP, and CLI with 100% `TokenPolicy` enforcement and backward compatibility.
- Keep zero background/cron LLM jobs: every LLM-invoking operation (`evolve`, `sweep`, `search_mode="agentic"`, `build-entity-store`) runs strictly on explicit caller/operator request.
- Keep dangerous/bulk vector backup & migration tools (`export`, `import`, `build-entity-store`) strictly CLI-only (zero HTTP/MCP attack surface).
- Maintain 100% offline testability via extended `FakeMemoryEngine` and fake boto3 S3 clients.

**Non-Goals:**
- **`scene="working" | "coding"` passthrough is deferred to v1.2**: In `hy-memory==2.0.17`, pure text writes silently fall back to `chat`; v1.1 keeps all REST/MCP writes and searches focused cleanly on personal cognitive `chat` memory.
- No scheduled/automatic background `evolve` or `sweep` loops.
- No binary audio streaming over HTTP/MCP (audio download remains on local CLI `personal-memory s3-get <uri> --output ...`).
- No breaking changes to v1 REST paths, MCP tools, CLI flags, or SQLite tables.

## Decisions

### 1. Unified Write (`extracted_facts`) & `ingest_mode="extracted"` Archive Fidelity (Decision 1)
- **Decision**: Extend `IngestionInput`, `POST /v1/memories/ingest`, and MCP `memory_save` with optional `extracted_facts: list[str] | None = None` and `language: str | None = None`. Enforce mutual exclusivity: providing `extracted_facts` together with `text`/`content`/`voice_payload` (or providing none of them) raises validation error (`422` / MCP `ToolError`).
- When `extracted_facts` is provided:
  - Normalize non-empty stripped strings (`min_length=1`), compute `normalized_text = "\n".join(extracted_facts)` for hash/preview readability, and persist `metadata["ingest_mode"] = "extracted"` and `raw_payload = {"ingest_mode": "extracted", "extracted_facts": extracted_facts}` in `ingestion_records`.
  - Include `ingest_mode` and `extracted_facts` in `compute_content_hash(...)` so idempotency (`unchanged`) and edits (`updated` with stale-link deletion) work identically to raw text.
  - Call `engine.add_extracted(owner=owner, domain=decision.domain, contents=extracted_facts, source=item.source_type, metadata=merged_meta, memory_at=memory_dt, language=item.language)` instead of `engine.add(...)`.
  - During `MemoryGateway.replay(...)`, inspect `record.metadata.get("ingest_mode") == "extracted"` (or `record.raw_payload.get("ingest_mode") == "extracted"`): replay those records through `engine.add_extracted(...)` using `record.raw_payload["extracted_facts"]`, while normal records continue through `engine.add(...)`.
  - Because `HyMemoryClient.add_extracted` does not persist custom `meta=`, `MemoryGateway.search` and `list_memories` continue joining `memory_links` -> `ingestion_records` in SQLite so `source_type`, `source_ref`, `recorded_at`, `tags`, and `raw_ref` are always returned faithfully.
  - Anker voice (`anker_voice`) keeps using `add()` by default.
- **Alternatives Considered**:
  - *Separate `/v1/memories/ingest-extracted` endpoint & `memory_save_extracted` tool*: Duplicates auth, routing, idempotency, and MCP tool schema surface. Extending existing `ingest` / `memory_save` keeps one unified write contract.

### 2. Unified List (`layers` / `statuses` / `with_evolution`) on Existing `GET /v1/memories`, `memory_list`, and `cli list` (Decision A)
- **Decision**: Add optional `layers: list[MemoryLayer] | None = None`, `statuses: list[MemoryStatus] | None = None`, and `with_evolution: bool = False` to `MemoryGateway.list_memories`, `GET /v1/memories`, MCP `memory_list`, and CLI `list`.
- **Routing behavior**:
  - When ALL three are default (`layers is None`, `statuses is None`, `with_evolution is False`): execute the exact v1 SQLite `memory_links` listing path (100% backward-compatible ordering and behavior).
  - When ANY of `layers`, `statuses`, or `with_evolution=True` is supplied: call `engine.list_memories(owner=resolved_owner, domains=allowed_domains, include_sources=[source_type] if source_type else None, layers=..., statuses=..., with_evolution=with_evolution, limit=limit, offset=offset)`. Apply defense-in-depth owner/domain filtering, enrich linked IDs from `memory_links` + `ingestion_records` (adding `source_type`, `source_ref`, `tags`, `raw_ref`; if `source_ref` filter was also requested, filter on enriched `source_ref`), and populate `layer`, `status`, and `evolution` on `MemoryRecordItem`.
- **Alternatives Considered**:
  - *Always querying engine `list_memories`*: Would change default v1 pagination/sorting when non-linked system nodes (`l0_basic_info`, `l6_schema`) exist. Gating engine-layer mode on explicit filters preserves 100% v1 compatibility.

### 3. Advanced `search` Parameters & `layer` Output
- **Decision**: Extend `MemoryGateway.search`, `POST /v1/memories/search`, MCP `memory_search`, and CLI `search` with:
  - `search_mode: Literal["default", "agentic"] = "default"` (default zero LLM)
  - `intention_limit: int = Field(default=0, ge=0, le=50)` (opt-in L7 intention recall)
  - `created_after: str | float | int | None = None` (ISO-8601 string or Unix epoch seconds; normalized to `float` epoch seconds before calling `HyMemoryClient.search`)
  - `layers: list[MemoryLayer] | None = None`
  - `queries: list[str] | None = None`
  - `rerank: bool = True`
- Populate `layer: str | None = None` on `EngineMemoryItem`, `SearchResultItem`, and `MemoryRecordItem` (preserving `raw.get("layer")` from `hy-memory` `_public_search_views` and `list_memories`).
- **Rationale**: Zero overhead under defaults; lets AGY opt into L7 intention recall, date-bounded search, multi-query context, or `agentic` judge+rewrite on demand.

### 4. Exception Mapping for Mode, Graph, and S3 Preconditions
- **Decision**: Introduce two domain exceptions in `service.py`:
  - `PreconditionError(Exception)` -> HTTP `409 Conflict` / MCP `ToolError` (raised when `evolve`/`sweep` runs under `HY_MEMORY_MODE != "ultra"`, or `build_memory_graph` runs under `HY_MEMORY_ENABLE_GRAPH=false`).
  - `ServiceUnavailableError(Exception)` -> HTTP `503 Service Unavailable` / MCP `ToolError` (raised when `get_archive_text` runs without S3 configured or when S3 backend is unreachable).
- **Rationale**: Prevents raw SDK `RuntimeError` or config misses from returning HTTP 500 and surfaces actionable guidance.

### 5. Ownership Verification for Cross-Host S3 Archive Retrieval
- **Decision**: Add idempotent SQLite expression indexes in `GovernanceStore.init_schema()`:
  - `CREATE INDEX IF NOT EXISTS idx_ingestion_raw_ref_url ON ingestion_records(json_extract(metadata_json, '$.raw_ref.url'))`
  - `CREATE INDEX IF NOT EXISTS idx_ingestion_raw_ref_token ON ingestion_records(json_extract(metadata_json, '$.raw_ref.doc_token'))`
- In `MemoryGateway.get_archive_text(policy, *, uri)`:
  1. Require configured `S3ArchiveClient` (else `ServiceUnavailableError` -> 503).
  2. Reject write-only tokens (`not policy.read_domains` -> `AuthorizationError` -> 403).
  3. Canonicalize `uri` via `parse_s3_uri(uri, s3_client.bucket)` into `(bucket, key)` and `canonical_uri = f"s3://{bucket}/{key}"`. Reject `bucket != s3_client.bucket` with `AuthorizationError` (403).
  4. Query `GovernanceStore.find_ingestion_by_archive_uri(canonical_uri, key)` (active records only). If no matching active record has `record.owner in policy.owners` AND `record.domain in policy.read_domains`, raise `AuthorizationError` (403) WITHOUT touching S3!
  5. Offload `s3_client.get_text(canonical_uri)` via `asyncio.to_thread`, record an audit log entry (`action="archive_read"`), and return `{uri, key, bucket, owner, domain, source_type, source_ref, content}`.
- **Rationale**: Prevents arbitrary bucket key reads / IDOR on shared MinIO buckets while staying 100% compatible with existing `voice/YYYY/MM/...` keys and v1 `app.db` files.

### 6. Policy Scoping for Profile, Stats, History & Static-Before-Parameterized REST Routes
- **Decision**:
  - `get_profile(policy, *, owner=None)`: validates `owner` + non-empty `read_domains` (rejects write-only tokens with 403), fetches `get_user_profile` + `get_user_basic_info`, writes audit entry (`action="profile"`).
  - `get_stats(policy, *, owner=None)`: validates `owner` + `allowed_domains`, returns SQLite per-domain/per-source counts filtered strictly to `allowed_domains` plus engine `memory_stats` scenes/timestamps.
  - `get_recent_history(policy, *, owner=None, domains=None, limit=50)`: validates `owner` + `allowed_domains = policy.resolve_read_domains(owner, domains)`, calls `engine.get_recent_history(owner=owner, domains=allowed_domains, limit=limit)` (always passing non-empty `agent_ids=allowed_domains` so `hy-memory` never widens to all agents!).
  - `get_memory_history(policy, *, memory_id)`: resolves ownership via `_resolve_memory_ownership(memory_id)` (`NotFoundError` -> 404), enforces `policy.can_read(mem_owner, mem_domain)` (`AuthorizationError` -> 403), then calls `engine.history(memory_id=memory_id)`.
  - **Route Registration Order in `api.py`**: Register static routes `GET /v1/memories/profile`, `GET /v1/memories/stats`, `GET /v1/memories/history`, `POST /v1/memories/evolve`, `POST /v1/memories/sweep`, `POST /v1/memories/graph/build` **BEFORE** `/v1/memories/{memory_id}` and `/v1/memories/{memory_id}/history` so FastAPI never mis-parses `"history"` / `"profile"` / `"stats"` as a `memory_id`.

### 7. Configuration & CLI-Only Admin Surface
- **Decision**:
  - Add `hy_memory_enable_graph: bool = False` (`HY_MEMORY_ENABLE_GRAPH`) and `hy_memory_language: str | None = None` (`HY_MEMORY_LANGUAGE`) to `Settings` (`config.py`), wired into `HyMemoryAdapter.build_config_dict(...)` (`"enable_graph"` and optional `"language"`).
  - Keep `personal-memory export`, `personal-memory import`, and `personal-memory build-entity-store` strictly in `cli.py` (never exposed over HTTP/MCP).
    - `export` writes full JSON envelope (`user_id`, `embedding_dims`, `embedding_model`, `count`, `by_layer`, `nodes`) to `--output <path>`.
    - `import` reads that JSON envelope, defaults `owner` from `--owner` or payload `user_id`, and calls `import_user_memories(..., require_empty=...)`.
    - `build-entity-store` runs `build_entity_store(user_id=owner, agent_id=domain, rebuild=rebuild)` for one or all active domains.

### 8. Transport Surface Summary
| Capability | REST Endpoint | MCP Tool | CLI Command | Auth / Precondition |
| --- | --- | --- | --- | --- |
| Unified Ingest (+ `extracted_facts`, `language`) | `POST /v1/memories/ingest` | `memory_save` | *(backfill/replay)* | `owner` + `write_domains` |
| Advanced Search (+ `layer`) | `POST /v1/memories/search` | `memory_search` | `personal-memory search` | `owner` + `read_domains` |
| Unified List (SQLite / Engine Layer) | `GET /v1/memories` | `memory_list` | `personal-memory list` | `owner` + `read_domains` |
| Personal Profile (L0) | `GET /v1/memories/profile` | `memory_profile` | `personal-memory profile` | `owner` + `read_domains` |
| System 2 Evolve | `POST /v1/memories/evolve` | `memory_evolve` | `personal-memory evolve` | `owner` + `write_domains`, `ultra` (409) |
| Cross-Domain Sweep | `POST /v1/memories/sweep` | *(REST & CLI)* | `personal-memory sweep` | `owner` + `write_domains`, `ultra` (409) |
| Graph Backfill | `POST /v1/memories/graph/build` | *(REST & CLI)* | `personal-memory build-graph` | `owner` + `write_domains`, `enable_graph` (409) |
| Memory Stats | `GET /v1/memories/stats` | `memory_stats` | `personal-memory stats` | `owner` + `read_domains` |
| Global Recent History | `GET /v1/memories/history` | `memory_recent_history` | `personal-memory recent-history` | `owner` + `read_domains` |
| Single Memory History | `GET /v1/memories/{memory_id}/history` | `memory_history` | `personal-memory history <id>` | target `(owner, domain)` in `read_domains` |
| S3 Archive Text | `GET /v1/archives/text?uri=...` | `memory_get_archive` | *(existing `s3-get`)* | owned active record in `read_domains`, S3 (503) |
| Vector Export / Import | *(CLI-only)* | *(CLI-only)* | `personal-memory export` / `import` | local operator CLI |
| Entity Store Backfill | *(CLI-only)* | *(CLI-only)* | `personal-memory build-entity-store` | local operator CLI (`pro` & `ultra`) |

## Risks / Trade-offs

- **[`evolve` / `sweep` / `agentic` search latency and LLM token cost]** System 2 and agentic search invoke multi-step LLM calls. -> **Mitigation**: All opt-in / manually triggered (defaults stay `search_mode="default"`, `intention_limit=0`, zero background jobs); expose `max_batches` on `evolve`; serialize writes via `HyMemoryAdapter._write_lock` and offload to `asyncio.to_thread`.
- **[`add_extracted` does not accept `meta=`]** Unlike `add()`, `HyMemoryClient.add_extracted` takes `metadata=` only. -> **Mitigation**: `GovernanceStore` archives complete metadata (`source_type`, `source_ref`, `tags`, `raw_ref`, `ingest_mode="extracted"`) in `ingestion_records`, and `MemoryGateway` enriches search/list results from `memory_links` -> `ingestion_records`.
- **[`GET /v1/memories/history` vs `/v1/memories/{memory_id}/history` route collision]** Registering parameterized routes first would capture `"history"` as a `memory_id`. -> **Mitigation**: Explicitly register all static `/v1/memories/*` paths before parameterized `/v1/memories/{memory_id}*` paths and verify with FastAPI route tests.
- **[Lazy S3 wiring when S3 is unconfigured]** Deployments without MinIO env vars must still start cleanly. -> **Mitigation**: Construct `S3ArchiveClient` in FastAPI lifespan only when `settings.s3_configured` is `True`; pass `s3_archive=None` otherwise and return HTTP 503 only on archive requests.

## Migration Plan

- **Upgrade**: Pull code, optionally set `HY_MEMORY_ENABLE_GRAPH=false`, `HY_MEMORY_LANGUAGE=zh-Hans`, or `HY_MEMORY_MODE=ultra` in `.env`, and restart service. SQLite expression indexes are created idempotently on startup (`CREATE INDEX IF NOT EXISTS`) with zero data loss or schema breakage.
- **Backup / Rollback**: Operators can snapshot vectors losslessly via `personal-memory export --owner <owner> --output backup.json` before upgrades and revert container image without touching v1 tables.
