# Retain generated candidates before acceptance · 2026-12-01

`rebuild` now saves a unique private local checkpoint after validating generated
Python and before starting local or Docker acceptance. The checkpoint contains
the candidate, captured predecessor, exact contract/verifier package, prompt,
reported generator provenance and a null acceptance verdict. Its manifest is
written last. It is outside the generator workspace and remains ignored by Git.
[Inspection rules and limits](../setup.md#local-candidate-checkpoints).

This addresses the loss window between generation and public evidence publication
observed during the interrupted November 28 heartbeat. It cannot recover that
missing outcome retroactively. Interruption during generation, incomplete storage
writes, power loss and automatic recovery remain outside this improvement.
Checkpoints are not ledger rows or replay archives. A leftover can also mean
publication finished but cleanup did not: compare candidate hashes with published
reports before inferring anything. Nothing automatically executes or promotes it.
Existing local execution and publication trust boundaries remain unchanged.

The two initial integration regressions failed because no checkpoint existed
after interrupted verification or failed publication. The final six controls
exercise those cases, successful cleanup while preserving an older snapshot,
storage failure before evaluation, contract-001 frozen inputs, and an actual
synthetic child process calling `os._exit(23)` during evaluation. The abrupt-exit
control verifies the complete retained manifest and absent ledger without relying
on Python exception cleanup. These controls call no model. An independent code
review found no blocker; pre-existing contract-001 mutable-path publication
semantics were not changed or represented as protection against hostile code.
[Exact implementation, controls and observed unit output](2026-12-01-checkpoint-sources/manifest.json).

All 187 unit tests passed on CPython 3.9.6 / SQLite 3.43.2. Independent reference
HTTP acceptance passed 19/19, and the evidence audit passed. The full delivery
client run outside the checkout passed 70/70 against today's actual AI inbox.
[Client report](2026-12-01-delivery-sources/python39.json),
[frozen client source manifest](2026-12-01-delivery-sources/manifest.json).

Today's single bounded real contract-002 cycle used authenticated Codex CLI
0.166.0 with its clean default configuration, two attempts maximum and a
300-second generation timeout per attempt. The first attempt passed 32/32;
there was no second attempt. Its required v1 migration predecessor was successful
AI candidate `20261103T023452Z-4ec8a9`. The CLI reported 93.128 generation seconds,
25,189 input tokens, 4,013 output tokens and 184 reasoning output tokens. The
resolved model identity and monetary cost remain unknown. Normal publication
removed this attempt's checkpoint; no local checkpoints remained afterward.
[AI report](../evidence/20261201T023638Z-f6f524/report.json).

Separately, the newest successful v2 predecessor `20261127T023413Z-b1bdf7`
handed its HTTP-created data and retention policies to today's candidate. All
eight continuity checks passed, including disclosed synthetic timestamp aging.
The complete bundle stays outside the AI ledger and the 32-check verdict.
[Continuity report](2026-12-01-continuity/report.json).
The notebook adds only the new real AI attempt; prior evidence remains unchanged.
