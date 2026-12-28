## MODIFIED Requirements

### Requirement: Pluggable domain routing with default source mapping
The system SHALL resolve the target `domain` for each ingested item through a routing step. When no explicit `domain` is supplied by the caller (and no custom routing rule overrides it), the system SHALL assign a deterministic default domain based on `source_type` (`memos` -> `thought`, `anker_voice` -> `voice`, `affine` -> `notes`) while preserving original tags in metadata.

#### Scenario: Default routing for Memos ingestion
- **WHEN** a Memos item is ingested without an explicit `domain` override
- **THEN** the system routes it to domain `thought` and retains the original Memos tags in stored metadata

#### Scenario: Default routing for AFFiNE ingestion
- **WHEN** an AFFiNE document is ingested with `source_type = "affine"` and no explicit `domain` override
- **THEN** the system routes it to domain `notes` (constrained by caller `TokenPolicy.write_domains`) and retains document metadata and tags

#### Scenario: Explicit domain override allowed by policy
- **WHEN** an authorized caller ingests an item with explicit `domain = "work"` that is permitted by its token's `write_domains`
- **THEN** the system stores the memory under domain `work`
