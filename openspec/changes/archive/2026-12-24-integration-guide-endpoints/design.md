# Design: Self-Describing Integration Guide Endpoints

## Context

See [proposal.md](./proposal.md) for motivation and scope.

`personal-memory` serves FastAPI REST endpoints under `/v1/*`, Swagger/OpenAPI docs at `/docs`, `/redoc`, `/openapi.json`, liveness at `/health`, and a 12-tool Streamable HTTP MCP server at `/mcp`, typically deployed behind Traefik HTTPS (`memory.gaficat.cn`). Adding unauthenticated, zero-secret guide endpoints directly on the FastAPI app gives both AI agents (`/llms.txt`, `/guide`) and human/backend developers (`/`, `/guide?format=json`, `/docs`) a single canonical entry point.

## Goals / Non-Goals

**Goals:**
- Generate concise, always-accurate Markdown and structured JSON integration guides from live server metadata in a dedicated `src/personal_memory/guide.py` module.
- Dynamically introspect all mounted MCP tools from the live `MCPServer` instance so tool names, descriptions, and parameters never drift from `mcp_server.py`.
- Resolve external base URLs accurately behind Traefik HTTPS (`X-Forwarded-Proto`, `X-Forwarded-Host`, `Host`, fallback `request.base_url`).
- Enforce an architectural zero-secret boundary: `guide.py` never imports or reads `Settings`, `.env`, `AuthPolicyService`, `TokenPolicy`, or `GovernanceStore`.

**Non-Goals:**
- No authentication on `/`, `/guide`, or `/llms.txt` (they serve strictly public interface documentation with placeholder tokens only).
- No interactive web UI or token-generation playground.
- No per-tenant customized guide content (prevents tenant/owner enumeration).

## Decisions

### 1. Dedicated Stateless Module (`src/personal_memory/guide.py`)
- **Decision**: Place all URL resolution, MCP tool introspection, JSON guide assembly, and Markdown rendering inside `src/personal_memory/guide.py`, taking only `(request, mcp_server)` inputs.
- **Rationale**: Keeping `guide.py` decoupled from `Settings`, `AuthPolicyService`, and `MemoryGateway` makes secret or user-data leakage structurally impossible, while keeping `api.py` concise.

### 2. Reverse-Proxy External Base URL Resolution
- **Decision**: Resolve `base_url` in order:
  1. Scheme: first comma-separated entry of `X-Forwarded-Proto` (if `http` or `https`), else `request.url.scheme`.
  2. Host: first comma-separated entry of `X-Forwarded-Host`, else `Host` header, else `request.url.netloc`.
  3. Fallback to `str(request.base_url)` when host cannot be extracted; strip trailing `/`.
- **Rationale**: Works identically behind Traefik HTTPS (`https://memory.gaficat.cn`), Docker internal networks (`http://personal-memory:8000`), and local development (`http://127.0.0.1:8010`).

### 3. Dynamic MCP Tool Introspection
- **Decision**: Introspect registered tools directly from `mcp_server` (via its public tool manager / `list_tools()` metadata) extracting each tool's `name`, `description`, parameter names, types, defaults, and `required` flags. Gracefully return an empty tool list when `enable_mcp=False` (e.g. REST-only test apps).
- **Rationale**: Eliminates documentation drift whenever MCP tools or arguments evolve.

### 4. Content Negotiation on `GET /guide` & Standard `/llms.txt`
- **Decision**:
  - `GET /` returns a compact JSON discovery card (`service`, `version`, `endpoints`, `auth`).
  - `GET /guide` returns `text/markdown; charset=utf-8` by default, switching to `application/json` when `?format=json` is passed OR when the `Accept` header requests `application/json` without `text/html` or `text/markdown`.
  - `GET /llms.txt` always returns the Markdown guide (`text/markdown; charset=utf-8`), matching the `llms.txt` convention for AI agents.
- **Alternatives Considered**:
  - *HTML page at `/`*: Less ergonomic for programmatic clients and scripts; FastAPI already serves interactive HTML docs at `/docs` and `/redoc`.

## Risks / Trade-offs

- **[Spoofable `X-Forwarded-Host` on untrusted public direct access]** Rendered example URLs reflect incoming forwarded headers. -> **Mitigation**: Validate scheme is strictly `http`/`https`, strip whitespace/newlines from host values, and keep guide responses strictly plain text/Markdown/JSON with no executable HTML or cookies.
- **[MCP SDK internal introspection surface changes]** Future `mcp` upgrades may rename internal attributes. -> **Mitigation**: Prefer `mcp_server.list_tools()` / documented public manager APIs with clean fallback, verified directly in `tests/test_guide.py` asserting all 12 tools appear dynamically.
