# Tasks: Personal Memory v1.2 — Ingestion Automation (M1.1)

## 1. Preflight Verification & Config/Routing Foundation

- [ ] 1.1 Verify official AFFiNE GraphQL pagination (`workspace.docs`) and Markdown retrieval endpoint against `https://affine.gaficat.cn` using the existing PAT, and record the verified query/response contract in `design.md` (verify by capturing a sanitized fixture with doc `id`, `title`, `updatedAt`, and Markdown text).
- [ ] 1.2 Add `AFFINE_BASE_URL`, `AFFINE_WORKSPACE_ID`, `AFFINE_API_TOKEN` (`SecretStr`), `AFFINE_DEFAULT_DOMAIN=notes`, and `AFFINE_SYNC_STATE_FILE` settings to `src/personal_memory/config.py` and `.env.example`, update `config/tokens.example.yaml` with `notes` domain, and verify with unit tests in `tests/test_config.py`.
- [ ] 1.3 Extend `DEFAULT_SOURCE_DOMAIN_MAP` in `src/personal_memory/router.py` with `"affine": "notes"` and verify with unit tests in `tests/test_router.py`.

## 2. AFFiNE Incremental Sync Client & CLI (`affine-sync`)

- [ ] 2.1 Implement `src/personal_memory/affine_client.py` supporting paginated GraphQL doc listing, Markdown fetching, generated-archive (`source: anker_voice`/`source: feishu_reflection`) and configurable web-clipping (`剪藏`/`clip`/`skip-memory`) blacklist exclusion, per-doc error isolation, and checkpoint persistence; verify with mocked HTTP unit tests in `tests/test_affine_sync.py`.
- [ ] 2.2 Implement `personal-memory affine-sync` in `src/personal_memory/cli.py` supporting both remote HTTPS ingest (`POST /v1/memories/ingest` — safe alongside live Docker container) and local gateway ingest, `--full` / `--since` / `--dry-run` / `--json` flags; verify with CLI tests in `tests/test_affine_sync.py` and `uv run pytest tests/test_affine_sync.py`.
- [ ] 2.3 Document `affine-sync` usage and LXC cron/systemd timer template in `README.md` and `docs/live-testing-handbook.md`, and verify the documented `--dry-run --json` command executes cleanly against `https://affine.gaficat.cn`.

## 3. Anker Voice AFFiNE Archival & Unattended Scheduled Runner

- [ ] 3.1 Update `.agents/skills/sync-anker-voice/SKILL.md` to add creating a human-readable AFFiNE document (`create_document`) with S3 audio link and `source: anker_voice` anti-duplication header, while preserving MinIO/S3 `.ogg`+`.md` archival and non-fatal AFFiNE error handling; verify skill checklist covers anti-loop marker and `/tmp` cleanup.
- [ ] 3.2 Build the unattended scheduled LXC Anker voice runner script/module (mirroring the live LXC `qianji-cmb-sync daemon` pattern from `152:/home/weipeiru/projects/qianji-cmb-sync`: built-in scheduler or `flock` lock, ephemeral `agy -p` + `--print-timeout`, atomic auth sync-back, `lark-cli auth status` preflight, and Certimate SMTP / `ALERT:` notification) plus unit tests for lock contention, auth sync-back, and alert parsing; verify via `uv run pytest`.
- [ ] 3.3 Add LXC deployment/cron runbook for scheduled voice sync and live Memos webhook health verification checklist in `docs/live-testing-handbook.md` (verify Memos webhook delivery & gatekeeper mode on `https://memory.gaficat.cn`).

## 4. End-to-End Integration & Quality Checks

- [ ] 4.1 Run full `uv run ruff check src tests` and `uv run pytest` and verify all existing and new tests pass with zero secret leakage.
- [ ] 4.2 Perform live dry-run & incremental sync verification against `https://affine.gaficat.cn` and `https://memory.gaficat.cn` (confirming `anker_voice` AFFiNE notes are skipped, unchanged AFFiNE docs report `unchanged`, and voice sync creates both S3 pair and AFFiNE note).

## Workflow follow-up

- Archive `personal-memory-v1-2-ingestion-automation` after live verification passes.
- Update `docs/roadmap.md` readiness matrix for AFFiNE, Anker voice, and Memos.
