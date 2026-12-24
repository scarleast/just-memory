# Personal Memory Service

A standalone, self-hosted personal cognitive memory service built on Python 3.12 (`uv`), FastAPI, and Tencent Hunyuan's `hy-memory` SDK (`mode="pro"`). It ingests personal notes (Memos `26.x`) and Anker 录音豆 voice recordings (using Feishu Minutes strictly as a temporary raw `.ogg` audio relay, AGY native audio analysis, and MinIO/S3 paired `.md` + `.ogg` provenance archiving), enforces strict multi-tenant `owner` / `domain` isolation with Bearer Token policies, archives every source payload in SQLite for one-command index rebuilds, and exposes both an HTTP REST API and a remote Streamable HTTP MCP server (`/mcp`).

## Architecture

```text
  [External Clients & Ingestors]
    Memos 26.x Webhook ----+
    Memos Backfill CLI ----+
    AGY (Streamable MCP) --+--> HTTPS (Traefik)
    Downstream Apps -------+         |
                                     v
  +====================================================================+
  |                personal-memory (FastAPI Container)                 |
  |                                                                    |
  |  Transport Layer                                                   |
  |   * GET  /health                                                   |
  |   * /v1/memories/* , /v1/sources/*   (REST API)                    |
  |   * POST /v1/webhooks/memos          (Memos 26.x Webhook)          |
  |   * /mcp                             (Streamable HTTP MCP)         |
  |   * CLI: personal-memory <cmd>       (Typer)                       |
  |                                                                    |
  |  Governance Layer                                                  |
  |   * AuthPolicyService : Bearer Token -> owners / read / write      |
  |   * DomainRouter      : Default source routing (memos -> thought,  |
  |                         anker_voice -> voice) + override support   |
  |   * VoiceNormalizer   : Speaker-attributed text + raw_ref metadata |
  |   * MemoryGateway     : Archive, content_hash idempotency, audit   |
  |                                                                    |
  |  Engine Adapter                                                    |
  |   * HyMemoryAdapter   : HyMemoryClient(mode="pro")                 |
  |                         hy_user_id = owner, hy_agent_id = domain   |
  +====================================================================+
                     |                               |
                     v                               v
        [magpie.gaficat.cn/v1]              [./data/ Single Volume]
        * LLM: deepseek-flash               * app.db (SQLite WAL)
        * Embed: zhipu/embedding-3 (2048)   * chroma/ + hy_memory/
```

### Core Guarantees

- **Multi-tenant isolation**: Every memory is partitioned natively by `owner` (`hy_user_id`, e.g., `user:scarleast`, `user:partner`, `space:couple_1`) and `domain` (`hy_agent_id`, e.g., `thought`, `voice`, `work`, `health`, `finance`, `emotion_private`, `emotion_shared`).
- **Server-side Token Policy enforcement**: Requests cannot read or write outside their token's `owners`, `read_domains`, and `write_domains`.
- **Idempotency & Cascade Delete**: Every ingested item is archived in SQLite (`ingestion_records`) keyed uniquely by `(owner, source_type, source_ref)` with `content_hash` deduplication and `memory_links` tracking derived Hy-Memory IDs.
- **Full Rebuildability**: Swapping embedding models or changing domain routing rules never requires re-scraping Memos or Lark—run `replay` directly from `app.db`.

---

## Local Development (`uv`)

### 1. Install Dependencies

```bash
uv sync --group dev
```

### 2. Configure `.env` and `config/tokens.yaml`

```bash
cp .env.example .env
cp config/tokens.example.yaml config/tokens.yaml
```

Fill in `.env` (gitignored):

