"""Unit and integration tests for self-describing zero-secret guide & discovery endpoints."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from personal_memory.api import create_app
from personal_memory.auth import AuthPolicyService, TokenPolicy
from personal_memory.db import GovernanceStore
from personal_memory.engine import FakeMemoryEngine
from personal_memory.service import IngestionInput, MemoryGateway

SECRET_AGY = "super-secret-agy-token-do-not-leak-98765"
SECRET_MEMOS = "super-secret-memos-token-do-not-leak-54321"
SECRET_WHSEC = "whsec_c3VwZXItc2VjcmV0LXdob29rLWtleQ=="
PRIVATE_MEMORY_TEXT = "Ultra private user diary entry that must never appear in guide."

EXPECTED_MCP_TOOLS = {
    "memory_save",
    "memory_search",
    "memory_list",
    "memory_update",
    "memory_delete",
    "memory_delete_by_source",
    "memory_profile",
    "memory_evolve",
    "memory_stats",
    "memory_history",
    "memory_recent_history",
    "memory_get_archive",
}


@pytest.fixture()
def guide_client(tmp_path: Path):
    store = GovernanceStore(tmp_path / "guide.db")
    engine = FakeMemoryEngine()
    gateway = MemoryGateway(store=store, engine=engine)
    policy = TokenPolicy(
        id="agy-scarleast",
        secret=SecretStr(SECRET_AGY),
        owners=("user:scarleast",),
        read_domains=("thought", "voice"),
        write_domains=("thought", "voice"),
    )
    memos_policy = TokenPolicy(
        id="memos-scarleast",
        secret=SecretStr(SECRET_MEMOS),
        owners=("user:scarleast",),
        read_domains=(),
        write_domains=("thought",),
        memos_creator="users/scarleast",
        webhook_secret=SecretStr(SECRET_WHSEC),
    )
    auth_service = AuthPolicyService([policy, memos_policy])

    # Seed private user memory to verify guide endpoints never leak stored data
    import asyncio

    asyncio.run(
        gateway.ingest(
            policy,
            IngestionInput(
                source_type="manual",
                source_ref="private/1",
                text=PRIVATE_MEMORY_TEXT,
            ),
        )
    )

    app = create_app(gateway=gateway, auth_service=auth_service, enable_mcp=True)
    with TestClient(app) as client:
        yield client
    store.close()


def test_discovery_and_guide_endpoints_are_unauthenticated(guide_client: TestClient) -> None:
    root = guide_client.get("/")
    assert root.status_code == 200
    card = root.json()
    assert card["service"] == "personal-memory"
    assert "version" in card
    assert card["auth"] == "Bearer token required for /v1/* and /mcp"
    for key in ("guide", "llms_txt", "docs", "redoc", "openapi", "health", "mcp"):
        assert key in card["endpoints"]

    md_resp = guide_client.get("/guide")
    assert md_resp.status_code == 200
    assert md_resp.headers["content-type"].startswith("text/markdown")
    assert "## 1. Authentication" in md_resp.text
    assert "## 2. AI Agent Integration" in md_resp.text
    assert "## 3. Backend / Script Integration" in md_resp.text

    json_resp = guide_client.get("/guide", params={"format": "json"})
    assert json_resp.status_code == 200
    assert json_resp.headers["content-type"].startswith("application/json")
    jdata = json_resp.json()
    assert jdata["service"] == "personal-memory"
    assert jdata["mcp"]["tool_count"] == 12

    llms_resp = guide_client.get("/llms.txt")
    assert llms_resp.status_code == 200
    assert llms_resp.headers["content-type"].startswith("text/markdown")
    assert llms_resp.text == md_resp.text


def test_guide_content_negotiation_accept_header(guide_client: TestClient) -> None:
    # Accept: application/json -> JSON
    as_json = guide_client.get("/guide", headers={"Accept": "application/json"})
    assert as_json.status_code == 200
    assert as_json.headers["content-type"].startswith("application/json")
    assert as_json.json()["service"] == "personal-memory"

    # Browser Accept header including text/html -> Markdown (not JSON)
    as_browser = guide_client.get("/guide", headers={"Accept": "text/html,application/json"})
    assert as_browser.status_code == 200
    assert as_browser.headers["content-type"].startswith("text/markdown")

    # Explicit ?format=markdown overrides Accept: application/json
    override_md = guide_client.get("/guide?format=markdown", headers={"Accept": "application/json"})
    assert override_md.status_code == 200
    assert override_md.headers["content-type"].startswith("text/markdown")


def test_forwarded_headers_render_external_https_urls(guide_client: TestClient) -> None:
    fwd_headers = {
        "X-Forwarded-Proto": "https",
        "X-Forwarded-Host": "memory.gaficat.cn",
    }

    root = guide_client.get("/", headers=fwd_headers)
    assert root.status_code == 200
    assert root.json()["endpoints"]["mcp"] == "https://memory.gaficat.cn/mcp"
    assert root.json()["endpoints"]["guide"] == "https://memory.gaficat.cn/guide"
    assert root.json()["endpoints"]["llms_txt"] == "https://memory.gaficat.cn/llms.txt"

    md = guide_client.get("/guide", headers=fwd_headers)
    assert md.status_code == 200
    assert "https://memory.gaficat.cn/mcp" in md.text
    assert "https://memory.gaficat.cn/v1/memories/ingest" in md.text
    assert "https://memory.gaficat.cn/v1/webhooks/memos?token=<MEMOS_TOKEN>" in md.text

    jdata = guide_client.get("/guide?format=json", headers=fwd_headers).json()
    assert jdata["base_url"] == "https://memory.gaficat.cn"
    assert jdata["mcp"]["url"] == "https://memory.gaficat.cn/mcp"
    assert jdata["mcp"]["client_config"]["mcpServers"]["personal-memory"]["url"] == "https://memory.gaficat.cn/mcp"

    llms = guide_client.get("/llms.txt", headers=fwd_headers)
    assert llms.status_code == 200
    assert "https://memory.gaficat.cn/mcp" in llms.text


def test_all_12_mcp_tools_dynamically_introspected_and_zero_secrets_leaked(guide_client: TestClient) -> None:
    md_text = guide_client.get("/guide").text
    llms_text = guide_client.get("/llms.txt").text
    json_resp = guide_client.get("/guide?format=json")
    json_raw = json_resp.text
    jdata = json_resp.json()
    root_raw = guide_client.get("/").text

    # All 12 MCP tools appear dynamically in both Markdown and JSON guide outputs
    json_tool_names = {tool["name"] for tool in jdata["mcp"]["tools"]}
    assert json_tool_names == EXPECTED_MCP_TOOLS
    for tool_name in EXPECTED_MCP_TOOLS:
        assert f"`{tool_name}`" in md_text
        assert f"`{tool_name}`" in llms_text

    # Verify parameter introspection (e.g. memory_search requires query; memory_save has extracted_facts)
    by_name = {tool["name"]: tool for tool in jdata["mcp"]["tools"]}
    assert "query" in by_name["memory_search"]["required"]
    save_param_names = {p["name"] for p in by_name["memory_save"]["parameters"]}
    assert {"source_type", "source_ref", "text", "extracted_facts", "voice_payload", "language"} <= save_param_names

    # STRICT SECURITY: Zero secrets, token IDs, or private user memory contents leaked
    for body in (root_raw, md_text, llms_text, json_raw):
        assert SECRET_AGY not in body
        assert SECRET_MEMOS not in body
        assert SECRET_WHSEC not in body
        assert PRIVATE_MEMORY_TEXT not in body
        assert "agy-scarleast" not in body
        assert "memos-scarleast" not in body
