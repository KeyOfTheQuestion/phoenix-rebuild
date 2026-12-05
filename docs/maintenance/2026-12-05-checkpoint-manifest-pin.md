# Bind inspection to exact manifest bytes · 2026-12-05

Checkpoint inspection now returns `manifest_sha256` for the exact captured
`manifest.json` bytes. Python callers can optionally require that fingerprint
with `expected_manifest_sha256`; the CLI flag is `--expect-manifest-sha256`.
It requires 64 lowercase hexadecimal characters. Malformed values are refused
before filesystem access; a mismatch is refused after the bounded manifest read
and before metadata/source reads. A matching fingerprint continues all existing
format, file-set and artifact-hash validation. The manifest is read only once.
[Command details](../setup.md#pin-the-inspected-manifest).

This identifies input bindings even when no candidate exists. A candidate digest
alone does not distinguish different prompts, predecessors, verifiers or metadata.
Raw JSON whitespace and line endings affect this byte fingerprint. It does not
attest authorship, make reads atomic or establish a passing implementation. The
acceptance verdict remains null; inspection writes no files or public ledger row.
Validation errors keep values and paths out of diagnostics. Existing argparse
syntax-error behavior remains outside that validation boundary.

The first regressions failed on the missing API keyword/report fingerprint and
unrecognized CLI option. Four new controls cover matching pins for every
contract/stage pair, changed input with a rehashed manifest, byte-only manifest
reformatting, early malformed-pin refusal, manifest-only reads on mismatch,
and actual CLI outcomes. A matching pin still rejects an altered artifact.
All ten focused inspection tests passed, including the earlier no-execution,
special-file, metadata and byte-cap controls. An independent reviewer reran the
ten tests and found no blocker.
[Exact inspector, CLI, writer and controls](2026-12-05-inspection-sources/manifest.json).
These snapshots support inspection; run tests from the checkout rather than
using them as a standalone replay bundle.

All 204 unit tests passed on CPython 3.9.6 / SQLite 3.43.2. Independent reference
HTTP acceptance passed 19/19 and evidence audit passed.
[Observed unit summary](2026-12-05-inspection-sources/unit-summary.txt).
The separate delivery smoke invoked outside the checkout passed 70/70 using
today's actual AI inbox and current CLI. [Client report](2026-12-05-delivery-sources/python39.json),
[frozen source manifest](2026-12-05-delivery-sources/manifest.json).

Today's single bounded contract-002 reconstruction used authenticated Codex CLI
0.166.0 with its clean default configuration, at most two attempts and a
300-second generation timeout per attempt. Its first attempt passed 32/32;
no second attempt was needed. The required v1 migration fixture used successful
AI predecessor `20261103T023452Z-4ec8a9`. The CLI reported 88.966 generation seconds,
24,225 input tokens, 4,094 output tokens and 312 reasoning output tokens. Resolved
model identity and monetary cost remain unknown.
[AI report](../evidence/20261205T023246Z-83930f/report.json).

Separately, the latest successful v2 AI predecessor
`20261204T023747Z-5d8fb1` handed HTTP-created data and retention policies to today's
candidate. All eight continuity checks passed, with disclosed synthetic timestamp
aging. The complete frozen bundle remains outside the AI ledger and the 32-check
verdict. [Continuity report](2026-12-05-continuity/report.json).
The notebook adds only the new real AI attempt; historical evidence is unchanged.
