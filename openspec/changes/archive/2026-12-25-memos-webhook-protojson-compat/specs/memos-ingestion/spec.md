## MODIFIED Requirements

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
