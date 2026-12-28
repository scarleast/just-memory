## ADDED Requirements

### Requirement: Time-windowed personal state snapshot generation
The system SHALL generate structured personal state snapshots for an authorized `owner` across configurable time windows (`7d` or `30d`) by analyzing recent active `ingestion_records` and derived memories across the caller's permitted domains, outputting energy/workload level, emotional baseline, primary stressors, focus areas, highlights, and period trends.

#### Scenario: Generating a 7-day private state snapshot with evidence chains
- **WHEN** an authorized caller triggers state snapshot generation for `owner = "user:scarleast"` with `window = "7d"`
- **THEN** the system synthesizes a structured snapshot stored in SQLite (`state_snapshots`), attaches `source_ref` evidence citations to every stressor, mood, and focus claim, and returns the persisted snapshot with generation timestamp and window bounds

#### Scenario: Insufficient recent data produces low-confidence graceful snapshot
- **WHEN** state snapshot generation runs for an owner with zero or fewer than 2 active records in the requested time window
- **THEN** the system returns a valid snapshot marked `confidence = "low"` explaining sparse data without fabricating emotions, stressors, or events

### Requirement: Manual and scheduled snapshot refresh without hidden writes
The system SHALL support both on-demand snapshot refresh (explicitly triggered by an authorized caller or operator CLI) and optional scheduled refresh jobs, and SHALL store snapshots separately from raw memories without silently mutating Hy-Memory facts.

#### Scenario: Reading latest cached snapshot incurs zero LLM cost
- **WHEN** an authorized caller reads the owner's latest `7d` state snapshot without requesting a refresh
- **THEN** the system returns the most recently persisted snapshot from SQLite with zero LLM calls and records an audit entry
