## ADDED Requirements

### Requirement: Human-readable AFFiNE voice archive note with anti-duplication marker
When AFFiNE archiving is enabled in the Anker voice workflow, the system SHALL create a human-readable AFFiNE document containing the recording's summary, speaker-separated timestamped sections, decisions/todos, key quotes, S3 `.ogg` audio provenance link, and the canonical `source: anker_voice` marker alongside existing MinIO/S3 `.ogg` + `.md` paired storage.

#### Scenario: Voice sync writes S3 pair, AFFiNE readable note, and voice memory
- **WHEN** an Anker 录音豆 recording is processed with AFFiNE archiving enabled
- **THEN** the workflow uploads `.ogg` and `.md` to MinIO/S3, creates an AFFiNE document marked with `source: anker_voice` referencing the S3 audio URI, and ingests the speaker-attributed `AnkerVoicePayload` into `domain = "voice"`

#### Scenario: AFFiNE note creation failure does not corrupt S3 archive or memory
- **WHEN** AFFiNE `create_document` fails transiently while S3 upload and `memory_save` succeed
- **THEN** the workflow preserves the S3 provenance archive and memory record, cleans up temporary `/tmp` audio files, and emits a structured `ALERT: ERROR:` line for operator review

### Requirement: Unattended scheduled Anker voice runner with re-entry guard and alerting
The system SHALL provide a scheduled non-interactive runner invoking `agy -p` with `--print-timeout`, exclusive lock (`flock`) re-entry protection, ephemeral state cleanup, atomic auth-token sync-back, and explicit `ALERT:` detection when `lark-cli` authentication expires or execution fails.

#### Scenario: Overlapping cron trigger exits cleanly without duplicate processing
- **WHEN** a scheduled Anker voice sync triggers while a previous run still holds the execution lock
- **THEN** the new invocation exits immediately without downloading audio or invoking `agy`

#### Scenario: Expired Feishu user authentication triggers alert notification
- **WHEN** `lark-cli` reports expired or unauthorized user credentials during a scheduled run
- **THEN** the runner emits an `ALERT: ERROR:` summary line, sends an operator alert notification, and exits non-zero without leaving temporary audio files behind
