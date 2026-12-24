# Design: Personal Memory Service v1

## Context

See [proposal.md](./proposal.md) for motivation and capability scope.

This is a greenfield standalone repository (`/home/weipeiru/projects/personal-memory`) deployed as a single Docker container on the same LXC host as self-hosted Memos and the unified LLM gateway `magpie`, exposed over HTTPS via Traefik.

Live endpoint verification completed prior to design established two concrete external constraints:
1. **Magpie (`https://magpie.gaficat.cn/v1`)**: OpenAI-compatible gateway. `zhipu/embedding-3` returns **2048** dimensions by default (`0.37s`) and also accepts `dimensions=1024`; `deepseek-flash` completes structured JSON fact extraction in ~`1.1s`.
2. **Memos (`https://memos.gaficat.cn`)**: Running Memos **`26.11.3`** (`INSTANCE_ACCESS_MODE_PRIVATE`). Legacy `/api/v1/*` routes return `410 Gone`; current REST routes live under `/api/*` (`GET /api/auth/me`, `GET /api/memos`, `GET /api/users/{username}/webhooks`). User identifiers are string resource names (`users/<username>`, e.g., `users/scarleast`), and memo identifiers are `memos/<uid>`.

## Goals / Non-Goals

**Goals:**
- Provide a clean, lightweight FastAPI + Streamable HTTP MCP + CLI service wrapping `hy-memory` (`mode="pro"`).
- Guarantee strict multi-tenant isolation (`owner` + `domain`) enforced server-side via Bearer Token policies, ready to onboard partner and family members with configuration changes only.
- Persist every ingested source payload in SQLite (`ingestion_records`) so embedding swaps (e.g., migrating off `zhipu/embedding-3`), routing rule upgrades, or `hy-memory` mode upgrades (`pro` -> `ultra`) can be executed via one-command `replay` without re-scraping Memos or Lark.
- Keep Phase 1 deployment dead-simple: single Docker container, single mounted `./data/` volume (`app.db` + `chroma/`), zero external DB/broker dependencies.

**Non-Goals:**
- No web admin UI or frontend build pipeline in v1 (all inspection/correction runs via MCP, HTTP API, or CLI).
- No automatic LLM-based domain classification in v1 (only the pluggable `DomainRouter` seam and default source mapping).
- No direct `emotion-store` integration or finance/health digest schedulers in v1 (v1 establishes the stable HTTP + Token policy contract they will consume in Phase 2/3).
- No raw hour-long audio transcription storage inside `personal-memory` (Lark remains the raw transcript archive; `personal-memory` stores analyzed payloads and `raw_ref` pointers).

## Architecture Overview

```text
  [External Clients & Ingestors]
    Memos 26.x Webhook ----+
    Memos Backfill CLI ----+
    AGY (Streamable MCP) --+--> HTTPS (Traefik)
    Future emotion-store --+         |
                                     v
  +====================================================================+
  |                personal-memory (FastAPI Container)                 |
  |                                                                    |
  |  [Transport Layer]                                                 |
  |   * /v1/memories/* , /v1/sources/*   (REST Router)                 |
  |   * /v1/webhooks/memos               (Memos Webhook Router)        |
  |   * /mcp                             (Streamable HTTP MCP)         |
  |   * CLI: personal-memory <cmd>       (Typer / Click)               |
  |                                                                    |
  |  [Governance & Application Services]                               |
  |   * AuthPolicyService  : Bearer Token -> TokenPolicy allowlist     |
  |   * DomainRouter       : Pluggable source/tag -> domain resolver   |
  |   * VoiceNormalizer    : anker_voice JSON -> speaker-clear text    |
  |   * MemoryGateway      : Idempotency, archive, engine calls, audit |
  |   * ReplayService      : Rebuild engine index from SQLite archive  |
  |                                                                    |
  |  [Engine Adapter]                                                  |
  |   * HyMemoryAdapter    : Wraps HyMemoryClient (mode="pro")         |
  |                          hy_user_id = owner, hy_agent_id = domain  |
  +====================================================================+
                     |                               |
                     v                               v
        [magpie.gaficat.cn/v1]              [./data/ Single Volume]
        * LLM: deepseek-flash               * app.db (SQLite + WAL)
        * Embed: zhipu/embedding-3 (2048)   * chroma/ (ChromaDB)
```

## Decisions