- `MAGPIE_BASE_URL=https://magpie.gaficat.cn/v1`
- `MAGPIE_API_KEY=<your-magpie-api-key>`
- `MEMORY_LLM_MODEL=deepseek-flash`
- `MEMORY_EMBEDDER_MODEL=zhipu/embedding-3`
- `MEMORY_EMBEDDING_DIMS=2048`
- `HY_MEMORY_MODE=pro` (set `ultra` only when opting into manual System 2 `evolve`/`sweep` — zero background jobs run automatically)
- `HY_MEMORY_ENABLE_GRAPH=false` (set `true` to enable Kuzu knowledge graph and manual `build-graph`)
- `HY_MEMORY_LANGUAGE=` (optional prompt/output language code such as `zh-Hans` or `en`; empty = auto-detect)
- `DATA_DIR=./data`
- `TOKENS_FILE=./config/tokens.yaml`
- Token secret variables referenced by `config/tokens.yaml` (for example `TOKEN_AGY_SCARLEAST`, `TOKEN_MEMOS_SCARLEAST`)
- Memos settings (for backfill and optional webhook signature verification): `MEMOS_BASE_URL`, `MEMOS_API_TOKEN`, `MEMOS_OWNER_ID`, optional `MEMOS_WEBHOOK_SECRET`
- S3 / MinIO paired voice archive settings (optional; required for `s3-*` CLI commands and `.md` + `.ogg` voice provenance):
  - `S3_ENDPOINT` (e.g. `https://minio.gaficat.cn`, no trailing slash)
  - `S3_REGION=us-east-1`
  - `S3_BUCKET` (e.g. `personal-memory`)
  - `S3_PREFIX=voice`
  - `S3_ACCESS_KEY` / `S3_SECRET_KEY` (masked via `SecretStr`)
  - `S3_ADDRESSING_STYLE=path` (`path` for reverse-proxied MinIO; `virtual` if wildcard bucket DNS is configured)

### 3. Run the Server Locally

```bash
uv run uvicorn personal_memory.api:app --host 127.0.0.1 --port 8000 --reload
```

Verify health:

```bash
curl -s http://127.0.0.1:8000/health
```

### 4. Run Tests & Lint

```bash
uv run ruff check .
uv run pytest
```

---

## Multi-Tenant `config/tokens.yaml` Setup

`config/tokens.yaml` (gitignored) defines every caller token and its exact permissions. Secrets support `${ENV_VAR}` interpolation from `.env` so raw secrets stay out of YAML files.

```yaml
tokens:
  # Primary user's AGY / MCP / REST read-write token
  - id: agy-scarleast
    secret: "${TOKEN_AGY_SCARLEAST}"
    owners: ["user:scarleast"]
    read_domains: ["thought", "voice", "work", "health", "finance", "emotion_private"]
    write_domains: ["thought", "voice", "work", "health", "finance"]

  # Primary user's Memos webhook write-only token (strictly bound to users/scarleast)
  - id: memos-scarleast
    secret: "${TOKEN_MEMOS_SCARLEAST}"
    owners: ["user:scarleast"]
    read_domains: []
    write_domains: ["thought"]
    memos_creator: "users/scarleast"

  # Example: Onboarding a partner or family member (zero code changes)
  - id: agy-partner
    secret: "${TOKEN_AGY_PARTNER}"
    owners: ["user:partner"]
    read_domains: ["thought", "voice", "work", "health", "finance", "emotion_private"]
    write_domains: ["thought", "voice", "work", "health", "finance"]

  - id: memos-partner
    secret: "${TOKEN_MEMOS_PARTNER}"
    owners: ["user:partner"]
    read_domains: []
    write_domains: ["thought"]
    memos_creator: "users/partner"

  # Example: Future downstream shared space (e.g., emotion-store couple space)
  - id: emotion-store-couple-1
    secret: "${TOKEN_EMOTION_COUPLE_1}"
    owners: ["space:couple_1"]
    read_domains: ["emotion_shared"]
    write_domains: ["emotion_shared"]
```

Each Memos token entry may also include an optional `webhook_secret: "${MEMOS_WEBHOOK_SECRET}"` (`whsec_...`) to enforce Standard Webhooks signature verification in addition to per-user token + `memos_creator` checks.

To onboard a partner or family member:

1. Generate strong random secrets (`openssl rand -hex 32`) and add them to `.env`.
2. Add their `agy-<name>` and `memos-<name>` entries to `config/tokens.yaml` with their own `owners: ["user:<name>"]` and `memos_creator: "users/<memos_username>"`.
3. Restart the container (`docker compose restart personal-memory`).
4. Optionally run `memos-backfill` with their personal Memos Access Token and configure their per-user Memos webhook URL.

---

## LXC + Traefik Docker Deployment

The service runs as a single container backed by one persistent `./data` directory (`app.db`, `chroma/`, `hy_memory/`).

### 1. Prepare Host Directories & Config

```bash
mkdir -p data config
# Ensure ./data is writable by container UID/GID 1000 (appuser)
chown -R 1000:1000 data

# Ensure .env and config/tokens.yaml are populated
ls -la .env config/tokens.yaml
```

### 2. Enable Traefik Labels & Networks

Edit `docker-compose.yml`:

- Uncomment the `labels:` block and set your domain (default template uses `memory.gaficat.cn`), Traefik `entrypoints`, and `certresolver`.
- Uncomment the external `traefik` network so Traefik can route HTTPS traffic to container port `8000`.
- If Memos runs in Docker on the same LXC host, also attach the shared network (e.g., `memos-net`) so Memos can deliver webhooks directly over the internal Docker network (`http://personal-memory:8000/v1/webhooks/memos?token=...`).

