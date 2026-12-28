# Design: Personal Memory v1.2b — Periodic Finance Digest Ingestion (M1.2)

## Context

`qianji-cmb-sync` (source repo at `152:/home/weipeiru/projects/qianji-cmb-sync`) is **already deployed live on LXC** as a containerized `qianji-cmb-sync daemon` running daily at 21:00 (`Asia/Shanghai`). It pulls CMB credit/debit card emails from Gmail, deduplicates and reconciles refunds (including Android ADB UI refunds), and keeps the Qianji ledger (`喵家开销`) fresh via the co-located `qianji-mcp` service (`http://qianji-mcp:8080/mcp`). Meanwhile, `personal-memory`'s Memos gatekeeper intentionally excludes raw `#账单` / receipt noise. Feeding high-signal periodic financial digests (not raw receipts) into `domain = "finance"` bridges this live LXC pipeline into the co-located `personal-memory` hub cleanly.

## Goals / Non-Goals

**Goals:**
- Ingest weekly and monthly aggregated financial summaries from Qianji into `personal-memory` (`domain = "finance"`) with zero duplicate entries across reruns.
- Capture spending trends, top categories, refund adjustments, and notable large expenses so M2 state snapshots can detect financial stress or major life events.
- Reuse the live LXC `qianji-mcp` service and Certimate SMTP alerting conventions without modifying daily CMB transaction sync logic in `qianji-cmb-sync`.

**Non-Goals:**
- Modifying CMB email parsing or ADB refund automation in `qianji-cmb-sync`.
- Storing raw line-by-line receipts in `personal-memory`.
- Cross-partner sharing of financial figures (governed strictly by M2 `privacy-projection`, where `finance` defaults to private).

## Decisions

1. **Deterministic Period Keys (`source_ref`)**:
   - Weekly: `qianji:digest:<book_name>:week:<YYYY-Www>`
   - Monthly: `qianji:digest:<book_name>:month:<YYYY-MM>`
   - Re-running after a late monthly statement or refund automatically updates the exact same `(owner, "qianji_digest", source_ref)` record via `personal-memory`'s existing `content_hash` idempotency.
2. **Pure MCP Query + Deterministic Aggregation Over Raw LLM Guessing**:
   - Prefer deterministic Python aggregation over `qianji` MCP `summarize_bills` / `query_bills` JSON outputs (computing exact totals, category shares, MoM/WoW deltas, and filtering expenses `>= FINANCE_NOTABLE_EXPENSE_THRESHOLD`, e.g., `500 CNY`), then render a crisp Chinese Markdown summary fed into `POST /v1/memories/ingest` (or `extracted_facts`) so arithmetic is 100% exact and never hallucinated by an LLM.
3. **Router Default**:
   - Add `"qianji_digest": "finance"` to `DEFAULT_SOURCE_DOMAIN_MAP` in `src/personal_memory/router.py`, while allowing explicit override within `TokenPolicy.write_domains`.
4. **Dedicated Minimal-Privilege Token & Exclusive Finance Memory Exporter Invariant**:
   - Mint a write-only `qianji-digest-scarleast` token in `config/tokens.yaml` (`owners: ["user:scarleast"]`, `read_domains: []`, `write_domains: ["finance"]`) following least privilege.
   - Establish `qianji_digest` as the **single exclusive publisher of financial/spending memories** into `personal-memory`: regardless of whether an expense entered Qianji via CMB email (`qianji-cmb-sync`), Feishu payment screenshot, Memos bill screenshot, or future Anker voice expense capture, upstream entry points write only to Qianji and never directly emit raw receipt memories.

## Risks / Trade-offs

- **Refund Timing Lag**: Credit card refunds sometimes arrive 3–14 days after original purchase. *Mitigation*: weekly job refreshes both the just-finished week and the prior week (lookback 2 weeks); monthly job re-syncs the previous month on the 20th (after the 16th CMB statement), relying on `content_hash` idempotency to update only when totals actually changed.
- **Privacy Sensitivity**: Financial numbers are highly sensitive. *Mitigation*: store strictly under `owner = "user:scarleast"`, `domain = "finance"` (which M2 `privacy-projection` keeps off by default for partner views).
