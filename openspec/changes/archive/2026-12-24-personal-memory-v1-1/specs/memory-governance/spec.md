# Spec Delta

## ADDED Requirements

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
