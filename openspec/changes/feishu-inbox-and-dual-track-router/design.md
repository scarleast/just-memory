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

1. **Fast-Track / Slow-Track Decoupling with Shared Action Sinks (1-to-N Fan-Out)**:
   ```text
   Feishu Event (text/image/voice) --> Burst Debounce (1.5-3s) --> Fast Triage (<500ms)
     |                                                              |-- risk high/critical -> Safe Interrupt
     |                                                              |-- /note or Capture   -> Action Fan-Out (0..N):
     |                                                              |     * bill_record -> Shared Qianji Sink (dedup + add_bill; NO direct memory write)
     |                                                              |     * memory_note -> Gatekeeper + POST /v1/memories/ingest + Light Ack
     |                                                              |-- /ask or Query      -> Tool-Use Agent (personal-memory + optional Qianji)
     |                                                              +-- Converse           -> Sticky Emotion / General Agent
     v
   Session Idle (10-15m) or /done --> Slow-Track Async Committer
                                      (Filter small talk -> Distill -> POST /v1/memories/ingest)
   ```
   - **Shared Sink Reuse Across All Branching Sources**: Any entry point (Feishu screenshots/voice, Memos bill screenshots intercepted by `memos_gatekeeper`, or future Anker voice expense mentions) can emit a `bill_record` action into the exact same shared Qianji sink. Because M1.2 (`qianji_digest`) is the single exclusive finance exporter into `personal-memory`, branching and converging across sources stays strictly acyclic and duplicate-free.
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
