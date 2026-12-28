## ADDED Requirements

### Requirement: State snapshot and privacy projection REST endpoints
The system SHALL expose Bearer-Token-authenticated REST endpoints at `GET /v1/state/snapshot` (cached read), `POST /v1/state/snapshot` (on-demand refresh), `GET /v1/state/partner-weather` (privacy-projected cross-owner read), and `GET/PUT /v1/privacy/policy` (owner-controlled sharing preferences), enforcing caller token policies and owner consent rules.

#### Scenario: Unauthenticated request to state or privacy endpoints rejected
- **WHEN** a client calls `GET /v1/state/snapshot`, `GET /v1/state/partner-weather`, or `GET /v1/privacy/policy` without a valid Bearer Token
- **THEN** the system responds with HTTP 401 Unauthorized

#### Scenario: Owner reads and refreshes personal state snapshot over REST
- **WHEN** an authenticated caller authorized for `owner = "user:scarleast"` invokes `POST /v1/state/snapshot` with `{"window": "7d"}` and subsequently calls `GET /v1/state/snapshot?window=7d`
- **THEN** `POST` generates and persists the snapshot with `source_ref` evidence chains and `GET` returns the cached snapshot with HTTP 200

#### Scenario: Authorized partner fetches redacted partner weather over REST
- **WHEN** an authenticated partner token authorized by the target owner's privacy policy calls `GET /v1/state/partner-weather?target_owner=user:scarleast&window=7d`
- **THEN** the system returns HTTP 200 containing only the redacted `partner_weather` projection and logs an audit entry

### Requirement: State snapshot, partner weather, and cognition MCP tools
The system SHALL extend the remote Streamable HTTP MCP server at `/mcp` with `memory_state_snapshot`, `memory_partner_weather`, `memory_build_graph`, and `memory_sweep`, dynamically surfaced in `GET /guide` and `GET /llms.txt` and enforcing token and privacy policies.

#### Scenario: AGY retrieves personal state snapshot via MCP
- **WHEN** an authorized MCP client invokes `memory_state_snapshot(window="7d", refresh=False)`
- **THEN** the MCP server enforces owner read permissions and returns the owner's latest structured state snapshot with evidence citations

#### Scenario: MCP tool triggers graph build or sweep under write policy
- **WHEN** an authorized MCP client invokes `memory_build_graph` or `memory_sweep` while prerequisites (`HY_MEMORY_ENABLE_GRAPH=true` or `HY_MEMORY_MODE=ultra`) are enabled
- **THEN** the MCP server enforces write permissions and executes the requested cognition operation, returning structured summary metrics (or a clear precondition error when disabled)

#### Scenario: Partner MCP client queries redacted partner weather
- **WHEN** an authorized partner MCP client invokes `memory_partner_weather(target_owner="user:scarleast", window="7d")`
- **THEN** the MCP server enforces the owner's privacy policy and returns only the redacted weather projection without leaking raw memories or source pointers

### Requirement: State snapshot and privacy operational CLI commands
The system SHALL extend the local CLI with `state-snapshot`, `partner-weather`, and `privacy-policy` subcommands supporting `--owner`, `--window`, `--refresh`, and `--json` flags for operator inspection and scheduled jobs.

#### Scenario: Operator refreshes and inspects state snapshot via CLI
- **WHEN** an operator runs `personal-memory state-snapshot --owner user:scarleast --window 7d --refresh --json`
- **THEN** the CLI generates and prints the structured snapshot JSON with evidence references
