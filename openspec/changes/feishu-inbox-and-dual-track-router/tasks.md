# Tasks: Feishu Inbox & Dual-Track Agent Router (M3)

## 1. Feishu Channel Intake, Identity Binding & Burst Debounce

- [ ] 1.1 Define Feishu bot config (`FEISHU_APP_ID`, `FEISHU_APP_SECRET`, `open_id -> owner/token` mapping table, `BURST_DEBOUNCE_SECONDS`, `SESSION_IDLE_TIMEOUT_SECONDS`) in config & example templates, verifying strict rejection of unbound `open_id`s with unit tests.
- [ ] 1.2 Implement per-user sliding-window burst aggregator (1.5–3s merge, immediate bypass for `/note`, `/ask`, `/done`) and Feishu text/voice/forward message normalizer; verify merge timing and slash-command bypass in unit tests.
- [ ] 1.3 Wire Feishu long-connection event subscriber and reply/emoji-reaction sender, verifying end-to-end mocked event handling and zero temp-file leakage for voice messages.

## 2. Fast-Track Router, Safety Gate & Sticky Session State

- [ ] 2.1 Implement SQLite-backed per-user session state store (`idle`, `emotion_support`, `general_chat`, turn buffer, inactivity expiry) and hysteresis transition logic; verify factual follow-up stickiness and explicit topic-switch exits with unit tests.
- [ ] 2.2 Implement orthogonal safety risk triage (`low`/`medium`/`high`/`critical` aligned with `Risk_Safety_Strategy_v0.1.md`) and `deepseek-flash` structured Capture/Converse/Query classifier; verify high-risk short-circuiting on all 5 core safety test cases (`self_harm`, `domestic_violence`, `revenge`, `stalking`, `shame_hopelessness`).
- [ ] 2.3 Implement the 4 execution/drop modes: Mode A (fixed 4-step Qianji workflow for `bill_record`: extract -> `qianji:query_bills` dedup + `list_categories` -> `add_bill` -> booked confirmation, zero raw-receipt memory writes), Mode B (plain HTTP `POST /api/memos` write-through for `memory_note` using user's Memos token with fallback to `personal-memory` ingest + lightweight ack/reaction), Mode C (read-only Tool-Use Query agent over `personal-memory` + optional Qianji), and Mode D (bounded 10–20 turn Converse handlers); verify every branch and 1-to-N fan-out with mocked unit tests.

## 3. Slow-Track Async Session Committer & Deployment

- [ ] 3.1 Implement background idle-timeout / `/done` slow-track session close function that resets bounded session context, filters ephemeral small talk, idempotently ingests distilled memories (`source_type = "feishu_chat"`, `source_ref = "feishu:session:<id>"`) into `personal-memory`, and optionally writes a human-readable AFFiNE reflection note marked `source: feishu_reflection`; verify context reset, small-talk suppression, and anti-loop marking with unit tests.
- [ ] 3.2 Add Docker/LXC deployment documentation and onboarding guide for adding a family member's Feishu `open_id` and `personal-memory` token; verify dry-run/local startup and `uv run ruff check` + `uv run pytest`.

## 4. Live Dogfooding & Family Onboarding Verification

- [ ] 4.1 Run 1-week primary-user dogfooding on Feishu verifying burst merging, non-intrusive Capture acks, empathic Converse stickiness, and grounded Query answers.
- [ ] 4.2 Onboard 1 family member via Feishu zero-install flow and confirm strict tenant isolation (zero cross-owner leakage in `personal-memory`).

## Workflow follow-up

- Archive `feishu-inbox-and-dual-track-router` after dogfooding and isolation checks pass.
- Update `docs/roadmap.md` marking M3 complete.
