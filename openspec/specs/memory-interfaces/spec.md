# memory-interfaces Specification

## Purpose

Exposes authenticated HTTP REST endpoints, a remote Streamable HTTP MCP server for AI clients such as AGY, and local operational CLI commands for saving, searching, inspecting, correcting, backfilling, and replaying personal memories.

## Requirements

### Requirement: Authenticated HTTP REST API
The system SHALL expose unauthenticated `GET /health` and Bearer-Token-authenticated `/v1/` endpoints enforcing caller token policies: `/v1/memories/{ingest,search}`, `GET /v1/memories` (with optional engine-layer filtering), `PATCH/DELETE /v1/memories/{memory_id}`, `DELETE /v1/sources/{source_type}/{source_ref:path}`, `/v1/memories/{profile,stats,history,{memory_id}/history,evolve,sweep,graph/build}`, and `GET /v1/archives/text`.

#### Scenario: Unauthenticated request to protected endpoint
- **WHEN** a client calls `POST /v1/memories/search` without a valid Bearer Token
- **THEN** the system responds with HTTP 401 Unauthorized

#### Scenario: Successful ingest and semantic search round-trip
- **WHEN** an authenticated client ingests a memory under `owner = "user:scarleast"`, `domain = "thought"` and subsequently calls `POST /v1/memories/search` with a semantically related query
- **THEN** the search response returns HTTP 200 with ranked matching memories including `memory_id`, `content`, `domain`, `layer`, `score`, and `source_ref` metadata

#### Scenario: Correcting an inaccurate extracted memory
- **WHEN** an authenticated client calls `PATCH /v1/memories/{memory_id}` with corrected text for a memory within its `write_domains`
- **THEN** the system updates the memory content and returns the updated memory representation

#### Scenario: Advanced search parameters with backward-compatible defaults
- **WHEN** an authenticated client calls `POST /v1/memories/search` with optional `search_mode = "agentic"`, `intention_limit = 5`, `created_after = "2026-08-01T00:00:00+08:00"`, `layers = ["l2_fact", "l7_intention"]`, `queries = [...]`, or `rerank = false`
- **THEN** the system enforces owner and `read_domains` policies, converts `created_after` to epoch seconds, forwards the options to the engine, and returns matching items with `layer` populated

#### Scenario: Unified engine-layer listing via GET /v1/memories
- **WHEN** an authenticated client calls `GET /v1/memories` with any of `layers`, `statuses`, or `with_evolution = true`
- **THEN** the system queries the memory engine scoped strictly to the caller's authorized `owner` and `read_domains`, enriches linked items with `source_ref` and `raw_ref`, and returns `layer`, `status`, and optional `evolution` chain; when all three are omitted, v1 SQLite listing behavior is preserved

#### Scenario: Unified ingest accepts pre-extracted facts
- **WHEN** an authenticated client calls `POST /v1/memories/ingest` with `extracted_facts = ["事实一"]` (and no `text` or `voice_payload`)
- **THEN** the system writes via the pre-extracted path under `write_domains` enforcement and returns HTTP 200 with `status` and linked `memory_ids`

### Requirement: Remote Streamable HTTP MCP server
The system SHALL expose a Bearer-Token-authenticated Streamable HTTP MCP endpoint at `/mcp` enforcing caller owner/domain allowlists over HTTPS, providing tools for `memory_save`, `memory_search`, `memory_list`, `memory_update`, `memory_delete`, `memory_delete_by_source`, `memory_profile`, `memory_evolve`, `memory_stats`, `memory_history`, `memory_recent_history`, and `memory_get_archive`.

#### Scenario: AGY searches personal memory via remote MCP
- **WHEN** an MCP client connects to `/mcp` with a valid Bearer Token and invokes `memory_search` with a query and optional `domains`, `search_mode`, `intention_limit`, `created_after`, `layers`, `queries`, or `rerank` filters
- **THEN** the MCP server enforces the token's `read_domains` policy and returns structured memory items with content, domain, layer, timestamps, and `source_ref` pointers

#### Scenario: AGY saves an analyzed record via remote MCP
- **WHEN** an MCP client invokes `memory_save` with content (or structured voice payload), `source_type`, `source_ref`, and optional `domain`, `tags`, and `language`
- **THEN** the MCP server routes the write through the governance layer and returns the ingestion status (`created`, `updated`, or `unchanged`) and linked memory IDs

#### Scenario: AGY saves pre-extracted facts via remote MCP
- **WHEN** an MCP client invokes `memory_save` with `extracted_facts = ["事实一"]` (without `text` or `voice_payload`), `source_type`, and `source_ref`
- **THEN** the MCP server writes via the pre-extracted path under `write_domains` enforcement and returns ingestion status and linked memory IDs

