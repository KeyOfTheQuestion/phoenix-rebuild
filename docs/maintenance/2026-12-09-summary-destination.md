# Summarize delivery attempts by receiver · 2026-12-09

`delivery-journal-summary --destination URL` counts journal attempts for the
exact receiver URL used at delivery time. Combine it with `--event-id ID` and
`--source ORIGIN` to distinguish deliveries of the same event to multiple
receivers. The summary uses the stored SHA-256 fingerprint of the full URL,
including its path and query. The three counters measure attempts, saved
receipts and attempts still unconfirmed.
[Command reference](../delivery.md#summarize-attempts-to-one-receiver-url).

J17 tests distinct paths and queries on the same receiver port, combined
filters, zero matches and both rejected and unknown outcomes with saved
receipts. The CLI check confirms that journal files retain their bytes, the
URL stays out of the result and no HTTP requests occur. J18 checks that
invalid receiver URLs are refused before SQLite access. D01 exercises the
combined filter against a receipt from an actual loopback delivery.

CPython 3.9.6 with SQLite 3.43.2 passed 213 unit tests, 19 independent HTTP
acceptance checks and the evidence audit. The delivery smoke suite ran outside
the checkout and passed 79/79. Its report binds the archived AI inbox and
the test and implementation files by SHA-256.
[Delivery report](2026-12-09-delivery-report.json).

The first contract-002 reconstruction attempt passed 32/32. The bounded cycle
used authenticated Codex CLI 0.166.0 with its clean default configuration, a
maximum of two attempts and a 300-second generation timeout per attempt.
The migration fixture used v1 AI predecessor `20261103T023452Z-4ec8a9`.
The CLI reported 99.1 generation seconds, 25,682 input tokens and 4,544 output
tokens, including 372 reasoning output tokens. The resolved model identity
and monetary cost remain unknown.
[Reconstruction report](../evidence/20261209T022951Z-692fa4/report.json).

The separate v2 handoff from `20261208T022919Z-5192c7` passed 8/8. The fixture
used data created over HTTP and backdated synthetic event timestamps while
the predecessor was stopped to test retention.
[Continuity report](2026-12-09-continuity/report.json).
