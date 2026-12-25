# Change: Support Memos 26.x protobuf-JSON webhook payloads

## Why
Live end-to-end webhook testing against Memos 26.11.3 revealed that Memos serializes webhook `memo` objects using Go `encoding/json` on protobuf structs rather than `protojson`. As a result, `memo.visibility` and `memo.state` arrive as integer enums (`1`, `2`, `3`) and `memo.create_time` / `memo.update_time` arrive as `{"seconds": <int>}` objects, causing `MemosWebhookPayload` validation to fail with HTTP 422.

## What Changes
- **Protobuf enum & timestamp normalization**: Add `normalize_proto_timestamp()` and integer enum mapping (`visibility`: `0/1 -> PRIVATE`, `2 -> PROTECTED`, `3 -> PUBLIC`; `state`: `0/1 -> NORMAL`, `2 -> ARCHIVED`) in `src/personal_memory/memos_client.py`, and apply `normalize_proto_timestamp` to `MemosWebhookPayload.create_time` in `src/personal_memory/memos_webhook.py`.
- **422 diagnostics logging**: Log `WebhookPayloadError` warnings in `src/personal_memory/api.py`.
- **Unit tests**: Add tests verifying real Memos 26.11.3 protobuf-JSON create, archive-update cascade delete, and visibility/state enum mappings.

## Impact
- Affected specs: `memos-ingestion`
- Affected code: `src/personal_memory/memos_client.py`, `src/personal_memory/memos_webhook.py`, `src/personal_memory/api.py`, `tests/test_memos_gatekeeper.py`