#### Scenario: MCP tool call blocked by token policy
- **WHEN** an MCP client invokes `memory_delete` for a memory outside its token's `write_domains`
- **THEN** the MCP server returns a clear authorization error without modifying stored data

#### Scenario: AGY inspects engine-layer evolution or recent history via MCP
- **WHEN** an MCP client invokes `memory_list(layers=["l6_schema"], with_evolution=True)` or `memory_recent_history(limit=20)`
- **THEN** the MCP server enforces `read_domains` and returns structured engine-layer items or recent mutation entries without exposing unauthorized owners or domains

### Requirement: Operational CLI commands
The system SHALL provide a local CLI entrypoint supporting operational, cognition, observability, and local-only backup/admin commands without requiring a web UI: `memos-backfill`, `replay`, `search` (with advanced filters), `list` (with `layers`/`statuses`/`with_evolution`), `update`, `delete`, `profile`, `evolve`, `sweep`, `stats`, `history`, `recent-history`, `build-graph`, `s3-check`, `s3-upload-voice`, `s3-get`, and CLI-only `export`, `import`, and `build-entity-store`.

#### Scenario: Operator inspects and deletes a memory via CLI
- **WHEN** an operator runs the CLI `list` command filtered by `owner` and `source_type`, then runs `delete` for a specific `memory_id`
- **THEN** the CLI displays matching memory metadata and removes the targeted memory cleanly

#### Scenario: Operator exports and restores memories with vectors via CLI
- **WHEN** an operator runs `personal-memory export --owner user:scarleast --output backup.json --json` and later restores with `personal-memory import --input backup.json --owner user:scarleast --json`
- **THEN** the CLI exports all user memory nodes including embeddings without LLM calls and restores them cleanly into the vector store, keeping backup/restore strictly off HTTP and MCP surfaces

#### Scenario: Operator backfills entity store via CLI
- **WHEN** an operator runs `personal-memory build-entity-store --owner user:scarleast --domain thought --json`
- **THEN** the CLI indexes entities from existing facts in either `pro` or `ultra` mode and prints scanned and indexed counts

### Requirement: Self-describing integration guide endpoints
The system SHALL expose unauthenticated, zero-secret discovery and integration guide endpoints at `GET /` (JSON discovery card), `GET /guide` (Markdown by default, or JSON on `?format=json` / JSON `Accept` negotiation), and `GET /llms.txt` (Markdown guide for AI agents). Guides SHALL render external URLs from reverse-proxy headers (`X-Forwarded-Proto`, `X-Forwarded-Host`, `Host`), dynamically introspect all mounted MCP tools, and never expose secrets, token configs, or stored memories.

#### Scenario: Discovery card at root endpoint
- **WHEN** an unauthenticated client calls `GET /`
- **THEN** the system responds with HTTP 200 JSON containing `service`, `version`, `endpoints` (`guide`, `llms_txt`, `docs`, `redoc`, `openapi`, `health`, `mcp`), and an authentication summary

#### Scenario: Markdown and JSON format negotiation at GET /guide and GET /llms.txt
- **WHEN** an unauthenticated client calls `GET /guide` or `GET /llms.txt` without a JSON override
- **THEN** the system returns HTTP 200 with `text/markdown; charset=utf-8` containing MCP, REST, webhook, and status-code integration instructions; when calling `GET /guide?format=json` or passing `Accept: application/json` (without `text/html` or `text/markdown`), the system returns HTTP 200 structured `application/json`

#### Scenario: Reverse-proxy forwarded headers shape rendered URLs
- **WHEN** a client requests `GET /guide` or `GET /guide?format=json` with `X-Forwarded-Proto: https` and `X-Forwarded-Host: memory.gaficat.cn`
- **THEN** the rendered MCP, REST, docs, and webhook URLs use `https://memory.gaficat.cn` with no trailing slash mismatch

#### Scenario: Dynamic introspection of all mounted MCP tools
- **WHEN** a client fetches `GET /guide` (Markdown) or `GET /guide?format=json` on an app with MCP mounted
- **THEN** every currently registered MCP tool (all 12 tools) appears dynamically with its name, description, and input parameter metadata without hardcoding a stale list

#### Scenario: Zero secret or user data leakage
- **WHEN** a server has real Bearer tokens, `.env` keys, and stored user memories loaded, and an unauthenticated client calls `GET /`, `GET /guide`, `GET /guide?format=json`, or `GET /llms.txt`
- **THEN** no token secret, `.env` value, `tokens.yaml` entry, or stored memory content appears anywhere in any response, and all auth examples use placeholders such as `<YOUR_TOKEN>`
