# Design: Personal Memory v1.3 — State Snapshot & Privacy Projection (M2)

## Context

Hy-Memory (`hy-memory==2.0.17`) excels at extracting durable facts (L2), profiles (L0), and long-term schemas (L6 in `ultra` mode), but its Chinese extraction prompt explicitly excludes transient emotions, daily fatigue, and short-term psychological states (`prompts/zh_hans.py`). Once M1 feeds fresh Memos, AFFiNE notes, Anker voice recordings, and Qianji finance digests into `personal-memory`, we need a dedicated cognition layer that understands a person's **recent lived state** (`7d` / `30d`) AND a rock-solid **server-side privacy firewall** before any partner or Feishu advisor (M3/M4) ever touches cross-person queries.

## Goals / Non-Goals

**Goals:**
- Validate native Hy-Memory `ultra` + Kuzu graph baseline on LXC (`HY_MEMORY_MODE=ultra`, `HY_MEMORY_ENABLE_GRAPH=true`) before building complementary state synthesis.
- Synthesize structured `7d` / `30d` Personal State Snapshots from `ingestion_records` + memories with mandatory `source_ref` evidence chains so users can verify accuracy and catch hallucinations.
- Enforce a dual-layer privacy firewall (`private_full` vs `partner_weather`) directly in `personal-memory`'s governance/service layer, with default-deny cross-owner policies and per-domain toggles.
- Achieve MCP parity for `jmemory:build_graph`, `jmemory:sweep`, `jmemory:state_snapshot`, and `jmemory:partner_weather` (auto-surfaced via `GET /guide` and `GET /llms.txt`).

**Non-Goals:**
- Continuous real-time streaming event monitoring (snapshots refresh manually or on a daily/weekly schedule).
- Conversational Feishu Bot UX or couple coaching prompts (deferred to M3 & M4).
- Exposing raw `ingestion_records`, raw `memory_search`, or `finance`/`emotion_private` facts to a partner token.

## Decisions

1. **Two-Pass Projection Isolation (Compute on Allowed Domains Only, Never Filter Post-Hoc)**:
   - When generating `partner_weather`, compute it strictly from records inside the owner's `privacy_policies.allowed_domains` (excluding `emotion_private`, `finance`, or any toggled-off domain BEFORE the LLM ever sees input text), and enforce a strict Pydantic output schema (`PartnerWeatherProjection`) that has **no fields** for `source_ref`, `raw_ref`, quotes, monetary values, or locations.
   - This prevents prompt-injection or LLM leakage of private domains because excluded data never enters the projection prompt.
2. **Structured SQLite Persistence (`app.db`)**:
   - Add `state_snapshots(id, owner, window_days, kind ['private_full'|'partner_weather'], allowed_domains_json, payload_json, confidence, source_count, generated_at)` and `privacy_policies(owner PRIMARY KEY, partner_sharing_enabled, authorized_partners_json, allowed_domains_json, updated_at)`.
   - Caching snapshots in SQLite guarantees zero-LLM-cost reads for M3/M4 conversational queries while supporting deterministic daily/weekly refreshes.
3. **Separate Partner Authorization From Raw `TokenPolicy.owners`**:
   - A partner's Bearer token remains strictly scoped to `owners: ["user:partner"]` so it can NEVER call `/v1/memories/search` or `/v1/archives/text` on `user:scarleast`.
   - Only `GET /v1/state/partner-weather` / `jmemory:partner_weather` checks `privacy_policies` for `target_owner` to verify that the caller's own `owner` is in `authorized_partners` and `partner_sharing_enabled == True`.
4. **Traceability in Private Full View**:
   - Every item in `PrivateStateSnapshot` (`stressors`, `focus_areas`, `highlights`, `mood_signals`) carries `evidence_refs: list[str]` (verified against actual `source_ref` keys in the input window) so the owner can audit whether the "brain" is accurate or hallucinating.

## Risks / Trade-offs

- **LLM Hallucination or Generic Platitudes**: Generic prompts yield vague clichés ("you've been busy lately"). *Mitigation*: require concrete evidence-grounded JSON output referencing input `source_ref`s, include sparse-data guardrails (`confidence = "low"`), and calibrate prompts against the user's real M1 dataset before moving to M3.
- **Latency on Large 30-Day Windows**: Reading hundreds of raw records in one prompt can exceed context or latency budgets. *Mitigation*: bound input tokens by prioritizing recent `recorded_at` records, summarizing per-domain chunks when needed, and running scheduled refreshes out-of-band so interactive reads hit cached SQLite snapshots.
