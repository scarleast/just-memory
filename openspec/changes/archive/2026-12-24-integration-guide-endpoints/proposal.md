# Proposal: Self-Describing Integration Guide Endpoints

## Why

External AI agents (AGY, Claude, Codex, custom MCP clients) and backend integrations (`emotion-store`, webhook scripts) currently need out-of-band README files or source-code inspection to discover how to connect to a deployed `personal-memory` instance, what MCP tools are available, and what REST/webhook contracts apply. Exposing unauthenticated, zero-secret, self-describing discovery and integration guide endpoints (`GET /`, `GET /guide`, `GET /llms.txt`) directly from the live service lets any agent or developer fetch accurate, always-in-sync connection instructions straight from the deployed URL.

## What Changes

- Add a dedicated guide generator module (`src/personal_memory/guide.py`) that renders both concise developer-friendly Markdown and structured JSON integration guides from live server metadata.
- Auto-detect the external base URL from incoming HTTP requests (honoring reverse-proxy headers `X-Forwarded-Proto`, `X-Forwarded-Host`, and `Host` behind Traefik HTTPS, falling back to `request.base_url`).
- Dynamically introspect the mounted Streamable HTTP MCP server to list every registered MCP tool's name, description, and input parameters/required flags so the guide never drifts from the implementation.
- Mount three unauthenticated discovery/guide endpoints in `src/personal_memory/api.py`:
  - `GET /`: JSON discovery card with service metadata, endpoint pointers (`guide`, `llms_txt`, `docs`, `redoc`, `openapi`, `health`, `mcp`), and auth summary.
  - `GET /guide`: Integration guide returning `text/markdown; charset=utf-8` by default, or `application/json` on `?format=json` or JSON `Accept` negotiation.
  - `GET /llms.txt`: Standard AI-agent discovery document returning `text/markdown; charset=utf-8`.
- Enforce strict zero-secret guarantees: guide endpoints never read `.env`, `tokens.yaml`, or stored memories, using placeholders such as `<YOUR_TOKEN>` exclusively.

## Capabilities

### New Capabilities

<!-- None: extends the existing `memory-interfaces` capability. -->

### Modified Capabilities

- `memory-interfaces`: Add unauthenticated, zero-secret, self-describing discovery and integration guide endpoints (`GET /`, `GET /guide`, `GET /llms.txt`) with dynamic MCP tool introspection and reverse-proxy URL detection.

## Impact

- **API & Guide Generator (`src/personal_memory/`)**: New `guide.py`; route mounting in `api.py`.
- **Tests (`tests/`)**: New `tests/test_guide.py` covering unauthenticated 200 responses, Markdown/JSON format negotiation, `X-Forwarded-*` URL rendering, dynamic 12-tool MCP introspection, and zero-secret guarantees.
- **Docs (`README.md`, `docs/live-testing-handbook.md`)**: Document `/`, `/guide`, `/guide?format=json`, and `/llms.txt` discovery endpoints.
