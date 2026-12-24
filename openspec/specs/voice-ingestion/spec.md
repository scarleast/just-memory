# voice-ingestion Specification

## Purpose

Accepts structured analysis records produced from Anker 录音豆 recordings (via AGY and `lark-cli`), normalizes self vs. other speaker viewpoints into clear cognitive memory text, and preserves original recording timestamps and Lark document reference pointers.

## Requirements

### Requirement: Structured Anker voice ingestion schema
The system SHALL accept `anker_voice` payloads via REST and MCP requiring `source_ref`, `recorded_at`, `recording_kind` (`solo_memo` | `dialogue` | `meeting`), `title`, and `summary`, plus optional `participants`, `my_points`, `other_points`, `decisions_and_todos`, `key_quotes`, `tags`, and `raw_ref`. Invalid payloads SHALL be rejected without persisting data.

#### Scenario: Valid dialogue recording ingestion
- **WHEN** an authorized client submits a `dialogue` voice payload containing `recorded_at`, `title`, `summary`, `my_points`, `other_points`, `decisions_and_todos`, and `raw_ref`
- **THEN** the system archives the full JSON payload under `(owner, "anker_voice", source_ref)`, renders a speaker-attributed cognitive text block for extraction, stores derived memories under `domain = "voice"` (unless overridden), and attaches `recorded_at`, `recording_kind`, `tags`, and `raw_ref` to memory metadata

#### Scenario: Lightweight solo_memo ingestion
- **WHEN** an authorized client submits a `solo_memo` payload with only `source_ref`, `recorded_at`, `title`, `summary`, and optional `my_points` (with empty `participants` and `other_points`)
- **THEN** the system accepts and ingests the payload cleanly without requiring multi-speaker fields

#### Scenario: Invalid recording_kind rejected
- **WHEN** a client submits an `anker_voice` payload with an unrecognized `recording_kind` or missing `recorded_at`
- **THEN** the system rejects the request with HTTP 422 Unprocessable Entity (or a structured MCP validation error) and writes no archive or engine record

### Requirement: Speaker attribution preservation during normalization
When rendering `dialogue` or `meeting` voice payloads into text for memory extraction, the system SHALL explicitly prefix `my_points` as the owner's own viewpoints/feelings/decisions and `other_points` as other participants' statements, preventing another speaker's opinions from being attributed to the owner.

#### Scenario: Separating self and other statements in normalized text
- **WHEN** a `meeting` payload has `my_points = ["我倾向先做验证版"]` and `other_points = ["同事A希望直接上线全功能"]`
- **THEN** the rendered text fed to memory extraction clearly attributes the first statement to the owner and the second statement to `同事A`, while preserving the recording date and title

### Requirement: Retrievable raw transcript pointer
The system SHALL preserve `raw_ref` (including `provider`, `doc_token`, and optional `url`) alongside `recorded_at` and `source_ref` on every stored voice memory so downstream agents such as AGY can trace recalled memories back to the original Lark transcript via `lark-cli`.

#### Scenario: Recall returns Lark transcript reference
- **WHEN** AGY searches `domain = "voice"` and retrieves a memory derived from an Anker voice recording
- **THEN** the returned memory metadata includes `source_ref`, `recorded_at`, and `raw_ref` pointing to the original Lark document
