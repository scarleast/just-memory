"""Zero-secret, self-describing integration guide & discovery builders for AI agents and developers."""

from __future__ import annotations

import json
import re
from typing import Any

from fastapi import Request
from mcp.server.mcpserver import MCPServer

_ALLOWED_SCHEMES = {"http", "https"}
_HOST_UNSAFE_RE = re.compile(r"[\s/\\@]")


def resolve_external_base_url(request: Request) -> str:
    """Resolve the external base URL from incoming request headers (Traefik-safe, no trailing slash)."""
    raw_proto = request.headers.get("x-forwarded-proto", "")
    proto = raw_proto.split(",", 1)[0].strip().lower() if raw_proto else ""
    if proto not in _ALLOWED_SCHEMES:
        scheme = request.url.scheme.lower()
        proto = scheme if scheme in _ALLOWED_SCHEMES else "http"

    raw_host = request.headers.get("x-forwarded-host", "") or request.headers.get("host", "")
    host = raw_host.split(",", 1)[0].strip() if raw_host else ""
    if not host or _HOST_UNSAFE_RE.search(host):
        host = request.url.netloc.strip()

    if host:
        return f"{proto}://{host}".rstrip("/")
    return str(request.base_url).rstrip("/")


def should_return_json_guide(request: Request, format_param: str | None = None) -> bool:
    """Decide whether GET /guide should return application/json instead of text/markdown."""
    if format_param is not None:
        normalized = format_param.strip().lower()
        if normalized == "json":
            return True
        if normalized in {"md", "markdown", "text"}:
            return False

    accept = request.headers.get("accept", "").lower()
    if "application/json" in accept and "text/html" not in accept and "text/markdown" not in accept:
        return True
    return False


def _summarize_param_type(prop_schema: dict[str, Any]) -> str:
    if "type" in prop_schema:
        return str(prop_schema["type"])
    any_of = prop_schema.get("anyOf")
    if isinstance(any_of, list):
        types = [str(entry.get("type")) for entry in any_of if isinstance(entry, dict) and entry.get("type")]
        non_null = [t for t in types if t != "null"]
        if non_null:
            return "|".join(dict.fromkeys(non_null))
    return "any"


async def introspect_mcp_tools(mcp_server: MCPServer | None) -> list[dict[str, Any]]:
    """Dynamically inspect registered MCP tools (name, description, parameters) so docs never drift."""
    if mcp_server is None:
        return []

    tools = await mcp_server.list_tools()
    result: list[dict[str, Any]] = []
    for tool in tools:
        schema = tool.input_schema if isinstance(tool.input_schema, dict) else {}
        properties = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
        required_list = schema.get("required") if isinstance(schema.get("required"), list) else []
        required_set = {str(name) for name in required_list}

        params: list[dict[str, Any]] = []
        for prop_name, prop_schema in properties.items():
            param_dict = prop_schema if isinstance(prop_schema, dict) else {}
            params.append(
                {
                    "name": str(prop_name),
                    "required": str(prop_name) in required_set,
                    "type": _summarize_param_type(param_dict),
                }
            )

        result.append(
            {
                "name": tool.name,
                "description": (tool.description or "").strip(),
                "required": [p["name"] for p in params if p["required"]],
                "parameters": params,
            }
        )
    return result


def build_discovery_card(*, base_url: str, version: str) -> dict[str, Any]:
    """Build the unauthenticated GET / JSON discovery card (zero secrets)."""
    return {
        "service": "personal-memory",
        "version": version,
        "endpoints": {
            "guide": f"{base_url}/guide",
            "llms_txt": f"{base_url}/llms.txt",
            "docs": f"{base_url}/docs",
            "redoc": f"{base_url}/redoc",
            "openapi": f"{base_url}/openapi.json",
            "health": f"{base_url}/health",
            "mcp": f"{base_url}/mcp",
        },
        "auth": "Bearer token required for /v1/* and /mcp",
    }


