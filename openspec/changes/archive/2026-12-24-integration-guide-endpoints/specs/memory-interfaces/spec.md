# Spec Delta

## ADDED Requirements

### Requirement: Self-describing integration guide endpoints
The system SHALL expose unauthenticated, zero-secret discovery and integration guide endpoints at `GET /` (JSON discovery card), `GET /guide` (Markdown by default, or JSON on `?format=json` / JSON `Accept` negotiation), and `GET /llms.txt` (Markdown guide for AI agents). Guides SHALL render external URLs from reverse-proxy headers (`X-Forwarded-Proto`, `X-Forwarded-Host`, `Host`), dynamically introspect all mounted MCP tools, and never expose secrets, token configs, or stored memories.

#### Scenario: Discovery card at root endpoint
- **WHEN** an unauthenticated client calls `GET /`
- **THEN** the system responds with HTTP 200 JSON containing `service`, `version`, `endpoints` (`guide`, `llms_txt`, `docs`, `redoc`, `openapi`, `health`, `mcp`), and an authentication summary

#### Scenario: Markdown and JSON format negotiation at GET /guide and GET /llms.txt
- **WHEN** an unauthenticated client calls `GET /guide` or `GET /llms.txt` without a JSON override
- **THEN** the system returns HTTP 200 with `text/markdown; charset=utf-8` containing MCP, REST, webhook, and status-code integration instructions; when calling `GET /guide?format=json` or passing `Accept: application/json` (without `text/html` or `text/markdown`), the system returns HTTP 200 structured `application/json`

#### Scenario: Reverse-proxy forwarded headers shape rendered URLs
- **WHEN** a client requests `GET /guide` or `GET /guide?format=json` with `X-Forwarded-Proto: https` and `X-Forwarded-Host: memory.gaficat.cn`
- **THEN** the rendered MCP, REST, docs, and webhook URLs use `https://memory.gaficat.cn` with no trailing slash mismatch

#### Scenario: Dynamic introspection of all mounted MCP tools
- **WHEN** a client fetches `GET /guide` (Markdown) or `GET /guide?format=json` on an app with MCP mounted
- **THEN** every currently registered MCP tool (all 12 tools) appears dynamically with its name, description, and input parameter metadata without hardcoding a stale list

#### Scenario: Zero secret or user data leakage
- **WHEN** a server has real Bearer tokens, `.env` keys, and stored user memories loaded, and an unauthenticated client calls `GET /`, `GET /guide`, `GET /guide?format=json`, or `GET /llms.txt`
- **THEN** no token secret, `.env` value, `tokens.yaml` entry, or stored memory content appears anywhere in any response, and all auth examples use placeholders such as `<YOUR_TOKEN>`
