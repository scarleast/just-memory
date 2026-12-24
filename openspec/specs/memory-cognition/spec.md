# memory-cognition Specification

## Purpose

Exposes opt-in personal profile reads, manually triggered System 2 cognition evolution and sweeping, and configurable knowledge-graph backfilling under strict caller token policies with zero background LLM jobs.

## Requirements

### Requirement: Policy-scoped personal profile retrieval
The system SHALL expose personal profile and basic-info retrieval over REST (`GET /v1/memories/profile`), MCP (`memory_profile`), and CLI (`personal-memory profile`) without invoking LLM or embedding calls. Requests SHALL be restricted to the caller's authorized `owner` and SHALL reject write-only tokens (`read_domains = []`) with HTTP 403 Forbidden (or an MCP authorization error).

#### Scenario: Authorized client reads personal profile
- **WHEN** a caller authorized to read `owner = "user:scarleast"` invokes `GET /v1/memories/profile` or MCP `memory_profile`
- **THEN** the system returns the owner's assembled L0 profile (or `null` when none exists yet) and L0 basic-info items scoped strictly to `user:scarleast`

#### Scenario: Cross-owner or write-only profile read rejected
- **WHEN** a caller requests a profile for an unauthorized `owner` or authenticates with a write-only token (`read_domains = []`)
- **THEN** the system rejects the request with HTTP 403 Forbidden and returns no profile content

### Requirement: Manually triggered cognitive evolution and sweeping
The system SHALL expose manually triggered System 2 evolution (`POST /v1/memories/evolve`, MCP `memory_evolve`, CLI `evolve`) and sweeping (`POST /v1/memories/sweep`, CLI `sweep`) gated by write permission on the targeted `owner` and `domain`(s), with optional `language` and no automatic background jobs. Outside `ultra` mode, requests SHALL return HTTP 409 Conflict (or an MCP precondition error).

#### Scenario: Evolution rejected when not running in ultra mode
- **WHEN** an authorized caller invokes `POST /v1/memories/evolve` or `POST /v1/memories/sweep` while the service runs in `pro` or `lite` mode
- **THEN** the system rejects the request with HTTP 409 Conflict explaining that `HY_MEMORY_MODE=ultra` is required and performs no partial mutation

#### Scenario: Authorized evolution in ultra mode with audit trail
- **WHEN** an authorized caller with write permission on `(owner="user:scarleast", domain="thought")` invokes `POST /v1/memories/evolve` while running in `ultra` mode
- **THEN** the system executes one synchronous System 2 evolution cycle for that owner and domain, records an audit log entry, and returns execution summary metrics

#### Scenario: Unauthorized write scope rejected on evolve or sweep
- **WHEN** a caller invokes `POST /v1/memories/evolve` or `POST /v1/memories/sweep` targeting an `owner` or `domain` outside its `write_domains`
- **THEN** the system rejects the request with HTTP 403 Forbidden without invoking the memory engine

### Requirement: Configurable knowledge-graph toggle and manual backfill
The system SHALL support a configuration toggle `HY_MEMORY_ENABLE_GRAPH` defaulting to `false` and SHALL expose manual graph backfilling via `POST /v1/memories/graph/build` and CLI `personal-memory build-graph`, gated by write permission on the targeted `owner` and optional `domain`. When graph storage is disabled, manual graph backfill SHALL fail cleanly with HTTP 409 Conflict stating that `HY_MEMORY_ENABLE_GRAPH=true` is required.

#### Scenario: Graph backfill rejected when graph is disabled
- **WHEN** an authorized caller invokes `POST /v1/memories/graph/build` while `HY_MEMORY_ENABLE_GRAPH` is `false`
- **THEN** the system responds with HTTP 409 Conflict stating that `HY_MEMORY_ENABLE_GRAPH=true` must be enabled

#### Scenario: Authorized graph backfill when graph is enabled
- **WHEN** an authorized caller invokes `POST /v1/memories/graph/build` for an authorized `owner` and optional `domain` while `HY_MEMORY_ENABLE_GRAPH` is `true`
- **THEN** the system projects existing facts into the knowledge graph, records an audit entry, and returns scanned, node, tag, and edge counts
