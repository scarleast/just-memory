## 1. Implementation
- [x] 1.1 Add `_PROTO_VISIBILITY_MAP`, `_PROTO_STATE_MAP`, and `normalize_proto_timestamp()` to `src/personal_memory/memos_client.py` and wire them into `MemosMemo` validators.
- [x] 1.2 Wire `normalize_proto_timestamp()` into `MemosWebhookPayload.create_time` in `src/personal_memory/memos_webhook.py`.
- [x] 1.3 Log `WebhookPayloadError` warnings in `src/personal_memory/api.py`.
- [x] 1.4 Add unit tests covering Memos 26.11.3 protobuf-JSON webhook payloads (create, visibility/state enum mapping, and archived cascade delete).

## 2. Verification & Rollout
- [x] 2.1 Run full `pytest` suite on `152`.
- [x] 2.2 Archive OpenSpec change, commit & push, build & push Docker image, deploy to LXC.
- [x] 2.3 Verify real Memos create+delete webhook delivery returns `200 OK` x2 with zero Memos dispatch warnings.
