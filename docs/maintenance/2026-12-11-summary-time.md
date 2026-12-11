# Summarize delivery attempts by start time · 2026-12-11

`delivery-journal-summary` accepts an inclusive `--since` and exclusive
`--until` in UTC. Operators can give either bound or both and combine them with
event, source and receiver filters. The read-only query compares the attempt's
recorded start time and counts receipts as of the read.
[Command reference](../delivery.md#summarize-attempts-by-start-time).

J19 checks a whole-second start, rows a microsecond before each boundary,
the exact end, both one-sided filters and an empty window. The real CLI
check combines the time window with an event and verifies that the journal
bytes and HTTP request counts stay the same. J20 checks invalid UTC input
and reversed bounds before SQLite access. D01 applies a bound from the
recorded start time of a real loopback delivery.

CPython 3.9.6 with SQLite 3.43.2 passed 215 unit tests, 19 independent HTTP
acceptance checks and the evidence audit. The delivery smoke suite passed
81/81 when invoked from outside the checkout. The report links the archived
AI inbox and the implementation and test files by SHA-256.
[Delivery report](2026-12-11-delivery-report.json).

The first contract-002 reconstruction attempt passed 32/32 using authenticated
Codex CLI 0.166.0 with its clean default configuration. The cycle allowed two
attempts with a 300-second generation limit each. The migration fixture used
the v1 AI predecessor `20261103T023452Z-4ec8a9`. The CLI reported 102.732
generation seconds, 24,249 input tokens, 3,967 output tokens and 105 reasoning
output tokens. The resolved model identity and monetary cost remain unknown.
[Reconstruction report](../evidence/20261211T023034Z-342e49/report.json).

The separate v2 handoff from the latest successful candidate,
`20261209T022951Z-692fa4`, passed 8/8. The fixture created data over HTTP
and backdated synthetic event timestamps while the predecessor was stopped to
exercise retention.
[Continuity report](2026-12-11-continuity/report.json).
