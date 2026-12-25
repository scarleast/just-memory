# Design: Memos Two-Stage Gatekeeper

## Module Layout
- `src/personal_memory/memos_gatekeeper.py`: Self-contained policy constants, `GatekeeperDecision`, `MemosGatekeeper`, and `apply_quote_framing()`.
- `src/personal_memory/config.py`: Add `memos_gatekeeper_enabled`, `memos_gatekeeper_ai_enabled`, `memos_gatekeeper_model`, `memos_gatekeeper_min_chars`, and `memos_gatekeeper_timeout_seconds`.
- `src/personal_memory/memos_webhook.py`: Accept optional `gatekeeper: MemosGatekeeper | None = None`; run evaluation before `gateway.ingest()`, cascade-delete on `update` rejections, pass resolved `domain` and framed `text` plus `gatekeeper_*` metadata into `IngestionInput`.
- `src/personal_memory/api.py`: Build `MemosGatekeeper` from active `Settings` and inject it into `handle_memos_webhook()`.
- `config/tokens.example.yaml`: Document multi-domain `write_domains` for `memos-scarleast` while preserving `read_domains: []` and strict `memos_creator` binding.
- `docs/memos-tag-convention.md`: User-facing tag convention matching exported code constants.

## Decisions
1. **Single source of truth for rules**: Tag lists and routes are exported as module constants so tests and docs stay synchronized.
2. **Tag route beats AI route**: Explicit user tags are deterministic intent and override AI-suggested domains.
3. **Policy-safe domain clamping**: Always clamp resolved domains to `policy.write_domains` (preferring `default_domain` if permitted, else the first allowed domain) so tokens restricted to `["thought"]` remain backward-compatible.
4. **Fail-open AI Stage 2**: Magpie hiccups or malformed JSON never drop legitimate personal thoughts; Stage 2 falls back to the Stage-1 result with a warning log.
5. **Cascade delete on `update` rejection**: Keeps Chroma and SQLite consistent when a user tags an old memo `#不入记忆` or trims it into trivial content.