### 3. Validate & Start

```bash
docker compose config
docker compose up -d --build
docker compose ps
docker compose logs -f personal-memory
```

Verify through Traefik HTTPS:

```bash
curl -s https://memory.gaficat.cn/health
```

---

## AGY Streamable HTTP MCP Configuration

The FastAPI application mounts a remote Streamable HTTP MCP server at `/mcp`, reusing the exact same Bearer Token `TokenPolicy` enforcement as the REST API.

Add the server to your AGY MCP client configuration (`~/.gemini/config/mcp_config.json`; replace `<TOKEN_AGY_SCARLEAST>` with the secret from `.env`):

```json
{
  "mcpServers": {
    "personal-memory": {
      "type": "streamable-http",
      "url": "https://memory.gaficat.cn/mcp",
      "headers": {
        "Authorization": "Bearer <TOKEN_AGY_SCARLEAST>"
      }
    }
  }
}
```

### Exposed MCP Tools (12 Tools)

| Tool | Signature & Purpose |
| --- | --- |
| `memory_save` | `(source_type="manual", source_ref=None, text=None, content=None, extracted_facts=None, owner=None, domain=None, tags=None, recorded_at=None, metadata=None, voice_payload=None, language=None)` — Ingest raw text, structured `anker_voice` payload, or pre-extracted `extracted_facts` (mutually exclusive) |
| `memory_search` | `(query, owner=None, domains=None, limit=10, min_score=0.0, search_mode="default", intention_limit=0, created_after=None, layers=None, queries=None, rerank=True)` — Semantic search across permitted `read_domains` (returns `items` with `layer`, `source_ref`, `recorded_at`, `tags`, `raw_ref`, `metadata`) |
| `memory_list` | `(owner=None, domains=None, source_type=None, source_ref=None, layers=None, statuses=None, with_evolution=False, limit=50, offset=0)` — Default v1 SQLite provenance list; switches to engine-layer view with `layer`/`status`/`evolution` when `layers`, `statuses`, or `with_evolution=True` is set |
| `memory_update` | `(memory_id, content)` — Correct an individual memory within caller's `write_domains` |
| `memory_delete` | `(memory_id)` — Delete an individual memory within caller's `write_domains` |
| `memory_delete_by_source` | `(source_type, source_ref, owner=None)` — Cascade-delete all memories derived from `(owner, source_type, source_ref)` |
| `memory_profile` | `(owner=None)` — Fetch assembled L0 personal profile and basic info (zero LLM cost) |
| `memory_evolve` | `(owner=None, domain=None, max_batches=None, language=None)` — Manually trigger one System 2 cognitive evolution cycle (requires `HY_MEMORY_MODE=ultra`) |
| `memory_stats` | `(owner=None)` — Policy-scoped governance & engine memory statistics |
| `memory_history` | `(memory_id)` — Chronological mutation history for a single authorized `memory_id` |
| `memory_recent_history` | `(owner=None, domains=None, limit=50)` — Reverse-chronological recent mutation history across permitted `read_domains` |
| `memory_get_archive` | `(uri)` — Ownership-verified cross-host read of an archived S3/MinIO `.md` document (no client-side S3 keys required) |

---

## REST API & CLI Summary

### HTTP Endpoints

**Discovery & Integration Guide (Unauthenticated, Zero-Secret):**
- `GET /` — JSON discovery card (`service`, `version`, `endpoints`: `{guide, llms_txt, docs, redoc, openapi, health, mcp}`, `auth`)
- `GET /guide` — Self-describing integration guide dynamically resolving reverse-proxy base URL (`X-Forwarded-Proto` / `X-Forwarded-Host` / `Host`) and introspecting all 12 mounted MCP tools (`text/markdown; charset=utf-8` by default; `application/json` with `?format=json` or `Accept: application/json`; `?format=markdown` forces Markdown)
- `GET /llms.txt` — Standard AI-agent discovery file (`text/markdown; charset=utf-8`, same Markdown guide as `/guide`)
- `GET /health` — Unauthenticated liveness check (`{"status": "ok", "service": "personal-memory", "version": "0.1.0"}`)

