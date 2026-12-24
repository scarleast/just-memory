# memory-governance Specification

## Purpose

Enforces multi-tenant owner and domain isolation, token-scoped read/write allowlists, durable source archiving, idempotent updates, cascade deletion, and full index replay across all ingested personal and shared memories.

## Requirements

### Requirement: Multi-tenant owner and domain isolation
The system SHALL partition every stored memory by both `owner` (for example `user:scarleast`, `user:partner`, or `space:<id>`) and `domain` (for example `thought`, `voice`, `health`, `finance`, `emotion_private`, or `emotion_shared`), and SHALL prevent any search or listing query from returning memories belonging to an `owner` or `domain` outside the caller's authorized scope.

#### Scenario: Isolation between distinct owners
- **WHEN** memories exist under `owner = "user:a"` and `owner = "user:b"` in the same domain `thought`
- **THEN** a search authorized for `owner = "user:a"` returns only memories belonging to `user:a` and never returns any memory from `user:b`

#### Scenario: Multi-domain search within an authorized owner
- **WHEN** a caller authorized to read domains `["thought", "voice"]` under `owner = "user:a"` searches across both domains
- **THEN** the system returns matching memories from `thought` and `voice` under `user:a` and excludes memories from any unauthorized domain

### Requirement: Token-based read and write allowlists
The system SHALL authenticate every external write, read, update, and delete request with a Bearer Token bound server-side to an explicit policy specifying allowed `owners`, `read_domains`, and `write_domains`. The system SHALL reject any request attempting to access an `owner` or `domain` not permitted by its token policy, even if the caller explicitly supplies a different `owner` or `domain` in the request payload.

#### Scenario: Rejecting unauthorized cross-domain read
- **WHEN** a caller holding a token restricted to `read_domains = ["emotion_shared"]` under `owner = "space:couple_1"` requests a search targeting `owner = "user:a"` or `domain = "thought"`
- **THEN** the system rejects the request with HTTP 403 Forbidden and returns no memory content

#### Scenario: Rejecting read on a write-only sync token
- **WHEN** a caller holding a write-only sync token (`read_domains = []`, `write_domains = ["thought"]`) attempts to invoke a search or list endpoint
- **THEN** the system rejects the request with HTTP 403 Forbidden

### Requirement: Pluggable domain routing with default source mapping
The system SHALL resolve the target `domain` for each ingested item through a routing step. When no explicit `domain` is supplied by the caller (and no custom routing rule overrides it), the system SHALL assign a deterministic default domain based on `source_type` (`memos` -> `thought`, `anker_voice` -> `voice`) while preserving original tags in metadata.

#### Scenario: Default routing for Memos ingestion
- **WHEN** a Memos item is ingested without an explicit `domain` override
- **THEN** the system routes it to domain `thought` and retains the original Memos tags in stored metadata

#### Scenario: Explicit domain override allowed by policy
- **WHEN** an authorized caller ingests an item with explicit `domain = "work"` that is permitted by its token's `write_domains`
- **THEN** the system stores the memory under domain `work`

### Requirement: Durable ingestion archive and source-level idempotency
The system SHALL persist every accepted ingestion payload (including raw input content/JSON, `owner`, `domain`, `source_type`, `source_ref`, `content_hash`, timestamps, tags, and resulting memory IDs) in a durable archive keyed uniquely by `(owner, source_type, source_ref)`. Repeated ingestion with an unchanged `content_hash` SHALL be a no-op; ingestion with a changed `content_hash` SHALL replace previously derived memories for that source key before writing the updated ones.

#### Scenario: Idempotent re-ingestion with identical content
- **WHEN** an item with the same `(owner, source_type, source_ref)` and identical `content_hash` is ingested again
- **THEN** the system skips re-extraction, leaves existing memories untouched, and reports status `unchanged`

#### Scenario: Source update replaces stale derived memories
- **WHEN** an item with an existing `(owner, source_type, source_ref)` is ingested with a different `content_hash`
- **THEN** the system deletes the previously linked memories for that source key, extracts and stores memories from the new content, updates the archive record, and reports status `updated`

