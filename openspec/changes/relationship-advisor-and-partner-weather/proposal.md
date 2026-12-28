# Proposal: Relationship Advisor & Partner Weather Loop (M4)

## Why

With personal continuous data inflows (M1), validated background state snapshots plus dual-layer privacy projection (M2), and a zero-install Feishu Bot channel with dual-track routing (M3), all foundations are ready to deliver the ultimate intimate-relationship value originally envisioned in `emotion-store`—without forcing partners into a standalone Web chat app or creating a feeling of surveillance.

## What Changes

- **Partner Weather Q&A & Communication Coaching**: Enable authorized partners inside the Feishu Bot to ask about their partner's recent state and receive empathetic, actionable communication suggestions (e.g., "how has my partner been doing lately, and what should I keep in mind this weekend?"), strictly consuming M2's redacted `partner_weather` projection with zero access to raw memories or private domains.
- **Personal Relationship Reflection & Self-Improvement**: Allow each partner to reflect privately on recurring friction patterns, their own triggers, and actionable improvements using their own `personal-memory` history and structured post-conversation reflection notes (reusing `emotion-store`'s `Agent_Prompt_Strategy_v0.1.md` principles: non-judgmental, no side-taking, concrete small steps).
- **Low-Distraction Proactive Care (Opt-In)**: Support optional, tone-calibrated morning check-ins or gentle nudges that strictly exclude high-risk/high-conflict memories and degrade tone when relationship tension is detected.
- **Optional Minimal Web Privacy & Reflection Console**: Define a strictly scoped optional Web console (reusing or unfreezing only minimal components from `emotion-store` if needed) limited to the two tasks chat interfaces handle poorly: (1) visual privacy projection toggles & "what my partner can see" preview, and (2) monthly mood/state & reflection-note timeline review.

## Capabilities

### New Capabilities
- `relationship-advisor`: Privacy-preserving couple relationship advisory workflows over Feishu (partner weather Q&A strictly via redacted projections, empathic coaching, structured private/shared reflection notes, opt-in low-distraction morning care) plus an optional minimal Web privacy-control and timeline console.

### Modified Capabilities
<!-- None: composes M2 privacy-projection and M3 feishu-inbox-channel / dual-track-agent-router without modifying lower-layer storage contracts. -->

## Impact

- **Code & Reuse**: Extends the M3 Feishu agent router with relationship advisor prompts/tools, calls M2 `GET /v1/memories/partner-weather` / `memory_partner_weather`, and reuses prompt/safety assets from frozen `/home/weipeiru/projects/emotion-store/docs/ai/`.
- **Trust & Consent**: Requires explicit mutual opt-in and transparent preview of projected partner weather before cross-partner Q&A is activated.
- **Non-goals / Out of Scope**: Restoring standalone Web solo/shared chat rooms (`/chat`, `/chat/shared`); raw surveillance queries ("show me what my partner spent/said/visited"); automated clinical psychology diagnosis or unconsented cross-partner memory sharing.