def _rest_endpoint_catalog() -> list[dict[str, str]]:
    return [
        {
            "method": "GET",
            "path": "/health",
            "auth": "none",
            "summary": "Service liveness check",
        },
        {
            "method": "POST",
            "path": "/v1/memories/ingest",
            "auth": "bearer",
            "summary": "Ingest text, extracted_facts, or anker_voice",
        },
        {
            "method": "POST",
            "path": "/v1/memories/search",
            "auth": "bearer",
            "summary": "Semantic & agentic search across read_domains",
        },
        {
            "method": "GET",
            "path": "/v1/memories",
            "auth": "bearer",
            "summary": "List memories (SQLite default or engine-layer view)",
        },
        {
            "method": "GET",
            "path": "/v1/memories/profile",
            "auth": "bearer",
            "summary": "Fetch L0 personal profile & basic info",
        },
        {
            "method": "GET",
            "path": "/v1/memories/stats",
            "auth": "bearer",
            "summary": "Fetch policy-scoped governance & engine stats",
        },
        {
            "method": "GET",
            "path": "/v1/memories/history",
            "auth": "bearer",
            "summary": "Fetch recent mutation history across read_domains",
        },
        {
            "method": "GET",
            "path": "/v1/memories/{memory_id}/history",
            "auth": "bearer",
            "summary": "Fetch single memory mutation history",
        },
        {
            "method": "PATCH",
            "path": "/v1/memories/{memory_id}",
            "auth": "bearer",
            "summary": "Update an individual memory's text",
        },
        {
            "method": "DELETE",
            "path": "/v1/memories/{memory_id}",
            "auth": "bearer",
            "summary": "Delete an individual memory",
        },
        {
            "method": "DELETE",
            "path": "/v1/sources/{source_type}/{source_ref:path}",
            "auth": "bearer",
            "summary": "Cascade-delete by source key",
        },
        {
            "method": "POST",
            "path": "/v1/memories/evolve",
            "auth": "bearer",
            "summary": "Manual System 2 evolution (ultra mode, else 409)",
        },
        {
            "method": "POST",
            "path": "/v1/memories/sweep",
            "auth": "bearer",
            "summary": "Manual cross-domain sweep (ultra mode, else 409)",
        },
        {
            "method": "POST",
            "path": "/v1/memories/graph/build",
            "auth": "bearer",
            "summary": "Manual Kuzu graph backfill (graph enabled, else 409)",
        },
        {
            "method": "GET",
            "path": "/v1/archives/text?uri=<s3_uri_or_key>",
            "auth": "bearer",
            "summary": "Ownership-verified S3 Markdown provenance read",
        },
        {
            "method": "POST",
            "path": "/v1/webhooks/memos",
            "auth": "bearer_or_query_token",
            "summary": "Per-user Memos 26.x incremental webhook",
        },
    ]


def build_guide_payload(
    *,
    base_url: str,
    version: str,
    mcp_tools: list[dict[str, Any]],
) -> dict[str, Any]:
    """Build the structured JSON representation for GET /guide?format=json (zero secrets)."""
    return {
        "service": "personal-memory",
        "version": version,
        "base_url": base_url,
        "endpoints": build_discovery_card(base_url=base_url, version=version)["endpoints"],
        "auth": {
            "header": "Authorization: Bearer <YOUR_TOKEN>",
            "multi_tenant_model": (
                "Server-side TokenPolicy enforces owners, read_domains, and write_domains allowlists."
            ),
            "status_codes": {
                "401": "Missing or invalid Bearer token / webhook signature",
                "403": "Token lacks permission for target owner, domain, memos_creator, or S3 archive",
                "404": "Target memory_id not found",
                "409": (
                    "Precondition not met (evolve/sweep requires HY_MEMORY_MODE=ultra; "
                    "graph/build requires HY_MEMORY_ENABLE_GRAPH=true)"
                ),
                "422": (
                    "Request schema or validation error (e.g. invalid anker_voice payload "
                    "or conflicting text + extracted_facts)"
                ),
                "503": "Optional S3/MinIO archive storage is not configured or unreachable",
            },
        },
        "mcp": {
            "transport": "streamable-http",
            "url": f"{base_url}/mcp",
            "client_config": {
                "mcpServers": {
                    "personal-memory": {
                        "url": f"{base_url}/mcp",
                        "headers": {"Authorization": "Bearer <YOUR_TOKEN>"},
                    }
                }
            },
            "tool_count": len(mcp_tools),
            "tools": mcp_tools,
        },
        "rest": {
            "base_url": f"{base_url}/v1",
            "docs": f"{base_url}/docs",
            "redoc": f"{base_url}/redoc",
            "openapi": f"{base_url}/openapi.json",
            "memos_webhook_url": f"{base_url}/v1/webhooks/memos?token=<MEMOS_TOKEN>",
            "endpoints": _rest_endpoint_catalog(),
            "anker_voice_schema": {
                "required": ["source_ref", "recorded_at", "recording_kind", "title", "summary"],
                "recording_kind_enum": ["solo_memo", "dialogue", "meeting"],
                "optional": [
                    "participants",
                    "my_points",
                    "other_points",
                    "decisions_and_todos",
                    "key_quotes",
                    "tags",
                    "raw_ref",
                ],
                "speaker_attribution_rule": (
                    "Put ONLY owner statements in my_points and prefix other speakers in other_points."
                ),
            },
        },
    }


