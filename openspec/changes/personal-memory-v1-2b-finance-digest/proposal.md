# Proposal: Personal Memory v1.2b — Periodic Finance Digest Ingestion (M1.2)

## Why

Personal bill collection from China Merchants Bank Gmail into Qianji (`喵家开销`) is already implemented (source at `152:/home/weipeiru/projects/qianji-cmb-sync`) and **deployed live on LXC** as a containerized `qianji-cmb-sync daemon` with a built-in daily 21:00 scheduler backed by `qianji-mcp`. However, none of those financial trends currently flow into `personal-memory`, leaving the future personal state brain (M2) blind to financial pressure, major spending shifts, or recurring household cost changes—while ingesting raw line-by-line receipts would create noise (which the Memos gatekeeper already explicitly rejects).

## What Changes

- **Aggregated Finance Digest Contract (`source_type = "qianji_digest"`)**: Define a structured periodic digest pipeline that queries `qianji` MCP (`trigger_sync`, `summarize_bills`, `query_bills`) on a weekly and monthly cadence and synthesizes high-signal spending summaries, category breakdowns, period-over-period shifts, and notable large expenses into `personal-memory` under `domain = "finance"`.
- **Deterministic Period Idempotency**: Key weekly digests by `qianji:digest:<book>:week:<YYYY-Www>` and monthly digests by `qianji:digest:<book>:month:<YYYY-MM>` so re-runs after late bill syncs or refunds cleanly update existing `finance` memories without duplicates.
- **Raw-Receipt Noise Suppression**: Strictly exclude routine small line-item receipts from individual memory creation; only aggregated category trends, budget/anomaly signals, and expenses exceeding a configurable notable threshold enter `personal-memory`.
- **Reuse of LXC `qianji-cmb-sync` / `qianji-mcp` Infrastructure**: Provide a lightweight Python CLI/daemon job deployed on LXC that queries the co-located `qianji-mcp` service (`http://qianji-mcp:8080/mcp`) after the existing daily 21:00 `qianji-cmb-sync daemon` keeps Qianji fresh, reusing Certimate SMTP `ALERT:` conventions without disrupting daily CMB bill syncing.

## Capabilities

### New Capabilities
- `finance-digest-ingestion`: Periodic weekly and monthly financial digest extraction from Qianji (`qianji` MCP) into `personal-memory` `domain = "finance"` with deterministic period idempotency, notable-expense filtering, and zero raw-receipt noise.

### Modified Capabilities
<!-- None: memory-governance already supports explicit domain="finance" and TokenPolicy write_domains enforcement; default routing for qianji_digest is specified within finance-digest-ingestion. -->

## Impact

- **Code & Integration**: Digest generation module/CLI deployed on LXC bridging the co-located `qianji-mcp` service to `POST /v1/memories/ingest` (internal Docker URL or `https://memory.gaficat.cn/`).
- **Config**: Requires a `personal-memory` token authorized for `owners: ["user:scarleast"]`, `write_domains: ["finance"]`, plus configurable `QIANJI_BOOK_NAME`, `FINANCE_NOTABLE_EXPENSE_THRESHOLD`, and digest schedule.
- **Non-goals / Out of Scope**: Modifying daily CMB Gmail-to-Qianji transaction parsing or ADB UI refund logic; storing every individual transaction line item in Hy-Memory; cross-owner sharing of raw financial amounts (partner projection rules belong to M2 `personal-memory-v1-3-state-snapshot-and-privacy`).
