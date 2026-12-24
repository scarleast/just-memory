# Spec Delta

## Purpose

Exposes authenticated HTTP REST endpoints, a remote Streamable HTTP MCP server for AI clients such as AGY, and local operational CLI commands for saving, searching, inspecting, correcting, backfilling, and replaying personal memories.

## ADDED Requirements

### Requirement: Authenticated HTTP REST API
The system SHALL expose an unauthenticated `GET /health` check and Bearer-Token-authenticated REST endpoints under `/v1/`: `POST /v1/memories/ingest`, `POST /v1/memories/search`, `GET /v1/memories`, `PATCH /v1/memories/{memory_id}`, `DELETE /v1/memories/{memory_id}`, and `DELETE /v1/sources/{source_type}/{source_ref:path}`. All protected endpoints SHALL enforce caller token policies.

#### Scenario: Unauthenticated request to protected endpoint
- **WHEN** a client calls `POST /v1/memories/search` without a valid Bearer Token
- **THEN** the system responds with HTTP 401 Unauthorized

#### Scenario: Successful ingest and semantic search round-trip
- **WHEN** an authenticated client ingests a memory under `owner = "user:scarleast"`, `domain = "thought"` and subsequently calls `POST /v1/memories/search` with a semantically related query
- **THEN** the search response returns HTTP 200 with ranked matching memories including `memory_id`, `content`, `domain`, `score`, and `source_ref` metadata

#### Scenario: Correcting an inaccurate extracted memory
- **WHEN** an authenticated client calls `PATCH /v1/memories/{memory_id}` with corrected text for a memory within its `write_domains`
- **THEN** the system updates the memory content and returns the updated memory representation

### Requirement: Remote Streamable HTTP MCP server
The system SHALL expose a Streamable HTTP MCP endpoint at `/mcp` protected by the same Bearer Token authentication and owner/domain allowlist policies as the REST API, suitable for reverse-proxying over HTTPS. The MCP server SHALL provide tools for `memory_save`, `memory_search`, `memory_list`, `memory_update`, `memory_delete`, and `memory_delete_by_source`.

#### Scenario: AGY searches personal memory via remote MCP
- **WHEN** an MCP client connects to `/mcp` with a valid Bearer Token and invokes `memory_search` with a query and optional `domains` filter
- **THEN** the MCP server enforces the token's `read_domains` policy and returns structured memory items with content, domain, timestamps, and `source_ref` pointers

#### Scenario: AGY saves an analyzed record via remote MCP
- **WHEN** an MCP client invokes `memory_save` with content (or structured voice payload), `source_type`, `source_ref`, and optional `domain` and `tags`
- **THEN** the MCP server routes the write through the governance layer and returns the ingestion status (`created`, `updated`, or `unchanged`) and linked memory IDs

#### Scenario: MCP tool call blocked by token policy
- **WHEN** an MCP client invokes `memory_delete` for a memory outside its token's `write_domains`
- **THEN** the MCP server returns a clear authorization error without modifying stored data

### Requirement: Operational CLI commands
The system SHALL provide a local CLI entrypoint supporting administrative and inspection operations without requiring a web UI:
- `memos-backfill` (run one-time historical import for a configured Memos user)
- `replay` (rebuild engine memories from archived ingestion records)
- `search` and `list` (inspect stored memories and source records from the terminal)
- `delete` and `update` (correct or remove individual memories or source records)

#### Scenario: Operator inspects and deletes a memory via CLI
- **WHEN** an operator runs the CLI `list` command filtered by `owner` and `source_type`, then runs `delete` for a specific `memory_id`
- **THEN** the CLI displays matching memory metadata and removes the targeted memory cleanly