### 1. Namespace Mapping onto Hy-Memory Native Scopes
- **Decision**: Map `owner` -> `hy_user_id` and `domain` -> `hy_agent_id` in `HyMemoryClient` (`add` / `search` / `delete`).
- **Rationale**: Hy-Memory natively enforces `user_ids` and `agent_ids` filtering at the vector/metadata store layer before Top-K selection. Using native partition keys guarantees physical/logical isolation between owners (`user:scarleast`, `user:partner`, `space:couple_1`) and allows multi-domain search within an owner (`agent_ids=["thought", "voice"]`) without post-hoc filtering leaks.
- **Alternatives Considered**:
  - *Single `user_id` with metadata tags only*: Riskier for multi-tenant isolation and easier to misconfigure during future `emotion-store` shared-space queries.

### 2. SQLite Governance Store + Chroma Vector Store in Single `./data/` Volume
- **Decision**: Store governance metadata (`ingestion_records`, `memory_links`, `audit_logs`) in SQLite (WAL mode) at `./data/app.db`, and configure Hy-Memory's vector store to persist Chroma at `./data/chroma/` (and Hy-Memory internal SQLite metadata under `./data/hy_memory/`).
- **Rationale**: Matches the single-LXC self-hosted footprint; atomic LXC/directory backup covers 100% of state; zero extra containers to operate during validation.
- **Alternatives Considered**:
  - *PostgreSQL + Qdrant*: Better for high-concurrency multi-node workloads, unnecessary operational overhead for personal/family traffic in v1. Can be swapped later via `replay` since `ingestion_records` holds the canonical archive.

### 3. Configuration-Driven Token Policies (`tokens.yaml` / JSON env)
- **Decision**: Define API tokens and their policies in a gitignored config file mounted into the container (e.g., `./config/tokens.yaml`, with an example template committed in-repo). Each entry specifies `token_id`, `secret_hash` (or constant-time compared secret), `owners`, `read_domains`, `write_domains`, and optional `memos_creator` binding (e.g., `users/scarleast`).
- **Rationale**: Adding a partner, family member, or `emotion-store` client requires editing one config entry and restarting/reloading—no auth UI or user registration flow needed in v1.
- **Schema Example**:
  ```yaml
  tokens:
    - id: agy-scarleast
      secret: "${TOKEN_AGY_SCARLEAST}"
      owners: ["user:scarleast"]
      read_domains: ["thought", "voice", "work", "health", "finance", "emotion_private"]
      write_domains: ["thought", "voice", "work", "health", "finance"]
    - id: memos-scarleast
      secret: "${TOKEN_MEMOS_SCARLEAST}"
      owners: ["user:scarleast"]
      read_domains: []
      write_domains: ["thought"]
      memos_creator: "users/scarleast"
  ```

### 4. Durable Archive Schema for Idempotency, Cascade Delete, and Replay
- **Decision**: Maintain three lightweight SQLite tables:
  1. `ingestion_records`: `id`, `owner`, `domain`, `source_type`, `source_ref`, `content_hash`, `raw_payload_json`, `normalized_text`, `metadata_json`, `status` (`active` | `deleted`), `recorded_at`, `created_at`, `updated_at`. Unique constraint on `(owner, source_type, source_ref)`.
  2. `memory_links`: `id`, `ingestion_record_id`, `owner`, `domain`, `hy_memory_id`, `created_at`. Maps each archived source record to the zero or more Hy-Memory IDs created during extraction so source updates and deletes can cleanly cascade.
  3. `audit_logs`: `id`, `timestamp`, `token_id`, `action` (`ingest` | `search` | `update` | `delete` | `delete_source` | `replay`), `owner`, `domains_json`, `source_ref`, `query_preview`, `memory_ids_json`, `status`, `latency_ms`.
- **Rationale**: Hy-Memory's `add()` may extract multiple atomic facts (multiple IDs) from a single Memo or voice analysis. Explicitly tracking `ingestion_record_id -> [hy_memory_id]` guarantees accurate cascade deletion and clean updates when a Memo is edited or deleted.

### 5. Embedding Dimensions Default to Verified 2048
- **Decision**: Configure `MEMORY_EMBEDDING_DIMS=2048` to match `zhipu/embedding-3`'s default output via `magpie`, avoiding reliance on whether `hy-memory`'s OpenAI embedder wrapper passes an optional `dimensions` override.
- **Rationale**: Verified live (`2048` dims in `0.37s`). When migrating to a different embedding model later, the operator updates `.env`, wipes `./data/chroma/`, and runs `personal-memory replay`.

