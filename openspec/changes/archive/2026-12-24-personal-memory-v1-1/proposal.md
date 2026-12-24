# Proposal: Personal Memory Service v1.1

## Why

Personal Memory Service v1 established multi-tenant memory ingestion, semantic search, Memos/Anker voice pipelines, and local CLI S3 archival, while leaving high-value `hy-memory==2.0.17` personal-cognition capabilities (L0 personal profile, manual System 2 evolution/sweeping, advanced search controls, engine-layer listing with evolution chains, global/per-memory history, pre-extracted fact ingestion, backup export/import, entity-store/graph backfills, and configurable language) unexposed and limiting S3 provenance reads to hosts holding MinIO credentials. Exposing these capabilities cleanly—strictly on explicit manual trigger with zero background LLM jobs and full `TokenPolicy` enforcement—unlocks richer remote AI recall, cross-host provenance inspection, and zero-LLM backup/migration workflows while deferring `working`/`coding` scene routing to v1.2.

## What Changes

- **Personal Profile (Read)**: Expose L0 personal profile and basic-info retrieval (`get_user_profile` + `get_user_basic_info`, zero LLM/embedding cost) via `GET /v1/memories/profile`, MCP `memory_profile`, and CLI `personal-memory profile`.
- **Manual Cognition Evolution & Maintenance (Write)**: Expose explicit, manually triggered System 2 `evolve` and `sweep` via `POST /v1/memories/evolve`, `POST /v1/memories/sweep`, MCP `memory_evolve`, and CLI `personal-memory evolve` / `sweep`, enforcing `write_domains` and returning HTTP `409 Conflict` outside `HY_MEMORY_MODE=ultra` (zero background jobs).
- **Configurable Graph Toggle & Manual Backfill**: Add `HY_MEMORY_ENABLE_GRAPH` (default `false`) to `Settings` wired into `HyMemoryAdapter`, plus manual Kuzu graph backfill via `POST /v1/memories/graph/build` and CLI `personal-memory build-graph` (`409 Conflict` when disabled).
- **Observability, Per-Memory History & Global Recent History (Read)**: Expose policy-scoped `GET /v1/memories/stats`, `GET /v1/memories/history` (global recent history via `get_recent_history`), and `GET /v1/memories/{memory_id}/history` across REST, MCP (`memory_stats`, `memory_recent_history`, `memory_history`), and CLI (`stats`, `recent-history`, `history <memory_id>`).
- **Ownership-Verified Cross-Host S3 Archive Text Retrieval (Read)**: Expose `GET /v1/archives/text?uri=<s3_uri_or_key>` and MCP `memory_get_archive`, strictly verifying that the canonicalized S3 URI/key belongs to an active `ingestion_record` within the caller's authorized `owners` and `read_domains` before touching S3 (`403` on unowned/foreign bucket, `503` when S3 unconfigured).
- **Advanced Search Parameters & Layer Metadata**: Extend REST/MCP/CLI `search` with backward-compatible optional parameters (`search_mode="default"|"agentic"`, `intention_limit=0`, `created_after`, `layers`, `queries`, `rerank=True`) and expose `layer` on returned `SearchResultItem` and `MemoryRecordItem`.
- **Unified Engine-Layer List (Decision A)**: Extend `GET /v1/memories`, MCP `memory_list`, and CLI `list` with optional `layers`, `statuses`, and `with_evolution=False`; omit all three to keep 100% v1 SQLite listing, or supply any to query `HyMemoryClient.list_memories` scoped to `(owner, allowed_domains)` with provenance enrichment.
- **Language Control & Unified Pre-Extracted Write (Decision 1)**: Add `HY_MEMORY_LANGUAGE` (optional) in `Settings` + per-call `language` override on ingest/evolve/sweep; add optional `extracted_facts: list[str]` to `IngestionInput`, `POST /v1/memories/ingest`, and MCP `memory_save` (mutually exclusive with `text`/`voice_payload`) calling `add_extracted` while preserving `content_hash` idempotency, `memory_links`, and `replay` via `ingest_mode="extracted"`.
- **CLI-Only Admin & Backup Commands**: Add `personal-memory export`, `personal-memory import`, and `personal-memory build-entity-store` (local CLI only, zero HTTP/MCP attack surface).
- **Explicit Deferral**: `scene="working"|"coding"` passthrough is intentionally excluded from v1.1 (deferred to v1.2) because pure text falls back to `chat` in `hy-memory==2.0.17`.

## Capabilities

### New Capabilities

- `memory-cognition`: Policy-governed L0 personal profile retrieval, manually triggered System 2 evolution (`evolve`) and sweeping (`sweep`), and configurable knowledge-graph toggle (`HY_MEMORY_ENABLE_GRAPH`) with manual graph backfill (`build-graph`).
- `memory-observability`: Policy-scoped memory statistics aggregation (`stats`), global recent operation history (`recent-history`), and per-memory change history inspection (`history`) across REST, Streamable HTTP MCP, and CLI.
- `archive-retrieval`: Ownership-verified cross-host retrieval of archived S3/MinIO text provenance documents over REST and MCP, preventing arbitrary bucket key reads outside the caller's authorized `owner` and `read_domains`.

### Modified Capabilities

- `memory-governance`: Add pre-extracted fact ingestion (`extracted_facts` / `ingest_mode="extracted"`) with full archive idempotency, cascade delete, and replay fidelity, plus configurable `HY_MEMORY_LANGUAGE` and per-call `language` propagation.
- `memory-interfaces`: Extend REST, Streamable HTTP MCP, and CLI with advanced `search` parameters and `layer` metadata, unified `extracted_facts` writes, unified engine-layer `list` filtering (`layers`, `statuses`, `with_evolution`), v1.1 cognition/observability/archive endpoints & tools, and CLI-only `export`, `import`, and `build-entity-store` commands.

## Impact

- **Core (`src/personal_memory/`)**: `config.py` (`HY_MEMORY_ENABLE_GRAPH`, `HY_MEMORY_LANGUAGE`), `db.py` (S3 URI ownership lookup indexes, domain/source counts), `engine.py` (`MemoryEngine`, `HyMemoryAdapter`, `FakeMemoryEngine` extended with `add_extracted`, advanced `search`, engine `list_memories`, `get_user_profile`, `get_user_basic_info`, `evolve`, `sweep`, `memory_stats`, `history`, `get_recent_history`, `build_memory_graph`, `build_entity_store`, `export_user_memories`, `import_user_memories`), `service.py` (`MemoryGateway` methods, `PreconditionError` / `ServiceUnavailableError`, `ingest_mode="extracted"` archive/replay).
- **Interfaces (`src/personal_memory/`)**: `api.py` (7 new REST endpoints + extended `ingest`/`search`/`list`), `mcp_server.py` (6 new MCP tools: `memory_profile`, `memory_evolve`, `memory_stats`, `memory_history`, `memory_recent_history`, `memory_get_archive` + extended `memory_save`/`memory_search`/`memory_list`), `cli.py` (10 new commands: `profile`, `evolve`, `sweep`, `stats`, `history`, `recent-history`, `build-graph`, `export`, `import`, `build-entity-store` + extended `search`/`list`).
- **Tests & Docs (`tests/`, `README.md`, `.env.example`, `docs/live-testing-handbook.md`, `.agents/skills/sync-anker-voice/SKILL.md`)**: Comprehensive offline unit/integration tests and aligned operator/skill documentation.