### Requirement: Cascade deletion by source reference and individual correction
The system SHALL allow authorized callers to delete all memories derived from a specific `(owner, source_type, source_ref)` as well as update or delete an individual memory by its `memory_id`, strictly scoped to the caller's permitted `owner` and `write_domains`.

#### Scenario: Cascade deletion by source reference
- **WHEN** an authorized caller deletes source `(owner="user:a", source_type="memos", source_ref="memos/abc123")`
- **THEN** all linked memories in the memory engine are removed and the archive record is marked deleted without affecting any other owner or source

#### Scenario: Rejecting cross-owner memory deletion
- **WHEN** a caller authorized only for `user:a` requests deletion of a `memory_id` owned by `user:b`
- **THEN** the system rejects the request with HTTP 403 or HTTP 404 and leaves `user:b`'s memory intact

### Requirement: Full index replay and rebuild from archive
The system SHALL provide a replay operation that rebuilds memories in the underlying memory engine from active records in the durable ingestion archive (optionally filtered by `owner` or `source_type`), enabling embedding model swaps, routing rule changes, or engine upgrades without re-fetching external sources.

#### Scenario: Rebuilding index after embedding model or routing change
- **WHEN** an operator runs replay for `owner = "user:a"` after changing the configured embedding model or domain routing rules
- **THEN** the system clears existing engine memories for the targeted scope, re-processes all non-deleted archived records for `user:a`, refreshes linked `memory_ids`, and reports processed, succeeded, and failed counts

### Requirement: Write and recall audit logging
The system SHALL record an audit entry for every ingestion and search operation containing timestamp, caller token identifier, `owner`, `domain`(s), operation type, source reference or query metadata, and affected or returned memory IDs.

#### Scenario: Auditing a memory search
- **WHEN** a caller performs a memory search
- **THEN** the system persists an audit log entry recording the caller identity, target `owner`, queried `domains`, and returned `memory_id` list

### Requirement: Pre-extracted fact ingestion with archive idempotency and replay
The system SHALL support ingesting pre-extracted facts (`extracted_facts: list[str]`) mutually exclusive with raw `text` or structured `anker_voice` payloads, bypassing LLM fact extraction while still enforcing `TokenPolicy` write checks, `content_hash` idempotency, `memory_links` cascade deletion, and durable archiving with `ingest_mode = "extracted"` so `replay` re-ingests those records via the pre-extracted path.

#### Scenario: Idempotent pre-extracted fact ingestion
- **WHEN** an authorized caller ingests `extracted_facts = ["偏好深烘咖啡", "计划周六慢跑"]` under `(owner="user:a", source_type="agent", source_ref="agent/1")` twice with identical inputs
- **THEN** the first call bypasses LLM extraction, archives `ingest_mode = "extracted"` with the facts, links resulting memory IDs, and returns `created`; the second call returns `unchanged` without re-writing

#### Scenario: Conflicting or empty ingestion content rejected
- **WHEN** a caller submits both `extracted_facts` and `text` (or `voice_payload`), or provides neither
- **THEN** the system rejects the request with HTTP 422 Unprocessable Entity (or a structured MCP validation error) without persisting any data

#### Scenario: Replay preserves pre-extracted ingestion mode
- **WHEN** an operator runs `replay` over active archived records that include an `ingest_mode = "extracted"` record
- **THEN** the system rebuilds that record using the pre-extracted fact write path rather than raw-text LLM extraction and refreshes its linked `memory_ids`

### Requirement: Configurable extraction and cognition language
The system SHALL support an optional default language setting (`HY_MEMORY_LANGUAGE`, e.g., `zh-Hans`) and optional per-call `language` overrides on ingest, `evolve`, and `sweep`, forwarding the effective language to the memory engine while keeping auto-detection when neither is specified.

#### Scenario: Per-call language overrides default configuration
- **WHEN** `HY_MEMORY_LANGUAGE` is unset or set to `en`, and an authorized caller supplies `language = "zh-Hans"` on ingest or `evolve`
- **THEN** the system forwards `language = "zh-Hans"` to the memory engine for that operation
