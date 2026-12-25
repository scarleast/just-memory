## 1. Implementation
- [x] 1.1 Add `BLACKLIST_ALLOW_SUBTAGS = ("言论/感悟",)` and update `BLACKLIST_EXACT_OR_PREFIX_TAGS`, `_has_blacklist_tag`, and `_has_quote_tag` in `src/personal_memory/memos_gatekeeper.py`.
- [x] 1.2 Update `tests/test_memos_gatekeeper.py` to cover `#言论`, `#言论/金句`, `#金句`, `#词条`, `#言论/感悟`, `#言论/感悟/工作`, `#言论/感悟` + `#不入记忆`, force-allow `#言论`/`#言论/金句` + `#入记忆`, and webhook flow.
- [x] 1.3 Update `docs/memos-tag-convention.md` to document `#言论` blacklisting, bare `#金句`/`#词条`/`#段子`, and `#言论/感悟` exemption.

## 2. Verification & Rollout
- [x] 2.1 Run full `pytest` suite on `152`.
- [x] 2.2 Archive OpenSpec change, commit & push to `origin main`, build & push Docker image.
- [x] 2.3 Deploy to LXC, run 4 synthetic webhook live tests, clean up synthetic test data, and verify `memory_stats`.