def _format_tool_params(params: list[dict[str, Any]]) -> str:
    if not params:
        return "*(none)*"
    return ", ".join(f"`{p['name']}{'*' if p['required'] else ''}`" for p in params)


def _pretty_json(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=2)


def render_guide_markdown(
    *,
    base_url: str,
    version: str,
    mcp_tools: list[dict[str, Any]],
) -> str:
    """Render the zero-secret, self-contained Markdown integration guide (for /guide and /llms.txt)."""
    mcp_config_json = _pretty_json(
        {
            "mcpServers": {
                "personal-memory": {
                    "url": f"{base_url}/mcp",
                    "headers": {"Authorization": "Bearer <YOUR_TOKEN>"},
                }
            }
        }
    )

    save_raw_json = _pretty_json(
        {
            "source_type": "manual",
            "source_ref": "chat:2026-08-24-01",
            "domain": "thought",
            "text": "Decided to prioritize lightweight SQLite tools.",
            "tags": ["tooling"],
            "language": "zh-Hans",
        }
    )
    save_extracted_json = _pretty_json(
        {
            "source_type": "agent",
            "source_ref": "agent:summary-01",
            "domain": "thought",
            "extracted_facts": ["偏好浅烘手冲咖啡", "每周慢跑两次"],
            "language": "zh-Hans",
        }
    )
    save_voice_json = _pretty_json(
        {
            "source_type": "anker_voice",
            "source_ref": "lark:minute:<minute_token>",
            "domain": "voice",
            "voice_payload": {
                "source_ref": "lark:minute:<minute_token>",
                "recorded_at": "2026-10-13T08:49:54+08:00",
                "recording_kind": "dialogue",
                "title": "主题标题",
                "summary": "1-3句摘要",
                "participants": ["我", "对方"],
                "my_points": ["仅填写本人的观点/感受/决定"],
                "other_points": ["对方: 仅填写他人观点并标明说话人"],
                "decisions_and_todos": ["具体结论或待办"],
                "tags": ["topic"],
                "raw_ref": {
                    "provider": "s3",
                    "doc_token": "voice/2026/10/demo.md",
                    "url": "s3://personal-memory/voice/2026/10/demo.md",
                },
            },
        }
    )
    search_json = _pretty_json(
        {
            "query": "最近在关注哪些硬件或工具计划？",
            "domains": ["thought", "voice"],
            "limit": 8,
            "intention_limit": 5,
            "created_after": "2026-08-01T00:00:00+08:00",
            "search_mode": "default",
        }
    )
    list_json = _pretty_json(
        {
            "layers": ["l2_fact", "l6_schema"],
            "statuses": ["active"],
            "with_evolution": True,
            "limit": 20,
        }
    )

    tool_rows = [
        f"| `{tool['name']}` | {_format_tool_params(tool['parameters'])} | {tool['description'].replace('|', '\\|')} |"
        for tool in mcp_tools
    ]
    tools_table = "\n".join(tool_rows) if tool_rows else "| *(MCP disabled on this instance)* | - | - |"

    lines = [
        f"# Personal Memory Service Integration Guide (v{version})",
        "",
        "> Self-hosted multi-tenant personal cognitive memory service (`owner` + `domain` isolation)",
        "> exposing **Streamable HTTP MCP** (`/mcp`) for AI agents and **HTTP REST API** (`/v1/*`)",
        "> for backends & scripts.",
        ">",
        f"> Base URL: `{base_url}` | Discovery: `{base_url}/` | JSON Guide: `{base_url}/guide?format=json`"
        f" | OpenAPI: `{base_url}/docs`",
        "",
        "---",
        "",
        "## 1. Authentication & Multi-Tenant Policy (认证与权限模型)",
        "",
        "- **Header**: Every `/v1/*` and `/mcp` call requires `Authorization: Bearer <YOUR_TOKEN>`",
        "  (`GET /`, `/guide`, `/llms.txt`, and `/health` are unauthenticated).",
        "- **Server-side Isolation**: Each token is bound to `owners`, `read_domains`, and `write_domains`",
        "  allowlists (e.g., `owner=\"user:scarleast\"`, domains `thought`, `voice`, `work`, `health`,",
        "  `finance`, `emotion_private`). Single-owner tokens auto-resolve `owner` when omitted.",
        "- **HTTP Status Contract**:",
        "  - `401 Unauthorized` — Missing/invalid Bearer token or Standard Webhooks signature.",
        "  - `403 Forbidden` — Caller lacks permission for target `owner`, `domain`, `memos_creator`, or S3 archive.",
        "  - `404 Not Found` — Targeted `memory_id` does not exist.",
        "  - `409 Conflict` — Precondition not met (`evolve`/`sweep` require `HY_MEMORY_MODE=ultra`;",
        "    `graph/build` requires `HY_MEMORY_ENABLE_GRAPH=true`).",
        "  - `422 Unprocessable Entity` — Validation error (invalid `anker_voice` schema or conflicting",
        "    `text` + `extracted_facts`).",
        "  - `503 Service Unavailable` — Optional S3/MinIO archive storage is unconfigured or unreachable.",
        "",
        "---",
        "",
        f"## 2. AI Agent Integration — Streamable HTTP MCP (`{base_url}/mcp`)",
        "",
        "Add this entry to your MCP client config (e.g. `~/.gemini/config/mcp_config.json`),",
        "replacing `<YOUR_TOKEN>` with your issued Bearer token:",
        "",
        "```json",
        mcp_config_json,
        "```",
        "",
        f"### Mounted MCP Tools ({len(mcp_tools)} tools, `*` = required)",
        "",
        "| Tool | Parameters | Description |",
        "| --- | --- | --- |",
        tools_table,
        "",
        "### Common Agent Call Patterns (常用调用模式)",
        "",
        "1. **Save raw text (`memory_save`)**:",
        "```json",
        save_raw_json,
        "```",
        "",
        "2. **Save pre-extracted facts directly (`memory_save` with `extracted_facts`, bypasses LLM extraction,**",
        "   **mutually exclusive with `text`/`voice_payload`)**:",
        "```json",
        save_extracted_json,
        "```",
        "",
        "3. **Save structured Anker voice record (`memory_save` with `source_type=\"anker_voice\"`)**:",
        "```json",
        save_voice_json,
        "```",
        "",
        "4. **Recall with time / intention / agentic controls (`memory_search`)**:",
        "```json",
        search_json,
        "```",
        "",
        "5. **Inspect engine layers & evolution chains (`memory_list`)**:",
        "```json",
        list_json,
        "```",
        "",
        "6. **Profile, observability & cross-host S3 provenance recall**:",
        "   - `memory_profile()` -> L0 personal profile & basic info (zero LLM cost).",
        "   - `memory_stats()` -> Policy-scoped governance & engine counts.",
        "   - `memory_recent_history(limit=20)` / `memory_history(memory_id=\"<id>\")` -> Mutation history.",
        "   - `memory_get_archive(uri=\"s3://personal-memory/voice/...\")` -> Owned Markdown archive recall.",
        "",
        "---",
        "",
        f"## 3. Backend / Script Integration — HTTP REST API (`{base_url}/v1/*`)",
        "",
        f"- Interactive docs: [Swagger UI]({base_url}/docs) | [ReDoc]({base_url}/redoc)",
        f"  | [OpenAPI JSON]({base_url}/openapi.json)",
        "",
        "### Quick `curl` Examples",
        "",
        "```bash",
        "# Ingest a memory",
        f'curl -sS -X POST "{base_url}/v1/memories/ingest" \\',
        '  -H "Authorization: Bearer <YOUR_TOKEN>" \\',
        '  -H "Content-Type: application/json" \\',
        '  -d \'{"source_type":"manual","source_ref":"api/note-1","domain":"thought","text":"Weekend hike."}\'',
        "",
        "# Semantic search (supports limit/top_k, intention_limit, created_after, layers, search_mode)",
        f'curl -sS -X POST "{base_url}/v1/memories/search" \\',
        '  -H "Authorization: Bearer <YOUR_TOKEN>" \\',
        '  -H "Content-Type: application/json" \\',
        '  -d \'{"query":"weekend plan","domains":["thought","voice"],"limit":5,"intention_limit":3}\'',
        "",
        "# List memories (add layers/statuses/with_evolution=true for engine-layer view)",
        f'curl -sS "{base_url}/v1/memories?domain=thought&limit=20" \\',
        '  -H "Authorization: Bearer <YOUR_TOKEN>"',
        "",
        "# Personal profile, stats & history",
        f'curl -sS "{base_url}/v1/memories/profile" -H "Authorization: Bearer <YOUR_TOKEN>"',
        f'curl -sS "{base_url}/v1/memories/stats" -H "Authorization: Bearer <YOUR_TOKEN>"',
        f'curl -sS "{base_url}/v1/memories/history?limit=20" -H "Authorization: Bearer <YOUR_TOKEN>"',
        "",
        "# Ownership-verified S3 archive text retrieval",
        f'curl -sS -G "{base_url}/v1/archives/text" \\',
        '  -H "Authorization: Bearer <YOUR_TOKEN>" \\',
        '  --data-urlencode "uri=s3://personal-memory/voice/2026/10/demo.md"',
        "```",
        "",
        "### Python `httpx` Example",
        "",
        "```python",
        "import httpx",
        "",
        f'BASE_URL = "{base_url}"',
        'HEADERS = {"Authorization": "Bearer <YOUR_TOKEN>"}',
        "",
        "with httpx.Client(base_url=BASE_URL, headers=HEADERS, timeout=30.0) as client:",
        "    ingested = client.post(",
        '        "/v1/memories/ingest",',
        '        json={"source_type": "manual", "source_ref": "py/1", "text": "Prefer pour-over coffee."},',
        "    ).json()",
        "    recalled = client.post(",
        '        "/v1/memories/search",',
        '        json={"query": "coffee preference", "domains": ["thought"], "limit": 5},',
        "    ).json()",
        '    profile = client.get("/v1/memories/profile").json()',
        "```",
        "",
        "### `anker_voice` Structured Payload Summary",
        "",
        "- **Required**: `source_ref`, `recorded_at` (ISO-8601), `recording_kind`",
        "  (`solo_memo` | `dialogue` | `meeting`), `title`, `summary`.",
        "- **Optional**: `participants`, `my_points` (owner viewpoints only), `other_points`",
        "  (prefixed with speaker name/role), `decisions_and_todos`, `key_quotes`, `tags`,",
        "  `raw_ref` (`{\"provider\": \"s3\", \"doc_token\": \"<key>\", \"url\": \"s3://...\"}`).",
        "",
        "### Memos `26.x` Per-User Webhook",
        "",
        "Configure in Memos **Settings -> Webhooks** (supports `Authorization: Bearer <MEMOS_TOKEN>` or",
        "`?token=` query auth + optional Standard Webhooks `whsec_` signature verification; server strictly",
        "enforces `memo.creator == token.memos_creator`):",
        "",
        "```text",
        f"POST {base_url}/v1/webhooks/memos?token=<MEMOS_TOKEN>",
        "```",
        "",
    ]
    return "\n".join(lines)
