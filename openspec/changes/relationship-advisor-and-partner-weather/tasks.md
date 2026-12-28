# Tasks: Relationship Advisor & Partner Weather Loop (M4)

## 1. Partner Weather Q&A & Relationship Advisor Prompts

- [ ] 1.1 Port core relationship coaching principles, non-side-taking guardrails, and structured reflection note templates from `/home/weipeiru/projects/emotion-store/docs/ai/Agent_Prompt_Strategy_v0.1.md` into the Feishu advisor prompt module, verifying prompt assembly and safety constraints via unit tests.
- [ ] 1.2 Add partner-weather intent route and tool binding in the M3 Feishu router calling exclusively M2 `GET /v1/state/partner-weather` / `memory_partner_weather`, plus explicit refusal handling for surveillance queries and 403 disabled-sharing responses; verify with mocked cross-owner authorization and prompt-injection tests.

## 2. Private Reflection & Opt-In Morning Care

- [ ] 2.1 Implement private relationship self-reflection handler querying only the caller's own `personal-memory` history and state snapshot to produce neutral pattern summaries and 1–3 concrete small actions; verify isolation and output structure via unit tests.
- [ ] 2.2 Implement opt-in low-distraction morning care generator with strict exclusion of `high`/`critical` risk records and restrained tone calibration during relationship tension; verify risk-filtering and opt-in gate with unit tests.

## 3. Consent Preview & Optional Minimal Web Console Evaluation

- [ ] 3.1 Add Feishu interactive command/card flow allowing each partner to preview their exact projected `partner_weather` payload and toggle `partner_sharing_enabled` / `allowed_domains` via `PUT /v1/privacy/policy`; verify end-to-end policy update tests.
- [ ] 3.2 Run a 2-week real couple trial evaluating helpfulness, tone, and privacy comfort; document go/no-go decision on unfreezing a minimal Web privacy-control and monthly reflection timeline view in `docs/roadmap.md`.

## 4. Full Validation

- [ ] 4.1 Run `uv run ruff check` and `uv run pytest` across the advisor, privacy-firewall, and safety test suites, confirming zero cross-owner leakage and 100% pass.

## Workflow follow-up

- Archive `relationship-advisor-and-partner-weather` after real-couple trial and safety verification succeed.
- Update `docs/roadmap.md` marking M4 complete.
