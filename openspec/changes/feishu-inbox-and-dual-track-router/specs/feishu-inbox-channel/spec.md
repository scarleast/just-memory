## ADDED Requirements

### Requirement: Zero-install Feishu Bot event intake and owner identity binding
The system SHALL receive direct messages (text, images including payment screenshots, voice audio, and forwarded messages) from a Feishu Bot over long-connection event intake so family members require no Tailscale or self-hosted client setup, and SHALL map each verified Feishu `open_id` strictly to a single configured `personal-memory` `owner` and Bearer token while rejecting unbound senders.

#### Scenario: Bound family member sends direct message in Feishu
- **WHEN** a family member whose Feishu `open_id` is bound to `owner = "user:partner"` sends a text or voice message to the bot
- **THEN** the channel normalizes the input into a turn scoped exclusively to `user:partner` and routes it using `user:partner`'s dedicated `personal-memory` credentials

#### Scenario: Unbound Feishu sender is rejected safely
- **WHEN** an unknown Feishu `open_id` not present in the identity binding table messages the bot
- **THEN** the bot does not invoke the memory gateway or LLM router and replies with a neutral onboarding-required notice

### Requirement: Sliding-window message burst aggregation
The system SHALL buffer rapid consecutive messages from the same Feishu user within a configurable sliding debounce window (default 1.5–3 seconds) and merge them into a single logical turn before invoking the router, preventing fragmented emotional venting from triggering duplicate or misclassified replies.

#### Scenario: Rapid multi-message burst merges into one turn
- **WHEN** a user sends 4 short messages within 2 seconds during emotional venting
- **THEN** the channel merges all 4 messages in chronological order into one combined turn and invokes the router and response agent exactly once

### Requirement: Deterministic slash-command escape hatches
The system SHALL recognize explicit slash prefixes (`/note`, `/ask`, `/done`) prior to LLM triage, forcing deterministic routing to Capture, Query, or explicit session closure respectively.

#### Scenario: Explicit /note command forces silent capture
- **WHEN** a user sends `/note 明天提醒预约体检`
- **THEN** the system bypasses LLM intent classification, ingests the note into `personal-memory`, and replies with a lightweight confirmation without starting an extended conversation

#### Scenario: Explicit /done command closes active session and triggers slow-track commit
- **WHEN** a user in an active conversational session sends `/done`
- **THEN** the system resets the session mode to `idle` and immediately schedules slow-track session evaluation and commit
