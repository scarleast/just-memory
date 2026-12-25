## MODIFIED Requirements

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

### Requirement: Anti-misattribution framing for quotes and reading notes
The system SHALL prepend a clear non-first-person background framing note before sending quoted material or reading reflections to the memory extraction engine, while preserving the original tag metadata and adding `gatekeeper_stage`, `gatekeeper_kind`, and `gatekeeper_quoted` metadata fields.

#### Scenario: Quote or reading reflection receives framing prefix
- **WHEN** a memo carries `#读书笔记`, `#摘抄`, `#人物/*`, or force-allowed `#言论` / `#言论/金句` (excluding `#言论/感悟`), or is classified by AI as `reading_reflection` or `quote_with_reflection`
- **THEN** the ingested `text` starts with the non-first-person framing prefix instructing the extractor not to treat quoted first-person text as the user's factual experience

#### Scenario: `#言论/感悟` does not force Stage-1 quote framing
- **WHEN** a memo carries `#言论/感悟` without `#读书笔记`, `#摘抄`, `#人物/*`, or other quote tags
- **THEN** Stage 1 sets `needs_quote_framing = false` so personal reflections are extracted directly as the user's thoughts (while Stage-2 AI may still set `needs_quote_framing = true` if the text quotes others)
