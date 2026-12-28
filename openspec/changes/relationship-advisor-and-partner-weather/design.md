# Design: Relationship Advisor & Partner Weather Loop (M4)

## Context

`emotion-store` originally started as a Web POC for couple emotional support and mediation, with carefully designed product principles captured in `/home/weipeiru/projects/emotion-store/docs/ai/Agent_Prompt_Strategy_v0.1.md` and `Risk_Safety_Strategy_v0.1.md`. After M1 (continuous personal inflows), M2 (background State Snapshots + `private_full` vs `partner_weather` privacy firewall), and M3 (zero-install Feishu Bot + Fast/Slow Dual-Track Router), daily interaction lives naturally in Feishu rather than a browser chat page. M4 wires the relationship-coaching layer cleanly on top of M2 and M3 while keeping trust and anti-surveillance guarantees airtight.

## Goals / Non-Goals

**Goals:**
- Enable empathetic, actionable partner-state Q&A and communication coaching in Feishu powered strictly by M2's redacted `partner_weather` projection.
- Support private self-reflection and structured post-venting reflection notes reusing `emotion-store`'s non-judgmental, non-side-taking prompt rules.
- Support optional, tone-calibrated morning care nudges that filter out high-risk/high-conflict history.
- Define a strictly bounded optional Web console solely for visual privacy controls ("preview what my partner sees") and monthly reflection timelines if chat-based controls prove insufficient.

**Non-Goals:**
- Reviving standalone Web solo/shared chat rooms (`/chat`, `/chat/shared`).
- Allowing cross-partner raw memory search, raw bill lookup, or location tracking.
- Automated psychological/clinical diagnosis or unconsented partner nudges.

## Decisions

1. **Structural Impossibility of Raw Leakage**:
   - The relationship advisor tool for partner queries ONLY calls `GET /v1/state/partner-weather` / `memory_partner_weather` using the asking user's own Bearer token (which lacks `owners` access to the partner's raw data). Even if prompt-injected, the advisor physically cannot read the partner's raw memories, S3 archives, AFFiNE notes, or finance digests.
2. **Reuse `emotion-store` Prompt & Safety Assets Directly**:
   - Port the core prompt components (global safety rules, non-side-taking principles, fact-vs-feeling-vs-need framing, structured reflection note template, and morning-care tension guardrails) from frozen `emotion-store/docs/ai/` into the Feishu advisor layer rather than reinventing them from scratch.
3. **Consent-First Activation**:
   - Partner weather Q&A stays dormant until each participating partner reviews their own `partner_weather` preview (`GET /v1/state/partner-weather?target_owner=<self>`) and explicitly enables sharing with chosen `allowed_domains`.
4. **Minimal Optional Web Console Gate**:
   - Do not build the Web console speculatively; evaluate after 2 weeks of Feishu usage whether interactive Feishu cards suffice for privacy toggles or whether unfreezing a lightweight slice of `emotion-store/apps/web/` for visual privacy control + monthly timeline review adds real value.

## Risks / Trade-offs

- **Perceived Surveillance Despite Redaction**: Even redacted summaries can feel intrusive if phrased like a clinical report ("your partner is stressed"). *Mitigation*: frame outputs around *supportive action* ("最近对方节奏可能偏紧，周末留出轻松独处或少提额外安排会更舒服") and give the observed partner instant one-click pause/disable control.
- **Over-Intervention / Notification Fatigue**: Daily automated morning nudges can quickly feel robotic or annoying. *Mitigation*: make proactive care strictly opt-in, default to low frequency (e.g., weekly or user-configured), and suppress automatically when tension or high-risk flags are present.
