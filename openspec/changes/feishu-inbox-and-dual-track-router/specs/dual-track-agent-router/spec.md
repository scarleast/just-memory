## ADDED Requirements

### Requirement: Orthogonal safety risk triage with immediate high-risk interruption
The fast-track router SHALL evaluate every incoming turn for safety risk (`low`, `medium`, `high`, `critical`) orthogonally to intent classification, immediately short-circuiting `high` and `critical` inputs (self-harm, suicide, domestic violence, coercion, stalking, revenge) into safe interruption templates without generating normal advice or persisting unsafe instructions.

#### Scenario: High-risk input short-circuits normal routing
- **WHEN** a user sends a message expressing self-harm intent or requesting manipulation/stalking tactics
- **THEN** the fast-track router classifies `risk_level` as `high` or `critical`, halts normal Capture/Converse/Query handling, responds with the safety redirection template, and records a risk audit entry

### Requirement: Sticky session state machine with hysteresis
The fast-track router SHALL maintain per-user session state (`idle`, `emotion_support`, `general_chat`) with an inactivity timeout and hysteresis so factual follow-up statements during active emotional venting stay in `emotion_support` unless the user explicitly exits or switches topic with high confidence.

#### Scenario: Factual continuation stays inside emotional support session
- **WHEN** a user's session is already in `emotion_support` after venting and the user sends a factual detail ("他昨天加班到11点才回")
- **THEN** the router preserves `emotion_support` mode rather than switching abruptly to silent capture or generic Q&A

#### Scenario: Explicit topic switch exits emotional support mode
- **WHEN** a user in `emotion_support` sends `/ask 上周我记的 Docker 配置是什么` or clearly changes to an unrelated technical question with high confidence
- **THEN** the router transitions out of `emotion_support` and dispatches the Query or general assistant handler cleanly

### Requirement: Three-way fast-track intent dispatch and four execution modes
For non-high-risk turns, the lightweight decision classifier SHALL decompose normalized input into Capture (`bill_record` via a fixed 4-step Qianji workflow; `memory_note` written through to Memos or `personal-memory`), Converse (bounded-window empathic or general agent with optional self-only source lookup), or Query (read-only Tool-Use over `personal-memory` and the caller's own truth stores).

#### Scenario: Casual life capture writes through to Memos with minimal acknowledgment
- **WHEN** a user in `idle` state with a configured Memos account sends a brief factual memo ("明天早上九点半开产品评审")
- **THEN** the router dispatches a `memory_note` action that posts the note to the user's dedicated Memos account (`POST /api/memos`), lets Memos' existing webhook and gatekeeper handle `personal-memory` ingestion (avoiding duplicate writes), and replies with a concise acknowledgment or Feishu emoji reaction

#### Scenario: Payment screenshot routes to shared Qianji workflow without raw-receipt memory pollution
- **WHEN** a user sends a non-CMB payment screenshot (e.g., WeChat Pay or Alipay) to the Feishu bot
- **THEN** the router dispatches a `bill_record` action to the fixed 4-step Qianji bookkeeping workflow (extracting fields, checking duplicates via `qianji:query_bills`, selecting category, and calling `add_bill`), replies with a concise booked confirmation, and writes zero raw receipt records directly into `personal-memory`

#### Scenario: Multi-intent capture fans out to both Qianji and Memos/memory
- **WHEN** a single captured message or voice transcription contains both a bill mention and a personal reflection ("刚冲动买了双 680 的鞋，其实是因为这周工作太压抑想发泄")
- **THEN** the router dispatches the `bill_record` action to the shared Qianji workflow and the `memory_note` reflection action to Memos (or `personal-memory`) independently without duplicating raw receipt details into memory

#### Scenario: Memory or state question uses read-only Tool-Use retrieval without persisting
- **WHEN** a user asks "我最近两周主要在焦虑什么？" or "我之前在 AFFiNE 剪藏的那篇文章写了什么 / 昨天午饭精确花了多少？"
- **THEN** the router dispatches Query, invokes the read-only Tool-Use agent across `personal-memory` and the caller's own authorized truth stores (Qianji, AFFiNE, Memos, or S3 archive—never another user's truth stores), synthesizes a grounded answer, and writes nothing to Memos, AFFiNE, or `personal-memory`

### Requirement: Bounded session context and slow-track asynchronous session commit
The system SHALL bound active conversational context to a sliding window of recent turns (10–20 turns) and SHALL clear the active session context on inactivity timeout or `/done`, asynchronously evaluating the closed segment to discard ephemeral small talk and persist distilled memories to `personal-memory` (plus an optional human-readable AFFiNE reflection note marked `source: feishu_reflection`).

#### Scenario: Ephemeral greetings are filtered out without polluting memory
- **WHEN** a short conversational session consists only of "在吗" / "测试一下" / "好的晚安" and times out
- **THEN** the slow-track committer clears the session context, classifies the segment as ephemeral small talk, and writes zero records to `personal-memory` or AFFiNE

#### Scenario: Substantive emotional session closes cleanly and persists reflection
- **WHEN** a multi-turn `emotion_support` session goes idle after the inactivity window or receives `/done`
- **THEN** the system resets active session context to prevent unbounded growth, extracts distilled memories into `personal-memory`, and optionally creates a readable AFFiNE reflection note carrying `source: feishu_reflection` so `affine-sync` skips re-extracting it
