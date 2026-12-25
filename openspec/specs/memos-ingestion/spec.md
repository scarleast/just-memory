# memos-ingestion Specification

## Purpose

Ingests personal notes from a multi-tenant Memos 26.x instance (`/api/...` REST endpoints and user-scoped webhooks) into each user's isolated memory owner namespace with strict creator verification, idempotent updates, and deletion cascades.

## Requirements

### Requirement: Memos 26.x REST historical backfill with strict creator filtering
The system SHALL support historical backfill via Memos 26.x REST endpoints (`GET /api/auth/me` and paginated `GET /api/memos`) using a user's personal Memos token. Backfill SHALL ingest only memos whose `creator` matches the authenticated `user.name` and whose `state` is `NORMAL`, keyed by `memo.name` as `source_ref`.

#### Scenario: Multi-tenant safety during historical backfill
- **WHEN** a Memos instance contains memos authored by `users/scarleast` alongside `PROTECTED` or `PUBLIC` memos authored by `users/partner`, and backfill runs with `scarleast`'s token mapped to `owner = "user:scarleast"`
- **THEN** only memos with `creator == "users/scarleast"` and `state == "NORMAL"` are ingested into `owner = "user:scarleast"`, while `users/partner`'s memos are skipped

#### Scenario: Paginated backfill idempotency
- **WHEN** historical backfill traverses multiple pages via `nextPageToken` and is re-run later
- **THEN** unchanged memos are skipped via `content_hash` idempotency, modified memos are updated, and the command reports counts of created, updated, unchanged, and skipped memos

### Requirement: Per-user Memos webhook incremental sync
The system SHALL expose `POST /v1/webhooks/memos` authenticated by a per-user token bound to an `owner` and `memos_creator`. The handler SHALL reject creator mismatches, process create/update events idempotently via `(owner, "memos", memo.name)`, and cascade-delete memories when a memo is deleted or archived (`state != "NORMAL"`).

#### Scenario: Valid memo create or update webhook
- **WHEN** Memos posts a create or update webhook event for `memo.name = "memos/abc123"` with `creator = "users/scarleast"` and `state = "NORMAL"` using `scarleast`'s webhook token
- **THEN** the system verifies creator ownership, routes the memo into `owner = "user:scarleast"`, `domain = "thought"`, preserves `tags` and `createTime`/`updateTime` metadata, and returns HTTP 200

#### Scenario: Memos 26.x protobuf-JSON webhook enums and timestamps accepted
- **WHEN** Memos 26.x posts a webhook whose `memo.visibility` and `memo.state` are protobuf integer enums (`1`/`2`/`3` or numeric strings) and whose `create_time` / `update_time` fields are `{"seconds": <unix>, "nanos": <optional>}` objects (or Unix timestamps)
- **THEN** the parser normalizes `visibility` (`0/1 -> "PRIVATE"`, `2 -> "PROTECTED"`, `3 -> "PUBLIC"`), `state` (`0/1 -> "NORMAL"`, `2 -> "ARCHIVED"`), and timestamps to UTC ISO-8601 strings (`...Z`), processing active memos normally and cascade-deleting archived (`state = 2`) memos

#### Scenario: Creator mismatch rejected on webhook
- **WHEN** a webhook request authenticated with `user:scarleast`'s token delivers a payload whose `creator` is `users/partner`
- **THEN** the system rejects the request with HTTP 403 Forbidden and writes nothing to `user:scarleast`'s memory

#### Scenario: Memo deletion or archive triggers cascade delete
- **WHEN** Memos posts a delete webhook event (or an update event where `state` becomes `ARCHIVED`) for `memo.name = "memos/abc123"`
- **THEN** the system cascade-deletes all derived memories for `(owner, "memos", "memos/abc123")` and returns HTTP 200

### Requirement: Default zero cross-user sharing for Memos
The system SHALL route all Memos notes (regardless of whether Memos `visibility` is `PRIVATE`, `PROTECTED`, or `PUBLIC`) strictly into the author's personal `owner` namespace by default and SHALL NOT share them with any other user or shared space unless an explicit future routing rule opts them in.

#### Scenario: PROTECTED memo stays private to author
- **WHEN** `users/scarleast` creates a memo with `visibility = "PROTECTED"`
- **THEN** the memory is stored solely under `owner = "user:scarleast"` and is not visible to queries scoped to `owner = "user:partner"` or `owner = "space:*"`

### Requirement: Two-stage Memos gatekeeper filtering
The system SHALL evaluate incoming non-empty `NORMAL` Memos notes through a configurable two-stage gatekeeper before calling `gateway.ingest()`. Stage 1 SHALL apply deterministic rules with zero LLM cost; Stage 2 SHALL optionally run a lightweight AI classifier when `MEMOS_GATEKEEPER_AI_ENABLED=true`.

