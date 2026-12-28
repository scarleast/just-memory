# Tasks: Personal Memory v1.3 — State Snapshot & Privacy Projection (M2)

## 1. LXC Baseline Check & Storage Schema

- [ ] 1.1 Verify LXC baseline with `HY_MEMORY_MODE=ultra`, `HY_MEMORY_ENABLE_GRAPH=true`, and `HY_MEMORY_LANGUAGE=zh-Hans` by running `build-graph` and `evolve` (`max_batches=1`) on real memories and recording observed native capabilities vs. gaps in `design.md`.
- [ ] 1.2 Add `state_snapshots` and `privacy_policies` tables and CRUD/query helpers to `src/personal_memory/db.py` (including windowed `ingestion_records` queries by `owner`, `domains`, and `recorded_at`), and verify schema migrations and queries in `tests/test_db_snapshots.py`.

## 2. State Snapshot Synthesizer & Privacy Projection Firewall

- [ ] 2.1 Implement `src/personal_memory/snapshot.py` (`PrivateStateSnapshot`, evidence-verified LLM synthesis over `7d`/`30d` windows, sparse-data `confidence="low"` handling, and cached reads) and verify with fake LLM unit tests in `tests/test_state_snapshot.py`.
- [ ] 2.2 Implement `src/personal_memory/privacy.py` (`PrivacyPolicy`, default-deny cross-owner checks, pre-LLM domain filtering, strict `PartnerWeatherProjection` schema without `source_ref`/quotes/amounts, owner self-preview, and audit logging) and verify anti-leakage and authorization tests in `tests/test_privacy_projection.py`.

## 3. REST, MCP, CLI & Guide Exposure

- [ ] 3.1 Expose `/v1/state/snapshot` (GET/POST), `/v1/state/partner-weather` (GET), and `/v1/privacy/policy` (GET/PUT) in `src/personal_memory/api.py` and `src/personal_memory/service.py`, verifying HTTP 200/401/403/409 behavior and audit logs in `tests/test_api_state_privacy.py`.
- [ ] 3.2 Expose `memory_state_snapshot`, `memory_partner_weather`, `memory_build_graph`, and `memory_sweep` in `src/personal_memory/mcp_server.py` and add CLI commands `state-snapshot`, `partner-weather`, and `privacy-policy` in `src/personal_memory/cli.py`; verify MCP tool introspection in `GET /guide` and unit tests in `tests/test_mcp_state_privacy.py` and `tests/test_guide.py`.
- [ ] 3.3 Update `README.md` and `docs/live-testing-handbook.md` with M2 state snapshot, privacy policy, and partner weather preview workflows, and verify documented CLI/REST examples execute cleanly.

## 4. Real-Data Calibration & Verification

- [ ] 4.1 Run `uv run ruff check src tests` and `uv run pytest`, confirming 100% pass including cross-owner privacy non-leakage tests.
- [ ] 4.2 Run live `7d` and `30d` state snapshot generation + partner weather preview on real M1 personal data on `https://memory.gaficat.cn`, verifying evidence accuracy and confirming zero raw details appear in `partner_weather`.

## Workflow follow-up

- Archive `personal-memory-v1-3-state-snapshot-and-privacy` after real-data accuracy and privacy checks pass.
- Update `docs/roadmap.md` marking M2 complete.
