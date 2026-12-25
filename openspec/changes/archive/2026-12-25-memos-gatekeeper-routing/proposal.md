# Proposal: Memos Two-Stage Gatekeeper & Tag-Based Domain Routing

## Why
Personal Memos notes are intentionally heterogeneous: personal reflections, reading notes, famous quotes, jokes, dreams, bill screenshots, and onboarding boilerplate all live in the same Memos instance. Sending every non-empty `NORMAL` memo straight into `thought` causes three concrete problems observed in production data:
1. **Noise and trivial ingestion**: 1-character check-ins, jokes (`#言论/段子`), dreams (`#随想/梦境`), flomo onboarding cards, and price quotes pollute vector recall and `L6_SCHEMA` evolution.
2. **Misattribution / persona drift**: First-person quotes or clipped articles are fed as user facts, causing Hy-Memory to treat quoted authors' statements as the user's own experiences.
3. **Domain leakage**: Work/technical notes (`#技术/*`, `#工作/*`, `#成长/职业选择`), finance notes (`#财务/*`, `#金融/*`), and health/private notes all land in `thought`.

## What Changes
- Add a two-stage `MemosGatekeeper` (`src/personal_memory/memos_gatekeeper.py`):
  - **Stage 1 (Deterministic Rules, 0 LLM cost)**:
    - Force-allow tags (`#入记忆`, `#memory`) bypass noise/AI rejection while still applying domain routing and quote framing.
    - Blacklist exact/prefix tags (`#不入记忆`, `#skip-memory`, `#nomemory`, `#言论/段子`, `#言论/词条`, `#段子`, `#随想/梦境`, `#梦境`, `#账单`, `#财务/账单`, `#发票`, `#订单`, `#剪藏`), flomo onboarding boilerplate, and ultra-short notes below `MEMOS_GATEKEEPER_MIN_CHARS` (default `12`) after stripping tags, URLs, emoji placeholders, and punctuation.
    - Tag-based domain routing constrained strictly to `policy.write_domains`.
    - Anti-misattribution framing prefix for quote/reading-note tags (`#言论/金句`, `#言论`, `#读书笔记`, `#摘抄`, `#人物/*`).
  - **Stage 2 (Optional AI Gatekeeper, `MEMOS_GATEKEEPER_AI_ENABLED`)**:
    - Lightweight OpenAI-compatible JSON classifier rejecting `bill_or_receipt`, `joke`, `dream`, `trivial`, and pure `quote_only` (without personal reflection), providing fallback domain routing when Stage 1 matched no explicit tag route, and enabling quote framing for `reading_reflection` / `quote_with_reflection`.
    - Strictly fail-open to the Stage-1 decision on HTTP error, timeout, or invalid JSON.
- Wire `MemosGatekeeper` into `handle_memos_webhook()` and `POST /v1/webhooks/memos` (`api.py`), including cascade deletion on `update` webhook events when an edited memo becomes rejected by the gatekeeper.
- Add `MEMOS_GATEKEEPER_*` settings to `config.py` and `.env.example`, and update `config/tokens.example.yaml` for multi-domain Memos webhook writes.
- Document the user-facing tag convention in `docs/memos-tag-convention.md`.
