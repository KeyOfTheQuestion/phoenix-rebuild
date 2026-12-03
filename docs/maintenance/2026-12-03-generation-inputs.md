# Retain inputs before model invocation · 2026-12-03

`rebuild` now saves a private input-only checkpoint before each model call under
ignored `.phoenix/generation-checkpoints/`. It captures the exact prompt, public
contract, frozen verifier package and predecessor, with initial provenance,
unknown usage and a null acceptance verdict. It contains no candidate code.
The manifest is written last. The provider workspace still contains only the
contract and response schema. [Format and limits](../setup.md#pre-generation-input-checkpoints).

This closes the input-loss window seen during the recent interrupted model
invocations; it does not recover their missing outcomes retroactively. A later
process exit leaves this snapshot for manual inspection. A successful publication,
including a generation-failure report, retires only this invocation's input copy.
Older input snapshots and the separate validated-candidate checkpoints remain
independent. A publication error retains both stages when both have been written.
A checkpoint storage fault stops before model use, without another attempt.
Existing v1 generation-failure public artifacts are not expanded by this change.
A leftover alone does not establish that model execution finished or failed,
since publication may have completed before cleanup. No automatic execution,
recovery, promotion, credential storage or power-loss durability is introduced.

The first regressions showed missing input snapshots after interruption and
abrupt child exit, plus no storage-error gate before model use. The five new
controls cover those cases, preservation of an older intent after publication,
and exact v1 inputs in local/requested-container modes. Existing controls also
check complete v2 input capture, fresh provider workspaces, failure publication,
retry feedback and the later candidate checkpoint. The abrupt-exit control uses
a real synthetic child process calling `os._exit(24)` at the fake CLI boundary;
it makes no model call and relies on no Python cleanup handler. All 33 rebuild
adapter checks passed. Independent review found no blocking issue.
[Exact writer and control sources](2026-12-03-generation-sources/manifest.json).

All 194 unit tests passed on CPython 3.9.6 / SQLite 3.43.2; independent reference
HTTP acceptance passed 19/19 and evidence audit passed.
[Observed unit summary](2026-12-03-generation-sources/unit-summary.txt).
The separate delivery smoke invoked outside the checkout passed 70/70 against
today's actual AI inbox. [Client report](2026-12-03-delivery-sources/python39.json),
[frozen source manifest](2026-12-03-delivery-sources/manifest.json).

Today's single bounded contract-002 reconstruction used existing authenticated
Codex CLI 0.166.0 and its clean default configuration, with two attempts maximum
and a 300-second generation timeout per attempt. The first attempt passed 32/32;
no second attempt occurred. The migration fixture used successful v1 AI predecessor
`20261103T023452Z-4ec8a9`. The CLI reported 95.076 generation seconds, 24,255 input
tokens, 4,366 output tokens and 371 reasoning output tokens. Resolved model
identity and monetary cost remain unknown. No input-only or validated-candidate
checkpoints remained after this successful publication.
[AI report](../evidence/20261203T023134Z-4a26c9/report.json).

Separately, the latest successful v2 AI implementation
`20261201T023638Z-f6f524` handed its HTTP-created data and policies to today's
candidate. All eight continuity checks passed, with disclosed synthetic timestamp
aging. Its complete frozen bundle remains outside the AI ledger and the 32-check
reconstruction verdict. [Continuity report](2026-12-03-continuity/report.json).
The notebook adds only the new real AI attempt; historical bundles are unchanged.
