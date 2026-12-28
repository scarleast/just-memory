## MODIFIED Requirements

### Requirement: Operational CLI commands
The system SHALL provide a local CLI entrypoint supporting operational, cognition, observability, sync, and local-only backup/admin commands without requiring a web UI: `memos-backfill`, `affine-sync`, `replay`, `search` (with advanced filters), `list` (with `layers`/`statuses`/`with_evolution`), `update`, `delete`, `profile`, `evolve`, `sweep`, `stats`, `history`, `recent-history`, `build-graph`, `s3-check`, `s3-upload-voice`, `s3-get`, and CLI-only `export`, `import`, and `build-entity-store`.

#### Scenario: Operator inspects and deletes a memory via CLI
- **WHEN** an operator runs the CLI `list` command filtered by `owner` and `source_type`, then runs `delete` for a specific `memory_id`
- **THEN** the CLI displays matching memory metadata and removes the targeted memory cleanly

#### Scenario: Operator runs incremental AFFiNE sync via CLI
- **WHEN** an operator runs `personal-memory affine-sync --owner user:scarleast --json`
- **THEN** the CLI enumerates eligible AFFiNE workspace documents, skips unchanged and `anker_voice`-marked documents, ingests updated notes into `domain = "notes"`, and prints a JSON summary of processed counts

#### Scenario: Operator exports and restores memories with vectors via CLI
- **WHEN** an operator runs `personal-memory export --owner user:scarleast --output backup.json --json` and later restores with `personal-memory import --input backup.json --owner user:scarleast --json`
- **THEN** the CLI exports all user memory nodes including embeddings without LLM calls and restores them cleanly into the vector store, keeping backup/restore strictly off HTTP and MCP surfaces

#### Scenario: Operator backfills entity store via CLI
- **WHEN** an operator runs `personal-memory build-entity-store --owner user:scarleast --domain thought --json`
- **THEN** the CLI indexes entities from existing facts in either `pro` or `ultra` mode and prints scanned and indexed counts
