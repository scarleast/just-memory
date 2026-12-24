# memory-observability Specification

## Purpose

Provides policy-scoped memory statistics aggregation, global recent operation history, and per-memory change history inspection across REST, Streamable HTTP MCP, and CLI without exposing memory content outside the caller's authorized tenant scope.

## Requirements

### Requirement: Policy-scoped memory statistics aggregation
The system SHALL expose aggregate memory statistics via REST (`GET /v1/memories/stats`), MCP (`memory_stats`), and CLI (`personal-memory stats`), returning total counts, scene breakdowns, latest timestamps, and per-domain/per-source-type governance counts scoped strictly to the caller's authorized `owner` and `read_domains`. Write-only tokens (`read_domains = []`) and cross-owner requests SHALL be rejected with HTTP 403 Forbidden.

#### Scenario: Authorized caller inspects memory statistics
- **WHEN** a caller authorized to read `domains = ["thought", "voice"]` under `owner = "user:scarleast"` invokes `GET /v1/memories/stats` or MCP `memory_stats`
- **THEN** the system returns aggregate counts and timestamps scoped to `user:scarleast` and includes governance breakdowns only for `thought` and `voice`, excluding unauthorized domains and other owners

#### Scenario: Write-only token rejected on statistics endpoint
- **WHEN** a caller holding a write-only token (`read_domains = []`) invokes `GET /v1/memories/stats`
- **THEN** the system rejects the request with HTTP 403 Forbidden

### Requirement: Policy-scoped global recent history
The system SHALL expose reverse-chronological recent memory mutation history via REST (`GET /v1/memories/history`), MCP (`memory_recent_history`), and CLI (`personal-memory recent-history`), filtered strictly to the caller's authorized `owner` and `read_domains` (or an authorized `domains` subset). Write-only tokens and cross-owner or unauthorized-domain requests SHALL be rejected with HTTP 403 Forbidden.

#### Scenario: Authorized caller retrieves recent history across allowed domains
- **WHEN** a caller authorized for `(owner="user:scarleast", read_domains=["thought", "voice"])` invokes `GET /v1/memories/history?limit=20` or MCP `memory_recent_history`
- **THEN** the system returns HTTP 200 with up to 20 recent mutation events scoped strictly to `user:scarleast` and domains `["thought", "voice"]`

#### Scenario: Write-only or unauthorized-domain recent history rejected
- **WHEN** a caller with a write-only token or a token lacking `finance` requests `GET /v1/memories/history?domain=finance`
- **THEN** the system rejects the request with HTTP 403 Forbidden and returns no history entries

### Requirement: Policy-scoped per-memory change history
The system SHALL expose chronological mutation history for a single `memory_id` via REST (`GET /v1/memories/{memory_id}/history`), MCP (`memory_history`), and CLI (`personal-memory history <memory_id>`). Before returning history entries, the system SHALL verify that the target memory belongs to an `owner` and `domain` permitted by the caller's `read_domains`, rejecting unauthorized targets with HTTP 403 Forbidden and unknown IDs with HTTP 404 Not Found.

#### Scenario: Authorized caller retrieves memory change history
- **WHEN** a caller authorized to read the memory's `(owner, domain)` requests `GET /v1/memories/{memory_id}/history` or MCP `memory_history`
- **THEN** the system returns HTTP 200 with the chronological list of recorded mutation events (`event`, `old_memory`, `new_memory`, `created_at`) for that memory

#### Scenario: Cross-owner or unauthorized-domain history request rejected
- **WHEN** a caller authorized only for `owner = "user:a"` requests history for a `memory_id` belonging to `owner = "user:b"` or an unauthorized domain
- **THEN** the system rejects the request with HTTP 403 Forbidden and returns no history entries

#### Scenario: Missing memory ID returns not found
- **WHEN** an authorized caller requests history for a `memory_id` that does not exist
- **THEN** the system responds with HTTP 404 Not Found (or a structured MCP not-found error)
