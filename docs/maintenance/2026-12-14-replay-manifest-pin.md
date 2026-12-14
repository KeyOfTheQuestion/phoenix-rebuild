# Pin a published reconstruction replay · 2026-12-14

`replay RUN_ID --expect-manifest-sha256 DIGEST` requires the exact manifest
from a trusted copy. The check happens before the replay reads source or
report bytes and applies before either local or Docker execution. The fresh
pinned result records the verified digest.
[Command reference](../setup.md#pin-a-published-replay).

The regression controls reject malformed pins before ledger access and
check that a byte-different but equivalent JSON manifest causes no payload
read or Docker invocation. A matching manifest still rejects a changed
candidate. The Docker path uses a simulated runner in the pin-specific
unit controls. The actual pinned replay ran locally.

On CPython 3.9.6 with SQLite 3.43.2, 221 unit tests passed, along with 19
independent HTTP acceptance checks and the evidence audit.

The first contract-002 reconstruction attempt passed 32/32 using authenticated
Codex CLI 0.166.0 and its clean default configuration. The cycle allowed up
to two attempts with a 300-second generation limit each. The migration fixture
used v1 AI predecessor `20261103T023452Z-4ec8a9`. The CLI reported 95.197
generation seconds, 25,957 input tokens, 4,374 output tokens and 213 reasoning
output tokens. The resolved model identity and monetary cost remain unknown.
[Reconstruction report](../evidence/20261214T023502Z-ab0009/report.json).

The pinned local replay of that published archive passed 32/32 on CPython
3.9.6 and SQLite 3.43.2. The separate v2 handoff from
`20261213T023318Z-604039` passed 8/8. The handoff creates data over HTTP and
backdates synthetic timestamps while the predecessor is stopped to exercise
retention.
[Pinned replay](2026-12-14-pinned-replay.json) · [Handoff report](2026-12-14-continuity/report.json).