### 6. Memos 26.x Webhook Compatibility & Security
- **Decision**: Support Memos `26.x` user-scoped webhooks (`POST /v1/webhooks/memos`) authenticated via Bearer Token (or optional `?token=` query fallback if Memos UI doesn't allow custom Authorization headers on webhooks, plus optional Standard Webhooks `whsec_` signature verification). Normalize both `memo.create` / `memos.memo.created` style `activityType` values and inspect `memo.state` (`NORMAL` vs `ARCHIVED`) and `memo.creator` (`users/<username>`).
- **Rationale**: Memos UI webhook forms historically only accept a URL (without custom headers), so supporting both `Authorization: Bearer <token>` and a dedicated per-user webhook secret token in path/header/query ensures practical compatibility with Memos `26.11.3` while keeping strict server-side `owner` + `memos_creator` enforcement.

### 7. Async FastAPI + Synchronous Hy-Memory SDK Bridge
- **Decision**: Wrap `HyMemoryClient` calls behind a dedicated `HyMemoryAdapter` interface and offload blocking SDK calls via `asyncio.to_thread` (with a per-owner write lock or serialized SQLite write transaction) so FastAPI and Streamable HTTP MCP never block the event loop.
- **Rationale**: Keeps the FastAPI event loop responsive for concurrent health checks/MCP pings, prevents SQLite `database is locked` contention during batch backfills, and makes the entire governance/API/MCP layer 100% unit-testable with an in-memory `FakeMemoryEngine` without calling Magpie or Chroma in CI/tests.

### 8. Package Layout
```text
personal-memory/
  pyproject.toml
  Dockerfile
  docker-compose.yml
  docs/
    live-testing-handbook.md   # User-run live test guide for Memos & Anker voice
  config/
    tokens.example.yaml
  src/
    personal_memory/
      config.py          # Pydantic Settings (.env + tokens.yaml loader)
      auth.py            # TokenPolicy & FastAPI/MCP auth dependencies
      db.py              # SQLite schema & repositories (archive, links, audit)
      router.py          # Pluggable DomainRouter interface + DefaultSourceRouter
      engine.py          # MemoryEngine protocol + HyMemoryAdapter + FakeMemoryEngine
      voice.py           # Anker voice schema & speaker-attributed normalizer
      service.py         # MemoryGateway (ingest, search, list, update, delete, replay)
      memos_client.py    # Memos 26.x REST client (/api/auth/me, /api/memos)
      api.py             # FastAPI app (/health, /v1/memories/*, /v1/webhooks/memos)
      mcp_server.py      # Streamable HTTP MCP mounted at /mcp
      cli.py             # Typer CLI (backfill, replay, search, list, update, delete)
  tests/
```

## Risks / Trade-offs

- **[Hy-Memory SDK return structure variance]** `hy-memory` `add()` may return created memory IDs in different keys across 2.0.x patch releases, or `search()` may group results by memory channel (`facts`, `summaries`, etc.). -> **Mitigation**: Isolate all SDK interaction inside `HyMemoryAdapter`, verify actual SDK payloads with a live smoke test during implementation, and gracefully normalize returned IDs and channel structures.
- **[Memos 26.11.3 webhook header/payload specifics]** Memos UI may not support custom `Authorization` headers on webhook URLs, and `activityType` naming can vary across 26.x releases. -> **Mitigation**: Support Bearer header and webhook token query/path auth; log raw webhook envelope on unknown event types and verify against a real test webhook from `https://memos.gaficat.cn` during implementation.
- **[Chroma / SQLite write contention during large backfill or replay]** Running concurrent ingestion against local SQLite + Chroma could cause lock contention. -> **Mitigation**: Enable SQLite WAL mode with busy timeout, process backfill/replay sequentially (with configurable rate pacing), and serialize engine mutations via an async lock.
- **[Future embedding swap requires downtime or full rebuild]** Swapping `zhipu/embedding-3` invalidates existing Chroma vectors. -> **Mitigation**: `ingestion_records` stores every original input; `personal-memory replay --rebuild` cleanly rebuilds the vector store from SQLite without external API re-fetches.

## Deployment & Rollback Plan

- **Deployment**:
  1. Build Docker image on LXC host with `docker compose up -d`.
  2. Mount `./data:/app/data` and `./config/tokens.yaml:/app/config/tokens.yaml:ro`.
  3. Configure Traefik router labels for HTTPS (e.g., `memory.gaficat.cn`) forwarding `/v1/*`, `/mcp`, and `/health` to container port `8000`.
  4. Follow `docs/live-testing-handbook.md` to run user-executed live verification once real test data is prepared (Memos backfill + webhook create/update/archive/delete checks, and Anker 录音豆 analysis -> MCP `memory_save` -> `memory_search` checks).
- **Rollback / Recovery**:
  - Snapshot `./data/` before upgrades. If Chroma index corrupts or an upgrade misbehaves, restore `./data/` or wipe `./data/chroma/` and run `personal-memory replay`.
