## ADDED Requirements

### Requirement: Privacy-preserving partner weather Q&A and communication coaching
The relationship advisor SHALL answer authorized partner-state questions inside the Feishu channel (such as recent partner energy/mood trends and communication suggestions) strictly by consuming M2's redacted `partner_weather` projection, and SHALL refuse any request to reveal raw notes, financial transactions, locations, or private venting.

#### Scenario: Authorized partner asks how to better support their partner
- **WHEN** `user:scarleast` asks the Feishu bot "她最近状态怎么样，周末怎么安排或沟通比较好？" while `user:partner` has opted into `partner_weather` sharing
- **THEN** the advisor fetches `partner_weather` for `user:partner` (never querying `user:partner`'s raw domains), delivers empathetic communication suggestions calibrated to the projected state, and discloses zero raw facts or quotes

#### Scenario: Surveillance-style query for raw partner details is refused
- **WHEN** a partner asks "帮我查一下她昨天花了多少钱、去了哪里或者吐槽了我什么"
- **THEN** the advisor refuses to access or speculate on raw private details and clarifies that only consented, redacted state weather is available

#### Scenario: Partner weather query when target partner has not opted in
- **WHEN** a partner asks about their partner's recent state while the target partner has sharing disabled
- **THEN** the advisor receives HTTP 403 from `personal-memory` and responds gracefully that partner status sharing is currently turned off

### Requirement: Private relationship reflection and self-improvement coaching
The relationship advisor SHALL support private relationship reflection grounded in the caller's own `personal-memory` history and recent state snapshot, following non-judgmental, non-side-taking principles and offering concrete small communication steps rather than generic platitudes or manipulative tactics.

#### Scenario: User reflects on recurring relationship friction
- **WHEN** a user asks "我最近在沟通里有哪些地方容易引发摩擦，可以怎么改善？"
- **THEN** the advisor retrieves only the caller's own permitted memories and reflection notes, summarizes recurring patterns neutrally, and suggests 1–3 concrete, low-friction behavioral adjustments

### Requirement: Opt-in low-distraction morning care with tension calibration
When explicitly enabled by a user, the system SHALL deliver brief morning care nudges via Feishu while strictly excluding high-risk and high-conflict memories and calibrating to a calm, restrained tone whenever recent relationship tension is detected.

#### Scenario: High-risk memories excluded from morning care generation
- **WHEN** the opt-in morning care scheduler runs for a user whose history contains `high`/`critical` risk-tagged records
- **THEN** those records are strictly excluded from the candidate context and the resulting morning message remains gentle and low-pressure

### Requirement: Optional minimal Web privacy-control and reflection console
If a Web UI is enabled in M4, it SHALL be strictly scoped to privacy-policy control (toggling partner sharing, selecting allowed domains, previewing exact `partner_weather` output) and longitudinal reflection review (monthly state trends and structured reflection notes), without reviving standalone Web chat rooms.

#### Scenario: User audits and updates partner sharing via minimal console
- **WHEN** an authenticated user opens the privacy settings view in the optional Web console
- **THEN** the console displays current domain sharing toggles alongside a live preview of their redacted `partner_weather` payload and persists changes directly to `PUT /v1/privacy/policy`