**Authenticated API (`/v1/*` & `/mcp`, Bearer Token Required):**
- `POST /v1/memories/ingest` — Unified ingest: plain `text`/`content`, structured `anker_voice` (`voice_payload` or top-level voice fields), or pre-extracted `extracted_facts` (mutually exclusive, 422 on conflict) + optional `language`
- `POST /v1/memories/search` — Semantic recall (`query`, optional `owner`, `domains`, `limit`/`top_k`, `min_score`, `search_mode="default"|"agentic"`, `intention_limit`, `created_after`, `layers`, `queries`, `rerank`; items include `layer`)
- `GET /v1/memories` — Unified list (`owner`, `domain`, `source_type`, `source_ref`, `limit`, `offset`, plus optional engine-layer `layers`, `statuses`, `with_evolution`)
- `GET /v1/memories/profile` — L0 personal profile & basic info (`?owner=`, zero LLM cost)
- `GET /v1/memories/stats` — Policy-scoped governance & engine counts (`?owner=`)
- `GET /v1/memories/history` — Global recent mutation history (`?owner=&domain=&limit=50`)
- `POST /v1/memories/evolve` — Manual System 2 evolution (`{owner?, domain?, max_batches?, language?}`; `409 Conflict` outside `ultra`)
- `POST /v1/memories/sweep` — Manual cross-domain sweeper (`{owner?, domains?, language?}`; `409 Conflict` outside `ultra`)
- `POST /v1/memories/graph/build` — Manual Kuzu graph backfill (`{owner?, domain?, limit=10000, clear_first=false}`; `409 Conflict` when `HY_MEMORY_ENABLE_GRAPH=false`)
- `GET /v1/memories/{memory_id}/history` — Chronological mutation history for a single `memory_id`
- `PATCH /v1/memories/{memory_id}` — Update an individual memory (`{"content": "..."}`)
- `DELETE /v1/memories/{memory_id}` — Delete an individual memory
- `DELETE /v1/sources/{source_type}/{source_ref:path}` — Cascade-delete by source key (optional `?owner=...`)
- `GET /v1/archives/text?uri=<s3_uri_or_key>` — Ownership-verified cross-host S3 text archive retrieval (`403` if unowned/foreign bucket, `503` if S3 unconfigured)
- `POST /v1/webhooks/memos` — Per-user Memos `26.x` incremental webhook endpoint (Bearer header or `?token=...`)
- `/mcp` — Streamable HTTP MCP endpoint (12 tools)

### CLI Commands (19 Commands)

Run locally with `uv run personal-memory ...` or inside Docker with `docker compose exec personal-memory personal-memory ...` (all subcommands accept `--env-file` and `--json`; memory commands also accept `--data-dir`):

**Core Memory & Sync:**
- `personal-memory memos-backfill [--owner] [--memos-base-url] [--memos-token] [--domain] [--expected-creator] [--page-size 100] [--delay 0.0]`
- `personal-memory replay [--owner] [--source-type] [--rebuild/--no-rebuild] [--re-route/--no-re-route]`
- `personal-memory search <QUERY> [--owner] [--domain/-d ...] [--limit/-n 10] [--min-score 0.0] [--search-mode default|agentic] [--intention-limit 0] [--created-after ISO|EPOCH] [--layer/-l ...] [--rerank/--no-rerank]`
- `personal-memory list [--owner] [--domain/-d ...] [--source-type] [--source-ref] [--layer/-l ...] [--status ...] [--with-evolution] [--limit/-n 50] [--offset 0]`
- `personal-memory update <MEMORY_ID> --content/-c <TEXT> [--owner]`
- `personal-memory delete [MEMORY_ID] [--memory-id ID] [--source-type TYPE --source-ref REF] [--owner]`

**Cognition & Observability (v1.1):**
- `personal-memory profile [--owner]` — Inspect L0 personal profile & basic info
- `personal-memory evolve [--owner] [--domain/-d thought] [--max-batches N] [--language CODE]` — Manual System 2 evolution (`ultra` only)
- `personal-memory sweep [--owner] [--domain/-d ...] [--language CODE]` — Manual cross-domain sweeper (`ultra` only)
- `personal-memory stats [--owner]` — Show governance & engine statistics
- `personal-memory history <MEMORY_ID> [--owner]` — Single-memory mutation history
- `personal-memory recent-history [--owner] [--domain/-d ...] [--limit/-n 50]` — Global recent mutation history
- `personal-memory build-graph [--owner] [--domain/-d] [--limit 10000] [--clear-first]` — Manual Kuzu graph backfill (`HY_MEMORY_ENABLE_GRAPH=true`)

