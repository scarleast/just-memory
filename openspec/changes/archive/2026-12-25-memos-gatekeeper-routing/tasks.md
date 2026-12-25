# Tasks

- [x] Implement `src/personal_memory/memos_gatekeeper.py` with exported tag rules, two-stage evaluation, domain clamping, and quote framing helper.
- [x] Add `MEMOS_GATEKEEPER_*` settings to `src/personal_memory/config.py` and document them in `.env.example`.
- [x] Wire `MemosGatekeeper` into `src/personal_memory/memos_webhook.py` and `src/personal_memory/api.py`, including cascade delete on `update` skips.
- [x] Update `config/tokens.example.yaml` and create `docs/memos-tag-convention.md`.
- [x] Add unit tests in `tests/test_memos_gatekeeper.py` and verify full `uv run pytest -q` passes.
- [x] Validate and archive OpenSpec change, commit, push to `origin main`, and build/push ACR image.
- [x] Deploy to LXC, live-test webhook cases (and clean up test memory), and remove verified polluted historical Memos memories.
