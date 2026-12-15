# Pin a runtime matrix replay · 2026-12-15

`replay-matrix --expect-manifest-sha256 DIGEST` verifies the exact supplied
manifest once and binds all runtime observations to that digest. A mismatch
refuses before interpreter lookup or artifact payload reads. A match still
requires the standard ledger, hash and report checks.
[Command reference](../setup.md#pin-a-runtime-matrix).

A control reformats an otherwise valid manifest and verifies refusal before
the matrix reads payloads or resolves interpreters. A second control replaces
source files after the audit and confirms that two invocations still run the
same verified bytes and report the pinned digest.

On CPython 3.9.6 with SQLite 3.43.2, 222 unit tests and 19 independent HTTP
acceptance checks passed. The public evidence audit also passed.

The first contract-002 reconstruction attempt passed 32/32 using authenticated
Codex CLI 0.166.0 with its clean default configuration, a two-attempt cap and
a 300-second generation limit per attempt. The migration fixture used v1 AI
predecessor `20261103T023452Z-4ec8a9`. The CLI reported 91.786 generation
seconds, 21,343 input tokens, 4,186 output tokens and 22 reasoning output tokens.
The resolved model identity and monetary cost remain unknown.
[Reconstruction report](../evidence/20261215T022732Z-9a9db0/report.json).

The pinned matrix replay passed 32/32 on CPython 3.9.6 with SQLite 3.43.2
and 32/32 on CPython 3.14.6 with SQLite 3.53.3. The separate v2 handoff from
`20261214T023502Z-ab0009` passed 8/8. It created data over HTTP and aged
synthetic event timestamps while the predecessor was stopped to exercise
retention.
[Pinned matrix report](2026-12-15-pinned-matrix.json) · [Handoff report](2026-12-15-continuity/report.json).