**Admin & Backup (CLI-Only — Not Exposed Over HTTP/MCP):**
- `personal-memory export --output/-o <PATH> [--owner] [--layer/-l ...] [--include-embeddings/--no-embeddings] [--limit 1000000]` — Lossless JSON backup with vectors (zero LLM cost)
- `personal-memory import --input/-i <PATH> [--owner] [--require-empty/--allow-non-empty]` — Restore exported memory nodes & vectors
- `personal-memory build-entity-store [--owner] [--domain/-d ...] [--rebuild]` — Backfill entity index from existing L2 facts (`pro` & `ultra`)

**MinIO / S3 Voice Archive:**
- `personal-memory s3-check [--env-file PATH] [--json]` — Verify MinIO/S3 bucket connectivity (`head_bucket`)
- `personal-memory s3-upload-voice --minute-token <TOKEN> --recorded-at <ISO> --md-file <PATH> --audio-file <PATH> [--env-file PATH] [--json]` — Upload paired `.md` archive + raw `.ogg` audio to S3/MinIO
- `personal-memory s3-get <KEY_OR_URI> [--output/-o PATH] [--env-file PATH] [--json]` — Print archived UTF-8 Markdown to stdout or download binary audio to `--output`

---

## MinIO / S3 Paired Voice Archive (`anker_voice`)

Anker 录音豆 recordings do **not** depend on paid Feishu transcription DOCX exports. Feishu Minutes acts strictly as a temporary raw `.ogg` audio relay:

1. AGY downloads the raw `.ogg` Opus audio to `/tmp`, listens natively via `read_file` (`AudioOptions`), and generates both a clean Markdown archive and a structured `AnkerVoicePayload` (automated by the reusable Skill at `.agents/skills/sync-anker-voice/SKILL.md`).
2. `personal-memory s3-upload-voice` uploads the paired artifacts to MinIO/S3 using the deterministic key layout:
   ```text
   <prefix>/YYYY/MM/YYYY-MM-DD_HHMMSS_<minute_token>.md
   <prefix>/YYYY/MM/YYYY-MM-DD_HHMMSS_<minute_token>.ogg
   ```
3. MCP `memory_save` stores `source_ref="lark:minute:<minute_token>"` (for idempotent Feishu Minutes dedup), `raw_ref={"provider": "s3", "doc_token": "<md_key>", "url": "s3://<bucket>/<md_key>"}`, and `metadata.audio_s3_uri` pointing to the archived `.ogg`.
4. Temporary audio under `/tmp` is deleted immediately. Remote AGY clients retrieve the archived `.md` cross-host over HTTPS via MCP `memory_get_archive(uri="<raw_ref.url>")` (or `GET /v1/archives/text?uri=...`, ownership-verified with zero client S3 credentials); local operators can also use `personal-memory s3-get <s3_uri>` (for Markdown) or `personal-memory s3-get <audio_s3_uri> --output /tmp/check.ogg` (for raw audio).

---

## Embedding Model Swap & Index Replay Procedure

Because every accepted source payload is durably archived in `./data/app.db` (`ingestion_records`), switching embedding models (e.g., migrating off `zhipu/embedding-3` at 2048 dims), updating `DomainRouter` rules, or upgrading `HY_MEMORY_MODE` (`pro` -> `ultra`) requires **no re-scraping** of Memos or Lark.

1. **Stop the service and back up `./data/`**:

   ```bash
   docker compose stop personal-memory
   cp -a ./data "./data.backup.$(date +%Y%m%d-%H%M%S)"
   ```

2. **Update `.env`** with the new embedding model and dimension count:

   ```dotenv
   MEMORY_EMBEDDER_MODEL=<new-embedding-model>
   MEMORY_EMBEDDING_DIMS=<new-embedding-dims>
   ```

3. **Wipe the old vector index** (keep `./data/app.db` intact!):

   ```bash
   rm -rf ./data/chroma ./data/hy_memory
   ```

4. **Start the container and run `replay`**:

   ```bash
   docker compose up -d personal-memory
   docker compose exec personal-memory personal-memory replay --rebuild
   ```

   You can also scope a partial replay by `--owner user:scarleast` or `--source-type memos`.

5. **Verify recall**:

   ```bash
   docker compose exec personal-memory personal-memory search "最近在关注的事情" --owner user:scarleast
   ```

If anything goes wrong, stop the container and restore the `./data.backup.*` snapshot.

---

## Live Testing Handbook

For complete step-by-step live verification playbooks—including Memos `26.11.3` backfill & webhook end-to-end checks and Anker 录音豆 (`anker_voice`) AGY + `lark-cli` ingestion & recall checks—see:

- [docs/live-testing-handbook.md](./docs/live-testing-handbook.md)
