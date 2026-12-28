# Proposal: Personal Memory v1.2 — Personal Ingestion Automation (M1.1)

## Why

`personal-memory` is deployed live on LXC (`https://memory.gaficat.cn/`) with Memos 26.x incremental webhooks and manual Anker 录音豆 syncing, while `emotion-store` is temporarily frozen to focus on personal cognitive infrastructure first. However, without automated continuous inflows from self-hosted AFFiNE notes (`https://affine.gaficat.cn`) and unattended scheduled Anker 录音豆 syncing, downstream cognition and state analysis (M2) would operate on stale data.

## What Changes

- **AFFiNE Full & Incremental Sync (`affine-sync`)**: Add a Python connector and CLI command (`personal-memory affine-sync`) targeting the self-hosted official AFFiNE server (`https://affine.gaficat.cn`) using GraphQL document pagination (`id`, `title`, `updatedAt`) plus Markdown retrieval, writing idempotently with `source_type = "affine"`, `source_ref = "affine:doc:<doc_id>"`, default domain `notes`, and content-hash deduplication.
- **Anti-Loop & Web-Clipping Exclusion in AFFiNE**: Define canonical exclusion rules in `affine-sync` so both generated archive notes (`source: anker_voice`, `source: feishu_reflection`) and third-party web clippings (configurable blacklist tags/collections such as `剪藏`, `clip`, `skip-memory`, or `#不入记忆`) are skipped and never pollute personal cognitive memories.
- **Anker 录音豆 Scheduled Automation & AFFiNE Human Archive**:
  - Extend `.agents/skills/sync-anker-voice/SKILL.md` to retain MinIO/S3 `.ogg` + `.md` paired archiving and `anker_voice -> voice` ingestion while additionally creating a human-readable AFFiNE note (summary, timestamped speaker sections, quotes, todos, S3 audio pointer, and `source: anker_voice` marker) via the official AFFiNE MCP `create_document`.
  - Package an unattended scheduled LXC runner modeled after the live LXC `qianji-cmb-sync daemon` (source at `152:/home/weipeiru/projects/qianji-cmb-sync`: containerized ephemeral `agy -p` execution with `--print-timeout`, built-in scheduler or `flock` anti-reentry, atomic OAuth/auth sync-back, zero leftover temp audio, and Certimate SMTP / `ALERT:` failure & Feishu-auth-expiry notification).
- **Memos Live Webhook Readiness Audit**: Add an operational readiness verification checklist and runbook update confirming live Memos webhook delivery, two-stage gatekeeper settings, and data-source health across Memos, Anker voice, AFFiNE, and Qianji.

## Capabilities

### New Capabilities
- `affine-ingestion`: Full and incremental synchronization of self-hosted AFFiNE workspace documents into `personal-memory` via official GraphQL + Markdown fetch, content-hash idempotency, web-clipping blacklist exclusion, deletion/skip handling, and anti-loop exclusion of generated archive notes.

### Modified Capabilities
- `voice-ingestion`: Extend Anker 录音豆 ingestion and archival workflow to optionally emit a human-readable AFFiNE archive note carrying the S3 audio link and `source: anker_voice` anti-duplication marker, and define unattended scheduled execution and auth-expiry alerting requirements.
- `memory-governance`: Extend default `DomainRouter` source-to-domain mapping to include `affine -> notes` (configurable and overridable within `TokenPolicy`).
- `memory-interfaces`: Add operational CLI subcommand `personal-memory affine-sync` for full and incremental AFFiNE synchronization.

## Impact

- **Code**: `src/personal_memory/router.py`, `src/personal_memory/config.py`, `src/personal_memory/cli.py`, new `src/personal_memory/affine_client.py` (or `affine_sync.py`), `.agents/skills/sync-anker-voice/SKILL.md`, and scheduled runner scripts/templates under `deploy/` or `scripts/`.
- **Config & Env**: New optional `AFFINE_BASE_URL`, `AFFINE_WORKSPACE_ID`, `AFFINE_API_TOKEN` (`SecretStr`), `AFFINE_DEFAULT_DOMAIN=notes`, and runner notification settings in `.env.example` and `config/tokens.example.yaml` (adding `notes` to read/write domains).
- **Non-goals / Out of Scope**: Modifying AFFiNE server source code; embedding native AFFiNE Yjs audio attachment blocks (v1.2 writes S3 audio links into Markdown); Qianji bill digest ingestion (tracked in `personal-memory-v1-2b-finance-digest`); State Snapshot / Privacy Projection (M2); Feishu Bot (M3).
