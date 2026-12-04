# Inspect checkpoint consistency without execution · 2026-12-04

`python3 -m phoenix inspect-checkpoint DIRECTORY` now checks both supported local
checkpoint stages for contracts 001 and 002. It validates metadata, the exact
artifact set and every stored digest with bounded reads. Consistent files return
`status: consistent` and `acceptance_verdict: null`, plus a candidate digest when
present. Incomplete, changed, unsupported or oversized inputs exit 2 with a static
diagnostic that does not echo private paths or source. No source is compiled or
imported; no subprocess/model is started; no files or ledger rows are written.
[Command, format and limits](../setup.md#read-only-checkpoint-inspection).

This helps inspect materials left after interruption without inferring an AI
outcome. The owner controls files and hashes: consistency does not establish
correctness, authorship or model completion. Reads are not an atomic filesystem
snapshot or a hostile-filesystem boundary. Manifest/metadata/per-artifact/total
byte limits are documented separately from any storage-time guarantee.
Unknown future formats are refused rather than silently interpreted.

The first CLI regression failed because the command did not exist. Six focused
controls now cover all four contract/stage combinations, unchanged bytes and
absent execution, actual CLI success/refusal, missing/truncated/changed/extra
files, rehashed invalid metadata, unsafe/duplicate manifest fields, symlinks,
directories/FIFO artifacts and byte caps. Invalid-Python source and raising
verifier/support fixtures remain inspectable as consistent bytes. The trusted
inspector is imported before the test blocks compilation and subprocess calls;
that correction avoids confusing Python's own module import with checkpoint
source execution. Independent review found no blocking issue.
[Exact inspector, CLI, checkpoint writer and control sources](2026-12-04-inspection-sources/manifest.json).
These maintenance snapshots are for inspection; run the tests from the checkout,
not as a standalone archive replay format.

All 200 unit tests passed on CPython 3.9.6 / SQLite 3.43.2. Independent reference
HTTP acceptance passed 19/19 and evidence audit passed.
[Observed unit output](2026-12-04-inspection-sources/unit-summary.txt).
The separate delivery smoke run outside the checkout passed 70/70 against today's
actual AI inbox and current CLI. [Client report](2026-12-04-delivery-sources/python39.json),
[frozen client source manifest](2026-12-04-delivery-sources/manifest.json).

Today's single bounded contract-002 reconstruction used existing authenticated
Codex CLI 0.166.0 with its clean default configuration, at most two attempts and
a 300-second generation timeout each. The first attempt passed 32/32 and no
second attempt occurred. Its v1 migration fixture used successful AI predecessor
`20261103T023452Z-4ec8a9`. The CLI reported 103.348 generation seconds, 24,229 input
tokens, 4,267 output tokens and 390 reasoning output tokens. Resolved model
identity and monetary cost remain unknown.
[AI report](../evidence/20261204T023747Z-5d8fb1/report.json).

Separately, the latest successful v2 AI predecessor
`20261203T023134Z-4a26c9` handed HTTP-created data and policies to today's candidate.
All eight continuity checks passed with disclosed synthetic timestamp aging.
That complete bundle remains outside the AI ledger and the 32-check verdict.
[Continuity report](2026-12-04-continuity/report.json).
The notebook adds only the new real AI attempt; historical evidence is unchanged.
