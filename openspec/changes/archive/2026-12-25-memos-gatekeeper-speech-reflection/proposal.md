# Change: Blacklist `#言论` (and bare `#金句`/`#词条`) while exempting `#言论/感悟`

## Why
In the user's Memos workflow, `#言论` (including `#言论/金句`, `#言论/段子`, `#言论/词条`, and bare `#金句`/`#词条`/`#段子`) is primarily used for collected quotes, excerpts, jokes, and dictionary entries rather than personal memories. At the same time, the user wants a dedicated `#言论/感悟` subtag to capture personal reflections as regular personal memory without triggering Stage-1 quote framing.

## What Changes
- **Blacklist rules**: Replace `"言论/段子"` and `"言论/词条"` with `"言论"`, `"金句"`, `"词条"` (keeping `"段子"` and all other existing blacklist entries unchanged).
- **Blacklist allow subtags**: Add `BLACKLIST_ALLOW_SUBTAGS = ("言论/感悟",)` so `#言论/感悟` (and nested subtags like `#言论/感悟/...`) are exempted from the `#言论` blacklist while remaining subject to other blacklist tags (e.g., `#不入记忆`) and minimum-length/AI checks.
- **Quote framing exemption**: Exclude `BLACKLIST_ALLOW_SUBTAGS` from Stage-1 `QUOTE_FRAMING_PREFIX_TAGS` matching so `#言论/感悟` is treated as personal reflection by default (while Stage-2 AI may still enable quote framing if the note quotes others).
- **Force-allow preservation**: Keep `QUOTE_FRAMING_PREFIX_TAGS` including `"言论/金句"` and `"言论"` so force-allowed quotes (`#入记忆`) still receive anti-misattribution framing.
- **Docs & tests**: Update `docs/memos-tag-convention.md` and `tests/test_memos_gatekeeper.py`.

## Impact
- Affected specs: `memos-ingestion`
- Affected code: `src/personal_memory/memos_gatekeeper.py`, `tests/test_memos_gatekeeper.py`, `docs/memos-tag-convention.md`