#### Scenario: Force-allow tag overrides blacklist and AI rejection
- **WHEN** a memo includes `#入记忆` or `#memory` alongside noisy/short content, a blacklisted `#言论` / `#言论/金句` tag, or a quote tag
- **THEN** the gatekeeper allows ingestion (`stage = "force_allow"`), still applying tag-based domain routing and quote framing when relevant

#### Scenario: Blacklist tags, onboarding boilerplate, and ultra-short check-ins are skipped
- **WHEN** a memo carries a blacklisted tag (such as `#不入记忆`, `#言论` and its subtags except `#言论/感悟`, bare `#金句`, `#词条`, `#段子`, `#随想/梦境`, `#账单`, or `#剪藏`), matches flomo onboarding boilerplate, or has fewer than `MEMOS_GATEKEEPER_MIN_CHARS` substantive characters after stripping tags, URLs, emoji placeholders, and punctuation
- **THEN** the webhook returns HTTP 200 with `status = "skipped"` and a `gatekeeper(rule/...)` detail without calling the memory engine

#### Scenario: `#言论/感悟` subtag is exempted from `#言论` blacklist
- **WHEN** a memo carries `#言论/感悟` (or a nested subtag such as `#言论/感悟/工作`) without any other blacklisted tag
- **THEN** Stage 1 does NOT blacklist the memo and allows it to proceed through normal domain routing (defaulting to `thought`) and optional Stage-2 AI evaluation

#### Scenario: Optional AI gatekeeper filters un-tagged bills, jokes, dreams, and pure quotes
- **WHEN** `MEMOS_GATEKEEPER_AI_ENABLED=true` and Stage 1 does not reject the memo, and the AI classifier classifies it as `bill_or_receipt`, `joke`, `dream`, `trivial`, or `quote_only`
- **THEN** the webhook returns HTTP 200 with `status = "skipped"` and a `gatekeeper(ai/<kind>)` detail

#### Scenario: AI gatekeeper fails open on timeout or malformed output
- **WHEN** `MEMOS_GATEKEEPER_AI_ENABLED=true` and the upstream classifier times out, errors, or returns invalid JSON
- **THEN** the gatekeeper logs a warning and falls back to the Stage-1 deterministic decision instead of failing the webhook

### Requirement: Tag-based domain routing constrained by token policy
The system SHALL map Memos tags deterministically to memory domains (`#私密/*`, `#情感/私密`, `#关系/私密` -> `emotion_private`; `#技术/*`, `#工作/*`, `#成长/职业选择` -> `work`; `#健康/*` -> `health`; `#财务/*`, `#金融/*` -> `finance`; fallback `thought`) and constrain the resolved domain to `policy.write_domains`. Explicit tag routes SHALL take precedence over AI-suggested domains.

#### Scenario: Technical memo routes to work domain
- **WHEN** a memo tagged `#技术/安全` is delivered with a webhook token whose `write_domains` includes `"work"`
- **THEN** the memo is ingested into `domain = "work"` and `MemosWebhookResult.domain == "work"`

#### Scenario: Domain falls back safely when token policy disallows routed domain
- **WHEN** a memo tagged `#技术/安全` is delivered with a webhook token whose `write_domains` is only `["thought"]`
- **THEN** the gatekeeper constrains the target domain to `"thought"` so ingestion succeeds without raising HTTP 403

### Requirement: Anti-misattribution framing for quotes and reading notes
The system SHALL prepend a clear non-first-person background framing note before sending quoted material or reading reflections to the memory extraction engine, while preserving the original tag metadata and adding `gatekeeper_stage`, `gatekeeper_kind`, and `gatekeeper_quoted` metadata fields.

#### Scenario: Quote or reading reflection receives framing prefix
- **WHEN** a memo carries `#读书笔记`, `#摘抄`, `#人物/*`, or force-allowed `#言论` / `#言论/金句` (excluding `#言论/感悟`), or is classified by AI as `reading_reflection` or `quote_with_reflection`
- **THEN** the ingested `text` starts with the non-first-person framing prefix instructing the extractor not to treat quoted first-person text as the user's factual experience

#### Scenario: `#言论/感悟` does not force Stage-1 quote framing
- **WHEN** a memo carries `#言论/感悟` without `#读书笔记`, `#摘抄`, `#人物/*`, or other quote tags
- **THEN** Stage 1 sets `needs_quote_framing = false` so personal reflections are extracted directly as the user's thoughts (while Stage-2 AI may still set `needs_quote_framing = true` if the text quotes others)

### Requirement: Edited memo downgraded to skipped triggers cascade delete
The system SHALL cascade-delete previously ingested memories for `(owner, "memos", memo.name)` when an `update` webhook event is rejected by the gatekeeper (for example, adding `#不入记忆` or `#言论/段子` to an existing memo).

#### Scenario: Updating an existing memo to add blacklist tag deletes old memories
- **WHEN** a memo that was previously ingested receives an `update` webhook containing `#不入记忆`
- **THEN** the system cascade-deletes all derived memories for that `source_ref` and returns `status = "skipped"` with `deleted_memory_ids` populated
