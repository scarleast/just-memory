# Proposal: Feishu Inbox & Dual-Track Agent Router (M3)

## Why

Self-hosted tools (Memos, AFFiNE, Anker voice pipeline, Tailscale) work well for a power user, but create prohibitive friction for a partner or family members who need zero-install daily access on their phones. Putting everyone into a single Feishu Bot chat box removes the onboarding barrier, yet introduces a core conversational challenge: emotional venting, quick life captures, and memory/state queries arrive in the same undifferentiated message stream—requiring intelligent routing, burst aggregation, safety triage, and session stickiness.

## What Changes

- **Zero-Install Feishu Bot Channel**: Integrate a Feishu Bot receiving direct messages (text, images such as payment screenshots, voice audio, and forwarded snippets) via long-connection event intake (no Tailscale or public callback dependency for family users), mapping Feishu `open_id` strictly to each user's isolated `personal-memory` `owner` namespace.
- **Burst Debounce & Explicit Escape Hatches**: Aggregate rapid consecutive messages within a 1.5–3s sliding window before routing (preventing fragmented emotional venting from triggering premature replies), while supporting deterministic slash overrides (`/note`, `/ask`, `/done`) that bypass LLM triage.
- **Fast-Track Response Router (`<500ms` triage)**:
  - **Orthogonal Safety Risk Gate**: Reuse `emotion-store`'s four-tier risk model (`low`, `medium`, `high`, `critical`) to immediately short-circuit high-risk content (self-harm, domestic violence, stalking, coercion) into safe interruption templates.
  - **Sticky Session State Machine**: Maintain per-user active session mode (`idle`, `emotion_support`, `general_chat`) with hysteresis so factual follow-ups during emotional venting do not jarringly drop out of empathic mode.
  - **Three-Way Intent Dispatch & Shared Action Sinks**: Route incoming turns to **Capture** (multi-action sink dispatch supporting 1-to-N fan-out: e.g., `bill_record` from payment screenshots or spoken expenses dispatches to a shared Qianji bookkeeping sink with dedup & confirmation without writing raw receipts to memory; `memory_note` ingests into `personal-memory` with minimal confirmation), **Converse** (empathic support vs. general assistant), or **Query** (Tool-Use agent searching `personal-memory`, M2 state snapshots, and optional Qianji summaries). The shared Qianji bookkeeping sink is designed for reuse across branching capture sources (Feishu, Memos bill screenshots, and future Anker voice expense mentions).
- **Slow-Track Async Session Commit**: After conversational sessions go idle or end explicitly (`/done`), asynchronously review the full segment, filter out ephemeral small talk, and persist distilled memories/notes into the appropriate `personal-memory` domain.

## Capabilities

### New Capabilities
- `feishu-inbox-channel`: Zero-install Feishu Bot intake layer with long-connection event consumption, `open_id`-to-`owner` tenant mapping, text/voice normalization, 1.5–3s burst debounce aggregation, and deterministic slash overrides (`/note`, `/ask`, `/done`).
- `dual-track-agent-router`: Fast-track response routing (safety risk gate, sticky session state machine, Capture/Converse/Query triage) decoupled from slow-track asynchronous session-level memory commit and small-talk filtering.

### Modified Capabilities
<!-- None: consumes existing personal-memory REST/MCP APIs and M2 state snapshot endpoints without altering base storage contracts. -->

## Impact

- **Code & Architecture**: New Feishu Bot & routing gateway service (either a dedicated package/entrypoint within `personal-memory` or a sibling gateway consuming `https://memory.gaficat.cn/v1/*`), reusing safety rules from `emotion-store/docs/ai/Risk_Safety_Strategy_v0.1.md`.
- **Dependencies & Credentials**: Feishu app bot credentials (WebSocket / long-connection event subscription), per-owner `personal-memory` Bearer tokens, and Magpie `deepseek-flash` for lightweight routing & conversation.
- **Non-goals / Out of Scope**: Cross-partner weather Q&A and couple mediation workflows (M4 `relationship-advisor-and-partner-weather`); Telegram Bot support (replaced by Feishu for family zero-install accessibility); rebuilding a Web chat UI.
