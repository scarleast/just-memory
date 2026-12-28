## ADDED Requirements

### Requirement: Owner-controlled per-domain privacy sharing policy
The system SHALL persist per-owner privacy projection policies specifying which domains may contribute to a partner-visible projection and which partner `owner` identifiers are authorized to read it. By default, all cross-owner sharing SHALL be disabled (`enabled = false`), and `emotion_private` and `finance` SHALL default to excluded.

#### Scenario: Partner weather read blocked when owner has not opted in
- **WHEN** `owner = "user:partner"` requests the partner weather view for `target_owner = "user:scarleast"` while `user:scarleast` has sharing disabled or has not authorized `user:partner`
- **THEN** the system rejects the request with HTTP 403 Forbidden and returns no state information

#### Scenario: Owner toggles domain inclusion for partner projection
- **WHEN** `owner = "user:scarleast"` updates their privacy policy to enable partner sharing for `user:partner` with `allowed_domains = ["thought", "voice", "work"]` (excluding `finance` and `emotion_private`)
- **THEN** subsequent partner weather projections compute solely from `thought`, `voice`, and `work` inputs and ignore all `finance` and `emotion_private` records

### Requirement: Dual-layer privacy projection firewall (Weather Report, Not Wiretap)
The system SHALL project any partner-visible state view (`partner_weather`) strictly as low-resolution, redacted status signals (energy tier, stress tier, mood weather summary, and communication-style cues) and SHALL NEVER include raw `source_ref` pointers, verbatim quotes, exact financial amounts, locations, or third-party/private venting details.

#### Scenario: Partner weather view strips raw evidence and sensitive details
- **WHEN** an authorized partner (`user:partner`) reads `partner_weather` for `user:scarleast`
- **THEN** the response contains only redacted state tiers and communication guidance, omits `source_ref`, `raw_ref`, verbatim quotes, and excluded-domain data, and records an audit entry logging the cross-owner read

#### Scenario: Owner previews exact partner-visible projection
- **WHEN** `owner = "user:scarleast"` requests a preview of their own `partner_weather` projection
- **THEN** the system returns the exact redacted payload that an authorized partner would receive so the owner can verify comfort and privacy before or after opting in
