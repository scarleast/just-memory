# Design: Personal Memory v1.2 — Ingestion Automation (M1.1)

## Context

`personal-memory` currently has live Memos 26.x webhook/backfill ingestion (with two-stage gatekeeper & tag routing in `memos_gatekeeper.py`) and a manual AGY skill (`sync-anker-voice`) that downloads `.ogg` audio from Feishu Minutes, uploads paired `.ogg` + `.md` archives to MinIO/S3, and calls MCP `memory_save`. Meanwhile, `qianji-cmb-sync` (source at `152:/home/weipeiru/projects/qianji-cmb-sync`, already deployed live on LXC as `qianji-cmb-sync daemon`) proves a reliable production pattern for scheduled containerized `agy -p` execution on LXC (built-in Python scheduler daemon, ephemeral `HOME`, atomic OAuth token sync-back, `--print-timeout`, `ALERT:` line extraction, and Certimate 163 SMTP alerting).

Two personal data inflows remain unautomated:
1. Self-hosted AFFiNE notes (`https://affine.gaficat.cn`) — currently accessed only via the official AFFiNE MCP, which exposes `doc_search`/`read_document`/`create_document`/`update_document`/`update_document_meta` but lacks a full document listing tool.
2. Anker 录音豆 recordings — currently require manual AGY invocation and do not yet emit a human-readable AFFiNE note for mobile reading.

## Goals / Non-Goals

**Goals:**
- Provide a pure-Python `personal-memory affine-sync` CLI for fast, incremental, zero-AFFiNE-fork synchronization of `https://affine.gaficat.cn` workspace documents into `domain = "notes"` (configurable).
- Upgrade `sync-anker-voice` so every synced recording writes (a) MinIO/S3 `.ogg` + `.md`, (b) a readable AFFiNE document containing the S3 audio link and `source: anker_voice` marker, and (c) speaker-attributed `voice` memories.
- Package an unattended scheduled Anker voice runner reusing `qianji-cmb-sync`'s ephemeral `agy -p` + auth sync-back + alerting architecture.
- Verify live Memos webhook health and document end-to-end status of all four personal sources.

**Non-Goals:**
- Forking or patching AFFiNE server source code.
- Embedding native Yjs `affine:attachment` audio blocks inside AFFiNE documents (S3 links in Markdown are sufficient for v1.2).
- Qianji finance digest ingestion (handled in `personal-memory-v1-2b-finance-digest`).

## Decisions

1. **Split Execution Strategy (Python CLI for AFFiNE vs. Scheduled `agy -p` for Voice)**:
   - AFFiNE notes are pure text and potentially hundreds of documents; a direct Python client (`affine_client.py`) calling AFFiNE's official GraphQL pagination API + Markdown endpoint (or official MCP Streamable HTTP `read_document`) runs in seconds without consuming AGY quota.
   - Anker 录音豆 requires native multimodal `.ogg` listening, speaker separation (`[本人]`/`[他人]`), and proper-noun correction (`芃芃`, `沥泉科技`); scheduled `agy -p` directly leverages AGY's proven audio comprehension with zero extra ASR infrastructure.
2. **Official AFFiNE API Preflight Before Hardcoding GraphQL Fields**:
   - Before coding `affine_client.py`, verify the exact GraphQL `workspace.docs` query fields and Markdown retrieval path against `https://affine.gaficat.cn` using the existing AFFiNE Personal Access Token. If GraphQL returns doc IDs/timestamps while Markdown decoding is easiest via official AFFiNE MCP `read_document`, combine GraphQL listing with MCP `read_document` over HTTPS using the same PAT.
3. **Anti-Loop & Web-Clipping Exclusion (`source: anker_voice`, `source: feishu_reflection`, and `剪藏`/`clip` Blacklist)**:
   - Every AFFiNE note created by `sync-anker-voice` (or future M3 Feishu reflection notes) begins with a compact YAML-style metadata header containing `source: anker_voice` (or `source: feishu_reflection`).
   - Because AFFiNE also holds third-party web clippings ("存进工具 ≠ 必须进记忆"), `affine-sync` enforces a configurable blacklist (default tags/collections/markers: `剪藏`, `clip`, `skip-memory`, `#不入记忆`) so clipped external articles stay safely in AFFiNE without polluting the owner's personal memory profile.
4. **Domain Default (`affine -> notes`)**:
   - Extend `DEFAULT_SOURCE_DOMAIN_MAP` in `src/personal_memory/router.py` with `"affine": "notes"` (overridable via `--domain` or `AFFINE_DEFAULT_DOMAIN`, and constrained by `TokenPolicy.write_domains`). Keeping `notes` distinct from `thought` (Memos) and `voice` (Anker) makes future M2 per-domain privacy toggles straightforward.
5. **Ephemeral Scheduled Runner Pattern**:
   - Mirror `152:/home/weipeiru/projects/qianji-cmb-sync/src/qianji_cmb_sync/runner.py`: acquire an exclusive lock (`flock`), hydrate ephemeral `agy` + `lark-cli` auth state, invoke `agy --dangerously-skip-permissions --print-timeout ... -p ...`, atomically sync back refreshed auth tokens, wipe ephemeral cache/tmp files, parse `ALERT:` lines, and send SMTP/Feishu alerts on failure or Feishu token expiry.

## Risks / Trade-offs

- **Feishu User Token Expiry**: `lark-cli` user refresh tokens expire after prolonged inactivity or revocation. *Mitigation*: explicit preflight `lark-cli auth status` check inside the runner emitting `ALERT: ERROR: Feishu auth expired` so the operator re-authenticates promptly.
- **AFFiNE GraphQL Schema Drift Across Self-Hosted Upgrades**: Official AFFiNE GraphQL field names can change across major versions. *Mitigation*: keep GraphQL query definitions isolated in `affine_client.py` with clear error reporting and unit tests against captured fixtures.
- **Dual-Process SQLite/Chroma Safety**: On LXC where `personal-memory` runs as a Docker HTTP service, `affine-sync` should support posting over HTTPS to `POST /v1/memories/ingest` (remote mode, preferred when container is running) in addition to local mode, preventing Chroma dual-process index staleness.
- **Forward Compatibility for Branching Voice Intents (e.g., Spoken Expenses)**: Any human capture channel—including Anker 录音豆—may occasionally contain mixed intents (such as speaking a quick purchase alongside personal reflections). M1.1 keeps `sync-anker-voice` focused on S3 + AFFiNE archival and `voice` memory ingestion, while keeping the extracted payload cleanly extensible so M3's shared `bill_record -> Qianji` sink can later consume spoken expense actions without redesigning voice ingestion or causing duplicate finance memories (since M1.2 remains the sole finance memory exporter).
