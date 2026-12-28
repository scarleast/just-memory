## ADDED Requirements

### Requirement: AFFiNE workspace full and incremental document enumeration
The system SHALL synchronize documents from a self-hosted official AFFiNE workspace (`https://affine.gaficat.cn`) by paginating workspace documents via the AFFiNE GraphQL API using a configured Personal Access Token, retrieving document metadata (`id`, `title`, `createdAt`, `updatedAt`) and Markdown body content without modifying AFFiNE server source code.

#### Scenario: Full sync ingests workspace documents with stable source keys
- **WHEN** an operator runs `personal-memory affine-sync` against a configured AFFiNE workspace containing active Markdown documents
- **THEN** each eligible document is ingested with `source_type = "affine"`, `source_ref = "affine:doc:<doc_id>"`, original title/timestamp metadata, and returns created/updated/unchanged/skipped counts

#### Scenario: Incremental sync skips unchanged documents
- **WHEN** `personal-memory affine-sync` runs again after only one document's content or `updatedAt` timestamp changed
- **THEN** unmodified documents are skipped via `updatedAt` checkpoint or `content_hash` idempotency with zero redundant LLM extraction calls, while the modified document replaces its stale derived memories

### Requirement: Anti-loop and web-clipping exclusion in affine-sync
The system SHALL skip AFFiNE documents carrying generated-archive provenance markers (`source: anker_voice` or `source: feishu_reflection`) as well as third-party web clippings matching configurable blacklist tags, collections, or frontmatter markers (defaulting to `剪藏`, `clip`, `skip-memory`, `#不入记忆`) so voice archives are not duplicated and external articles do not pollute personal memories.

#### Scenario: Voice archive note in AFFiNE is skipped by affine-sync
- **WHEN** `personal-memory affine-sync` encounters an AFFiNE document containing the `source: anker_voice` or `source: feishu_reflection` provenance marker
- **THEN** the syncer skips the document, increments the `skipped` counter with reason `generated_archive`, and writes no duplicate memory under `source_type = "affine"`

#### Scenario: Web-clipped third-party article is excluded from personal memory
- **WHEN** `personal-memory affine-sync` encounters an AFFiNE document tagged or categorized under `剪藏` or `clip` (or marked `skip-memory`)
- **THEN** the syncer skips the document, increments the `skipped` counter with reason `web_clipping_blacklist`, and leaves the clipped article intact in AFFiNE without writing third-party content into `personal-memory`

### Requirement: AFFiNE sync failure isolation and checkpoint persistence
The system SHALL isolate per-document fetch or ingestion failures during `affine-sync` so one unreadable or empty document does not abort the batch, and SHALL persist incremental sync checkpoints only for successfully processed documents.

#### Scenario: Single malformed document does not halt full sync
- **WHEN** one AFFiNE document fails Markdown retrieval or returns empty body text while other documents are valid
- **THEN** the syncer logs the failed/empty document ID, continues ingesting the remaining valid documents, and exits with a clear per-status summary
