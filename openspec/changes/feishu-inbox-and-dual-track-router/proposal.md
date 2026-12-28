# Proposal: Feishu Inbox & Dual-Track Agent Router (M3)

## Why

Self-hosted tools (Memos, AFFiNE, Anker voice pipeline, Tailscale) work well for a power user, but create prohibitive friction for a partner or family members who need zero-install daily access on their phones. Putting everyone into a single Feishu Bot chat box removes the onboarding barrier, yet introduces a core conversational challenge: emotional venting, quick life captures, and memory/state queries arrive in the same undifferentiated message stream—requiring intelligent routing, burst aggregation, safety triage, and session stickiness.

## What Changes

- **Zero-Install Feishu Bot Channel**: Integrate a Feishu Bot receiving direct messages (text, images such as payment screenshots, voice audio, and forwarded snippets) via long-connection event intake (no Tailscale or public callback dependency for family users), mapping Feishu `open_id` strictly to each user's isolated `personal-memory` `owner` namespace.
- **Burst Debounce & Explicit Escape Hatches**: Aggregate rapid consecutive messages within a 1.5–3s sliding window before routing (preventing fragmented emotional venting from triggering premature replies), while supporting deterministic slash overrides (`/note`, `/ask`, `/done`) that bypass LLM triage.
- **Unified Three-Step Pipeline (`入口归一化 -> 意图与动作拆解 -> 4 种落法`) & Bounded Context**:
  - **Entry Normalization (Pure Code, 0 LLM)**: Merge rapid message bursts (1.5–3s), extract image/voice payloads, and bypass LLM triage for explicit slash commands (`/note`, `/ask`, `/done`).
  - **Intent & Action Decomposition (1 Lightweight Classifier, ~300ms JSON)**: Run orthogonal four-tier safety risk triage (`low`, `medium`, `high`, `critical`) and sticky session mode tracking (`idle`, `emotion_support`, `general_chat`, bounded to recent 10–20 turns and cleared on 15m idle or `/done` so chat context never grows unboundedly), outputting `mode` and optional multi-action `actions` (`bill_record`, `memory_note`).
  - **Four Execution / Drop Modes (1 handler per turn)**:
    - **Mode A (`bill_record` -> Qianji)**: Fixed 4-step lightweight workflow (extract fields -> `qianji:query_bills` dedup + `list_categories` -> `add_bill` -> confirm), writing zero raw receipts to memory.
    - **Mode B (`memory_note` -> Memos write-through)**: Plain HTTP write to the user's dedicated Memos account (`POST /api/memos`), letting Memos' existing webhook + two-stage gatekeeper + cascade edit/delete handle `personal-memory` ingestion (with fallback direct ingest if a user has no Memos account configured).
    - **Mode C (`query` -> Tool-Use Agent)**: Read-only Tool-Use agent combining `personal-memory` (search, M2 snapshots, partner weather, S3 archive) and optional Qianji summaries without persisting chat turns.
    - **Mode D (`converse` -> Bounded Chat Agent + Async Session Close)**: Empathic or general conversation within the bounded session window; on 15m idle or `/done`, clear session context and asynchronously filter small talk, persisting distilled memories to `personal-memory` and an optional human-readable reflection note to AFFiNE (`source: feishu_reflection`).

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
