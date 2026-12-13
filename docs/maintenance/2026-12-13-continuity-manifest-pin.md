# Pin a continuity replay bundle · 2026-12-13

`replay-continuity --expect-manifest-sha256 DIGEST` requires exact manifest
bytes recorded from a trusted copy. Replay now reports the SHA-256 of the
manifest it used. Payload hashes and report bindings still have to match.
[Command reference](../setup.md#pin-a-continuity-bundle).

The controls reject malformed pins before filesystem access and reject a
byte-different manifest with identical JSON before reading report or source
bytes. A matching pin still rejects a changed candidate. The CLI test
checks a successful pinned replay and confirms the archive keeps its bytes.

On CPython 3.9.6 with SQLite 3.43.2, 219 unit tests passed after reconstruction
finished writing the ledger. An earlier concurrent run caught that ledger
change. The independent HTTP checks passed 19/19 and the evidence audit passed.

The first contract-002 attempt passed 32/32 using authenticated Codex CLI
0.166.0 with its clean default configuration, a two-attempt cap and a
300-second generation limit per attempt. The migration fixture used v1 AI
predecessor `20261103T023452Z-4ec8a9`. The CLI reported 91.942 generation
seconds, 25,955 input tokens, 4,258 output tokens and 296 reasoning output
tokens. Resolved model identity and monetary cost remain unknown.
[Reconstruction report](../evidence/20261213T023318Z-604039/report.json).

The separate v2 handoff from `20261212T023550Z-fd5a93` passed 8/8. The
fixture created data over HTTP and backdated synthetic event timestamps
while the predecessor was stopped to exercise retention. Replay of the
same bundle with its exact manifest digest also passed 8/8.
[Handoff report](2026-12-13-continuity/report.json) · [Pinned replay](2026-12-13-pinned-continuity-replay.json).
