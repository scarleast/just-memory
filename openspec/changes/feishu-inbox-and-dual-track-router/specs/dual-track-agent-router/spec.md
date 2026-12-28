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

### Requirement: Three-way fast-track intent dispatch (Capture, Converse, Query)
For non-high-risk turns, the fast-track router SHALL classify the interaction into Capture (silent归档 with minimal emoji or one-line confirmation), Converse (empathic emotional support or general assistant), or Query (retrieving memories and M2 state snapshots from `personal-memory`).

#### Scenario: Casual life capture receives minimal non-intrusive acknowledgment
- **WHEN** a user in `idle` state sends a brief factual memo ("明天早上九点半开产品评审")
- **THEN** the router dispatches Capture, persists the note to the appropriate `personal-memory` domain, and replies with a concise acknowledgment or Feishu emoji reaction instead of lecturing or over-empathizing

#### Scenario: Memory or state question queries personal-memory
- **WHEN** a user asks "我最近两周主要在焦虑什么？"
- **THEN** the router dispatches Query, calls `personal-memory` search and state snapshot endpoints for that user's `owner`, and synthesizes a grounded answer

### Requirement: Slow-track asynchronous session commit and small-talk filtering
The system SHALL evaluate completed conversational sessions asynchronously (triggered by idle timeout or `/done`) as a whole segment rather than per message, discarding ephemeral small talk and persisting distilled memories or structured notes into the user's appropriate `personal-memory` domain.

#### Scenario: Ephemeral greetings are filtered out without polluting memory
- **WHEN** a short conversational session consists only of "在吗" / "测试一下" / "好的晚安" and times out
- **THEN** the slow-track committer classifies the segment as ephemeral small talk and writes zero records to `personal-memory`

#### Scenario: Substantive emotional session persists distilled memory after idle timeout
- **WHEN** a multi-turn `emotion_support` session goes idle after the inactivity window
- **THEN** the slow-track committer reviews the full session, extracts distilled facts/reflection summaries, and ingests them idempotently into `personal-memory` under the user's permitted domain
