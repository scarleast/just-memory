# Proposal: Personal Memory v1.3 — State Snapshot & Privacy Projection (M2)

## Why

Once M1 establishes continuous real-life inflows (Memos, Anker voice, AFFiNE notes, and Qianji finance digests), `personal-memory` still only provides L0 static profile fields and raw memory recall—Hy-Memory's default extractor intentionally excludes transient mood, workload fatigue, and short-term emotional states. Meanwhile, enabling a partner or relationship advisor to ask "how has my partner been doing lately?" without a strict server-side privacy firewall risks exposing raw notes, spending details, or private venting, destroying trust.

## What Changes

- **Windowed Personal State Snapshot (`7d` / `30d`)**: Add a background/on-demand cognition pipeline reading recent `ingestion_records` and active memories across an owner's authorized domains to synthesize a structured State Snapshot (energy/workload level, emotional baseline, primary stressors, recent focus areas, highlights, and period trends), with mandatory `source_ref` evidence pointers for auditability.
- **Dual-Layer Privacy Projection Firewall (`private_full` vs `partner_weather`)**:
  - Introduce a server-side projection layer separating the owner's **Private Full View** (detailed events, stressors, and raw `source_ref` citations) from the **Partner Weather View** (low-resolution state levels, communication-style cues, and anonymized support suggestions—strictly stripping raw quotes, financial figures, locations, and private venting).
  - Add owner-controlled per-domain sharing policy settings (default-deny for `emotion_private`, `finance`, and any unapproved domain) stored in SQLite (`app.db`) and enforced server-side before projection or partner read.
- **Cognition & Projection Interface Parity**: Expose REST, Streamable HTTP MCP, and CLI endpoints for generating/reading state snapshots, reading authorized partner weather projections, managing sharing toggles, and triggering previously REST/CLI-only cognition operations (`memory_build_graph`, `memory_sweep`) via MCP.
- **Zero-Code Prerequisite Check**: Document the LXC preflight verification of `HY_MEMORY_MODE=ultra` + `HY_MEMORY_ENABLE_GRAPH=true` so native System 2 evolution complements (rather than duplicates) windowed state snapshots.

## Capabilities

### New Capabilities
- `state-snapshot-cognition`: Time-windowed (`7d` / `30d`) personal state snapshot synthesis over `ingestion_records` and memories with structured energy, mood, stressor, and focus fields, traceable `source_ref` evidence chains, and manual/scheduled refresh.
- `privacy-projection`: Server-side dual-layer privacy firewall (`private_full` vs `partner_weather`) with owner-controlled per-domain sharing policies, strict raw-detail redaction, cross-owner authorization checks, and full audit logging.

### Modified Capabilities
- `memory-interfaces`: Add REST, Streamable HTTP MCP, and CLI interfaces for state snapshots (`memory_state_snapshot`), partner weather reads (`memory_partner_weather`), privacy sharing preferences, and MCP parity for `memory_build_graph` and `memory_sweep`.

## Impact

- **Code**: New cognition/projection modules in `src/personal_memory/` (e.g., `snapshot.py`, `privacy.py`), SQLite tables in `db.py` (`state_snapshots`, `privacy_policies`), policy extensions in `auth.py` / `config.py`, and endpoints/tools in `api.py`, `mcp_server.py`, `cli.py`, and `guide.py`.
- **Security & Privacy**: Enforces default-deny cross-owner projection; partner tokens may only call `partner_weather` endpoints for explicitly linked owners and never gain direct read access to the owner's raw domains.
- **Non-goals / Out of Scope**: Real-time streaming anomaly monitoring (snapshots refresh manually or on daily/weekly schedules); Feishu conversational bot UX (M3); relationship mediation coaching workflows and optional Web console (M4).
