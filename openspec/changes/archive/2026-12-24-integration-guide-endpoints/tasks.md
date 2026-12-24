# Tasks

## 1. Integration Guide Module & Endpoint Mounting

- [x] 1.1 Implement `src/personal_memory/guide.py` with reverse-proxy base URL resolution (`X-Forwarded-Proto`, `X-Forwarded-Host`, `Host`, `request.base_url`), dynamic MCP tool introspection from `mcp_server`, structured JSON guide builder, and bilingual developer Markdown renderer (covering auth, status codes, MCP `mcpServers` config + all 12 tools, REST `curl`/`httpx` examples, `anker_voice` schema, and Memos `26.x` webhook URL format with zero secrets); verify unit tests in `tests/test_guide.py` cover URL detection, dynamic 12-tool introspection, and zero-secret output.
- [x] 1.2 Mount unauthenticated `GET /` (discovery JSON), `GET /guide` (Markdown default, JSON on `?format=json` or JSON `Accept` header), and `GET /llms.txt` (Markdown) in `src/personal_memory/api.py`; verify FastAPI `TestClient` tests in `tests/test_guide.py` confirm 200 OK without auth, format negotiation, `X-Forwarded-*` HTTPS rendering, and zero token leakage even with real policies loaded.

## 2. Documentation & End-to-End Verification

- [x] 2.1 Update `README.md` (and `docs/live-testing-handbook.md` where applicable) to document `GET /`, `GET /guide`, `GET /guide?format=json`, and `GET /llms.txt` discovery/guide endpoints; verify documented paths and behaviors match the implementation.
- [x] 2.2 Run `uv run ruff check src tests`, `uv run pytest tests`, and a live localhost smoke check on restarted `127.0.0.1:8010` verifying `GET /`, `GET /guide`, `GET /guide?format=json`, `GET /llms.txt` (including `X-Forwarded-Proto: https` + `X-Forwarded-Host: memory.gaficat.cn`), 160 active memories intact, and zero secret leaks in responses or `data/server.log`.
