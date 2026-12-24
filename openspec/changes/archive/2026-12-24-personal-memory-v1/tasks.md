# Tasks

## 1. Project Scaffold & Hy-Memory Smoke Verification

- [x] 1.1 Initialize Python 3.12 (`uv`) project structure (`pyproject.toml`, `src/personal_memory/`, `tests/`, `config/tokens.example.yaml`) with FastAPI, `hy-memory`, MCP SDK, SQLite/Pydantic, `httpx`, `typer`, `pytest`, and `ruff`, and verify `uv sync --group dev` resolves cleanly.
- [x] 1.2 Implement `config.py` (`.env` + `tokens.yaml` settings loader with `${ENV_VAR}` interpolation and validated defaults for Magpie `zhipu/embedding-3` at 2048 dims and `deepseek-flash`), and verify unit tests cover valid loading, missing secrets, and policy parsing.
- [x] 1.3 Implement `engine.py` (`MemoryEngine` protocol, `HyMemoryAdapter` wrapping `HyMemoryClient(mode="pro")` with `hy_user_id=owner` / `hy_agent_id=domain` and `asyncio.to_thread` serialization, plus `FakeMemoryEngine` for offline tests), and verify unit tests pass against `FakeMemoryEngine` plus a live opt-in smoke test against `magpie.gaficat.cn` confirms real `add`/`search`/`delete` return structures.

## 2. Governance Layer (Auth, Routing, Archive, Audit & Replay)

- [x] 2.1 Implement `db.py` (SQLite WAL mode schema and repositories for `ingestion_records` with unique `(owner, source_type, source_ref)`, `memory_links`, and `audit_logs`), and verify unit tests cover schema init, upsert idempotency, cascade link lookups, and audit writes.
- [x] 2.2 Implement `auth.py` (constant-time Bearer Token verification and `TokenPolicy` enforcement for `owners`, `read_domains`, `write_domains`, and optional `memos_creator` binding), and verify unit tests confirm cross-owner reads, cross-domain reads, and read-on-write-only tokens are rejected.
- [x] 2.3 Implement `router.py` (pluggable `DomainRouter` interface and `DefaultSourceRouter` mapping `memos -> thought` and `anker_voice -> voice` while preserving tags and permitting authorized explicit domain overrides), and verify unit tests cover default mapping, tag preservation, and override behavior.
- [x] 2.4 Implement `service.py` (`MemoryGateway` orchestrating ingest idempotency via `content_hash`, source update replacement, cascade delete by `(owner, source_type, source_ref)`, individual `memory_id` update/delete scoped to caller policy, search with audit logging, and `replay` from active `ingestion_records`), and verify unit tests pass for all governance scenarios.

## 3. Voice Ingestion & Normalization (`anker_voice`)

- [x] 3.1 Implement `voice.py` (Pydantic schema for `solo_memo` / `dialogue` / `meeting` payloads with required `source_ref`, `recorded_at`, `title`, `summary`, optional `participants`, `my_points`, `other_points`, `decisions_and_todos`, `key_quotes`, `tags`, `raw_ref`, plus speaker-attributed text normalizer), and verify unit tests confirm invalid `recording_kind`/missing `recorded_at` fail validation and `dialogue`/`meeting` outputs clearly separate owner vs. other viewpoints while retaining `raw_ref`.

## 4. Memos 26.x Multi-Tenant Ingestion

- [x] 4.1 Implement `memos_client.py` targeting verified Memos `26.11.3` REST endpoints (`GET /api/auth/me` and paginated `GET /api/memos?pageSize=...&pageToken=...`) with strict `creator == authenticated user.name` and `state == "NORMAL"` filtering, and verify unit tests with mocked HTTP responses confirm partner/other-creator `PROTECTED`/`PUBLIC` memos are skipped and pagination runs idempotently.
- [x] 4.2 Implement the Memos webhook handler (`POST /v1/webhooks/memos`) supporting per-user token auth (Bearer header + query fallback for Memos UI), optional Standard Webhooks signature verification, strict `memo.creator == token.memos_creator` enforcement, idempotent create/update ingestion, and cascade delete on delete/archive events, and verify unit tests cover valid sync, creator mismatch 403, and archive/delete cascade.

## 5. HTTP REST API, Remote MCP Server & CLI

- [x] 5.1 Implement `api.py` (FastAPI app exposing `/health`, `/v1/memories/ingest`, `/v1/memories/search`, `/v1/memories`, `PATCH/DELETE /v1/memories/{memory_id}`, `DELETE /v1/sources/{source_type}/{source_ref:path}`, and `/v1/webhooks/memos`), and verify FastAPI `TestClient` tests cover 401/403/422 errors, ingest/search round-trips, voice payloads, and individual/source deletes.
- [x] 5.2 Implement `mcp_server.py` (Streamable HTTP MCP mounted at `/mcp` reusing Bearer Token `TokenPolicy` enforcement and exposing `memory_save`, `memory_search`, `memory_list`, `memory_update`, `memory_delete`, and `memory_delete_by_source`), and verify integration tests exercise MCP tool calls including policy denials and voice `raw_ref` preservation.
- [x] 5.3 Implement `cli.py` (`memos-backfill`, `replay`, `search`, `list`, `update`, `delete` commands), and verify CLI tests cover argument parsing, backfill summary counts, replay rebuild, and deletion flows.

## 6. Container Packaging, Documentation & End-to-End Verification

- [x] 6.1 Add `Dockerfile`, `docker-compose.yml` (single `./data:/app/data` and `./config/tokens.yaml` mounts + Traefik HTTPS labels template), and `README.md` documenting local run, LXC + Traefik deployment, AGY Streamable HTTP MCP config, and embedding-swap replay procedure; verify `docker compose config` validates cleanly.
- [x] 6.2 Write `docs/live-testing-handbook.md` providing step-by-step user-run live verification playbooks for both **Memos `26.11.3`** (backfill, per-user webhook setup for inner-network & Traefik HTTPS, create/update/archive/delete verification, expected outputs & troubleshooting) and **Anker 录音豆 (`anker_voice`)** (AGY + `lark-cli` analysis prompt & sample JSON payloads for `solo_memo`/`dialogue`/`meeting`, MCP `memory_save`/`memory_search` checks confirming speaker separation and `raw_ref` traceability, plus correction/delete/replay commands); verify all documented commands, endpoints, and JSON schemas match the implemented CLI/API/MCP contracts.
- [x] 6.3 Run full quality gate (`uv run ruff check .` and `uv run pytest`) and execute live end-to-end verification against `magpie.gaficat.cn` and `memos.gaficat.cn` backfill (importing existing `users/scarleast` memos, verifying semantic recall via REST + MCP, and verifying `replay` rebuilds cleanly from SQLite; live Memos webhook and live Anker voice tests remain deferred to user execution via `docs/live-testing-handbook.md`).
