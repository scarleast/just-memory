## ADDED Requirements

### Requirement: Periodic weekly and monthly Qianji finance digest ingestion
The system SHALL generate periodic weekly and monthly spending digests from Qianji (`qianji` MCP `trigger_sync`, `summarize_bills`, and `query_bills`) and ingest them into `personal-memory` with `source_type = "qianji_digest"` and `domain = "finance"`, capturing total outflow, top category breakdowns, period-over-period variance, and notable large expenses.

#### Scenario: Weekly digest ingested into finance domain
- **WHEN** the weekly finance digest job runs for ledger `喵家开销` covering ISO week `2026-W52`
- **THEN** the system queries synced Qianji bills for that week, synthesizes a structured digest containing category totals and notable expenses, and ingests it into `owner = "user:scarleast"`, `domain = "finance"` with `source_ref = "qianji:digest:喵家开销:week:2026-W52"`

#### Scenario: Monthly digest updates idempotently after late refund or statement sync
- **WHEN** the monthly digest for `2026-12` is re-run after a late refund (`type=20`) or monthly statement backfill modifies totals in Qianji
- **THEN** `personal-memory` detects the changed `content_hash` for `source_ref = "qianji:digest:喵家开销:month:2026-12"`, replaces the stale derived memories, and returns status `updated` without creating duplicate period entries

### Requirement: Suppression of routine low-signal line-item receipts
The system SHALL NOT ingest individual routine small transactions as standalone memory records; only aggregated period summaries and expenses exceeding a configurable notable-expense threshold SHALL be included in digest payloads.

#### Scenario: Routine daily meals are aggregated rather than stored individually
- **WHEN** a week contains 25 routine meal and transit transactions below `FINANCE_NOTABLE_EXPENSE_THRESHOLD` alongside 2 large purchases above the threshold
- **THEN** the ingested digest summarizes meals and transit at the category level and highlights only the 2 notable purchases, writing a single `qianji_digest` source record for the week

### Requirement: Default routing and token-scoped write enforcement for finance digests
The system SHALL route `source_type = "qianji_digest"` to `domain = "finance"` by default and SHALL require a `personal-memory` Bearer token explicitly authorized for the target `owner` and `write_domains` containing `"finance"`.

#### Scenario: Unauthorized token rejected when writing finance digest
- **WHEN** the digest publisher authenticates with a token lacking `"finance"` in `write_domains`
- **THEN** `personal-memory` rejects the ingest request with HTTP 403 Forbidden and writes no financial memory
