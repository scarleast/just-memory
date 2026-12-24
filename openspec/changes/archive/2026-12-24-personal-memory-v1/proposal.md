# Proposal: Personal Memory Service v1

## Why

Personal notes (self-hosted Memos), voice transcripts (Anker 录音豆 analyzed via AGY + `lark-cli`), and downstream AI applications (AGY today, `emotion-store` and health/finance summaries next) currently live in isolated silos with no shared cross-time cognitive memory. Building a standalone, self-hosted **Personal Memory Service** on top of Tencent Hunyuan's `hy-memory` Python SDK separates long-lived personal cognitive memory from any single product repository, while enforcing strict multi-tenant isolation (`owner` / `domain`) and full rebuildability from day one.

## What Changes

- Initialize the standalone `personal-memory` Python 3.12 (`uv`) + FastAPI + Docker service designed to run alongside Memos and `magpie` on the same LXC host behind Traefik HTTPS.
- Integrate `hy-memory` (`mode="pro"`) routed through the unified OpenAI-compatible gateway `https://magpie.gaficat.cn/v1` using `deepseek-flash` (memory extraction) and `zhipu/embedding-3` (verified 2048 default dimensions), backed by a single-volume `./data/` store (`SQLite` + `Chroma`).
- Introduce a thin governance layer enforcing multi-tenant isolation (`owner -> hy_user_id`, `domain -> hy_agent_id`), Bearer Token read/write domain allowlists, pluggable `DomainRouter` (default source-based routing in v1), durable `ingestion_records` archiving, `(owner, source_type, source_ref)` idempotency & cascade deletion, and one-command `replay` for future embedding swaps or routing upgrades.
- Expose dual consumption interfaces: HTTP REST API (`/v1/memories/*`) and remote Streamable HTTP MCP (`/mcp`) for AGY, plus CLI operational commands (no web UI in v1).
- Implement Phase 1 ingestion pipelines for **Memos `26.11.3`** (verified `/api/...` REST endpoints, per-user Token + `creator` enforcement, one-time backfill + real-time webhook) and **Anker 录音豆 (`anker_voice`)** structured analysis payloads (`solo_memo` / `dialogue` / `meeting` with speaker separation and Lark `raw_ref` pointers), along with a dedicated live-testing handbook (`docs/live-testing-handbook.md`) for user-run verification against real Memos webhooks and voice recordings.

## Capabilities

### New Capabilities

- `memory-governance`: Multi-tenant owner/domain isolation over Hy-Memory, Bearer Token read/write policy allowlists, pluggable domain routing, durable ingestion archive, idempotent source tracking, audit logging, and full index replay/rebuild.
- `memory-interfaces`: Authenticated HTTP REST API, remote Streamable HTTP MCP server for AI clients (AGY), and operational CLI commands for inspecting, updating, deleting, backfilling, and replaying memories.
- `memos-ingestion`: Multi-tenant Memos (`26.x` `/api/...`) historical backfill and incremental webhook ingestion with strict per-user creator verification, content-hash idempotency, and deletion cascade.
- `voice-ingestion`: Structured ingestion protocol and text normalization for analyzed Anker 录音豆 (`anker_voice`) recordings separating self vs. other viewpoints while preserving recording timestamps and Lark原文 reference pointers.

### Modified Capabilities

<!-- None: greenfield repository with no pre-existing specs -->

## Impact

- **New Repository**: `/home/weipeiru/projects/personal-memory` (`pyproject.toml`, `src/personal_memory/`, `tests/`, `docs/live-testing-handbook.md`, `Dockerfile`, `docker-compose.yml`).
- **External Integrations (Verified Live)**:
  - `https://magpie.gaficat.cn/v1` (`zhipu/embedding-3` at 2048 dims, `deepseek-flash`).
  - `https://memos.gaficat.cn` (Memos `26.11.3`, REST `/api/auth/me`, `/api/memos`, `/api/users/{username}/webhooks`).
  - AGY via remote Streamable HTTP MCP (`/mcp`).
- **Downstream Compatibility**: Establishes the stable multi-tenant HTTP API and Token policy boundary that `emotion-store` (solo private + shared couple space) and future finance/health weekly digest jobs will integrate against in Phase 2/3 without coupling to personal source pipelines.
