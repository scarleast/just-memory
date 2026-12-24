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
