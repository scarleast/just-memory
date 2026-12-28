# Tasks: Personal Memory v1.2b — Periodic Finance Digest Ingestion (M1.2)

## 1. Finance Digest Schema, Aggregation & Routing

- [ ] 1.1 Add `"qianji_digest": "finance"` to `DEFAULT_SOURCE_DOMAIN_MAP` in `src/personal_memory/router.py` and verify default routing and token-policy enforcement via unit tests in `tests/test_router.py`.
- [ ] 1.2 Implement a deterministic finance digest formatter/builder (`src/personal_memory/finance_digest.py`) that transforms Qianji `summarize_bills` + `query_bills` data into a concise Chinese period summary (total spend, category breakdown, period delta, refund summary, and expenses `>= threshold`) with deterministic `qianji:digest:<book>:<period>` keys; verify exact arithmetic and small-receipt suppression in `tests/test_finance_digest.py`.

## 2. Qianji MCP Client Bridge & CLI Command

- [ ] 2.1 Implement Qianji MCP client call (`trigger_sync`, `summarize_bills`, `query_bills`) and `personal-memory finance-digest-sync` CLI subcommand supporting `--period week|month`, `--book`, `--threshold`, `--dry-run`, and remote HTTPS posting to `POST /v1/memories/ingest`; verify with mocked MCP/HTTP tests in `tests/test_finance_digest.py`.
- [ ] 2.2 Document dedicated write-only `qianji-digest-*` token setup in `config/tokens.example.yaml`, `.env.example`, and LXC weekly/monthly schedule deployment alongside the already-running LXC `qianji-cmb-sync daemon` and `qianji-mcp` containers in `docs/live-testing-handbook.md`; verify `--dry-run --json` against live `qianji-mcp` on LXC.

## 3. End-to-End Verification

- [ ] 3.1 Run `uv run ruff check src tests` and `uv run pytest`, verifying all unit and CLI tests pass cleanly.
- [ ] 3.2 Run one live weekly and one monthly digest sync for `喵家开销` against `https://memory.gaficat.cn`, confirm idempotent `unchanged` on immediate rerun and accurate recall via `memory_search(domains=["finance"])`.

## Workflow follow-up

- Archive `personal-memory-v1-2b-finance-digest` after live verification passes.
- Update `docs/roadmap.md` marking M1 (all four personal data sources) complete.
