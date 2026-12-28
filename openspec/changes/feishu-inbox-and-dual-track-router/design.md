# Design: Feishu Inbox & Dual-Track Agent Router (M3)

## Context

While the primary user runs Memos, AFFiNE, Anker 录音豆, and Qianji sync on self-hosted infrastructure, family members need a zero-install mobile entry point without Tailscale or multiple apps. Feishu Bot (using Feishu's official long-connection WebSocket event mode) lets family members message a bot directly on their phone. Because all intents—quick life captures, emotional venting, and memory queries—arrive in one chat stream, mixing real-time response routing with long-term memory persistence on every message causes noisy replies, jarring persona flips, and polluted memory databases.

## Goals / Non-Goals

**Goals:**
- Deliver a zero-install Feishu Bot channel mapping Feishu `open_id` strictly to isolated `personal-memory` `owner` tokens.
- Eliminate burst fragmentation via a 1.5–3s sliding debounce window per user.
- Separate **Fast-Track Response Routing** (`<500ms` triage: risk gate + sticky session state machine + Capture/Converse/Query) from **Slow-Track Async Session Commit** (whole-session distillation after idle timeout or `/done`).
- Reuse proven safety risk rules from `/home/weipeiru/projects/emotion-store/docs/ai/Risk_Safety_Strategy_v0.1.md`.

**Non-Goals:**
- Cross-partner weather Q&A and couple mediation prompts (M4 `relationship-advisor-and-partner-weather`).
- Telegram Bot integration (superseded by Feishu for zero-install family ergonomics).
- Rebuilding Web chat pages.

## Decisions

1. **Unified Three-Step Pipeline (`入口归一化 -> 意图与动作拆解 -> 4 种落法`) & Bounded Context**:
   ```text
   [Step 1: 入口归一化 (Pure Code, 0 LLM)]
     Feishu Event (text/image/voice) --> 1.5-3s Burst Debounce + /note /ask /done bypass
                                              |
                                              v
   [Step 2: 意图与动作拆解 (1 Lightweight Classifier, deepseek-flash ~300ms JSON)]
     Inputs: bounded session state (idle/emotion/general) + recent 3-turn summary + input
     Output: {risk_level, mode, actions: ["bill_record"?, "memory_note"?]}
                                              |
                                              v
   [Step 3: 4 Execution / Drop Modes (Pure Python dispatch, 1 handler per turn)]
     |-- risk high/critical   -> Safe Interrupt Template (0 extra LLM)
     |-- Mode A (bill_record) -> Fixed 4-Step Qianji Workflow (extract -> query_bills dedup -> categorize -> add_bill)
     |-- Mode B (memory_note) -> Plain HTTP POST /api/memos (reuses Memos webhook + gatekeeper + cascade edit/delete!)
     |-- Mode C (query)       -> Read-Only Tool-Use Agent (personal-memory + caller's own Qianji/AFFiNE/Memos/S3; zero persistence)
     +-- Mode D (converse)    -> Bounded Chat Agent (10-20 turns; light personal-memory context + on-demand self-source lookup) -> on 15m idle or /done:
                                 clear context + Async Close Function (filter small talk -> personal-memory
                                 + optional AFFiNE note marked `source: feishu_reflection`)
   ```
   - **Strict Self vs. Partner Read Boundary**: In both Query and Converse, direct read-only access to domain truth stores and raw sources (Qianji exact bills, AFFiNE notes/web clippings, Memos fragments, S3 transcripts) is strictly scoped to the **caller's own credentials**. Cross-partner lookups may NEVER access the partner's truth stores or raw sources and may ONLY call `personal-memory`'s redacted `partner_weather` projection.
   - **Zero Unbounded Context Growth**: Active Feishu chat sessions hold at most 10–20 turns and reset to `idle` after 15m inactivity or `/done`; long-term recall always comes from `personal-memory`.
   - **Write-Through Reuse via Multi-Tenant Memos**: Because Memos 26.x natively supports per-user accounts (`users/scarleast`, `users/partner`) with isolated webhook tokens, writing short `memory_note` captures into each user's Memos account reuses `memos_gatekeeper.py`, avoids duplicate ingestion logic, and lets edits/deletions in Memos automatically cascade to `personal-memory`. Users without a Memos account fall back cleanly to `POST /v1/memories/ingest`.
   - **Shared Sink Reuse Across All Branching Sources**: Any entry point (Feishu screenshots/voice, Memos bill screenshots intercepted by `memos_gatekeeper`, or future Anker voice expense mentions) can call the exact same fixed 4-step Qianji bookkeeping workflow. Because M1.2 (`qianji_digest`) is the single exclusive finance exporter into `personal-memory`, branching and converging stays strictly acyclic and duplicate-free.
2. **Hysteresis on Session State Machine**:
   - Store lightweight per-user session state (`owner`, `mode`, `last_active_at`, `recent_turns`) in SQLite.
   - Entering `emotion_support` requires a moderate emotional signal; *leaving* `emotion_support` before timeout requires either `/done`, `/ask`, `/note`, or high-confidence topic shift (`>= 0.85`). This prevents factual follow-ups during venting from snapping into cold assistant replies.
3. **Separate Specialist Prompts Instead of One Bloated Prompt**:
   - Maintain distinct system prompts for `emotion_support` (warm, listening, non-preachy, grounded in `emotion-store`'s `Agent_Prompt_Strategy_v0.1.md`), `general_assistant` (concise, direct), and `memory_query` (evidence-grounded synthesis), preventing persona bleed.
4. **Voice Message Support in Feishu**:
   - Download Feishu IM audio attachments temporarily, transcribe/analyze cleanly (reusing Magpie/AGY audio capability or configured ASR), clean up temp files immediately, and feed normalized text into the same Fast-Track Router.
5. **Minimal Non-Intrusive Capture Feedback**:
   - For Capture turns, respond with either a Feishu emoji reaction (e.g., `OK` / `THUMBSUP`) or a concise one-line status (`已记入 thought`) with an optional quick-correction hint, keeping the chat uncluttered.

## Risks / Trade-offs

- **Debounce Latency Trade-off**: A 3s debounce adds noticeable wait on single quick questions. *Mitigation*: default to `2.0s`, bypass debounce immediately for slash commands (`/note`, `/ask`, `/done`), and make window configurable.
- **Misclassification Between Capture and Emotion**: Borderline messages ("今天加班到十点好累") could be venting or passive logging. *Mitigation*: bias toward warm brief acknowledgment ("辛苦了，先歇会儿；想聊聊的话我都在") without triggering heavy interrogation, and let follow-up turns confirm intent naturally.
- **Per-User Token Hygiene**: Storing multiple family tokens in one bot process requires strict isolation. *Mitigation*: bind `open_id -> owner_token` strictly in server-side config, never accept caller-supplied `owner` overrides from message text, and log every gateway call with `open_id` + `owner`.
