# Generated candidate checkpoint implementation plan

Goal: retain generated candidates and captured verification inputs across process interruption without inventing a verdict.
Architecture: write a private, unique local directory after generation and syntax validation, before evaluation; write a hash manifest last. Remove only that directory after public publication succeeds. Checkpoints are not ledger records and are never automatically executed or promoted.
Tech stack: Python 3.9+ standard library; existing local/Docker rebuild paths.

- [x] Reproduce loss on interruption with the synthetic CLI; check complete v2 inputs, predecessor, prompt and provenance, plus no ledger/retry.
- [x] Save unique checkpoints under ignored `.phoenix/rebuild-checkpoints`, including both contract profiles; retain incomplete writes and abort before evaluation on write failure.
- [x] Verify abrupt subprocess exit, publication failure, normal cleanup and preservation of older checkpoints; do not forward checkpoints into generator workspaces.
- [x] Run full unit checks, independent HTTP acceptance and audit. Perform one bounded real daily reconstruction; preserve failures. Check v2 continuity separately if a successful candidate is available.
- [x] Keep bilingual docs consistent and complete independent review.
- [ ] Commit, push and check CI/Pages and deployed bytes (publication gate after this plan is committed).

Limits: process-exit preservation, not power-loss durability or a hostile-code sandbox. No automatic recovery, credential storage, model override or acceptance claim for a pending checkpoint.
