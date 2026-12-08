# Summarize delivery attempts by source · 2026-12-08

`delivery-journal-summary --source ORIGIN` counts attempts from one inbox
service. Combine it with `--event-id ID` to distinguish the same event ID
across services. The query uses the same validated origin fingerprint as
`delivery-history`. The original string matters, including a trailing slash.
The three counters describe total attempts, saved receipts and attempts still
unconfirmed. [Command reference](../delivery.md#summarize-attempts-from-one-inbox-origin).

J15 checks the same event ID across different origins and distinguishes an origin
with and without a trailing slash. It also checks source-only counts, an absent
origin, actual CLI output, unchanged journal bytes and zero HTTP requests.
J16 checks that an invalid origin is refused before database access. D01
checks the combined filter against a receipt produced by real loopback delivery
from the new AI inbox.

CPython 3.9.6 with SQLite 3.43.2 passed 211 unit tests, 19 independent HTTP
acceptance checks and the evidence audit. The delivery smoke suite ran outside
the checkout and passed 77/77. The report records source hashes for the files
in this commit and the archived AI inbox. [Delivery report](2026-12-08-delivery-report.json).

The first attempt of today's bounded contract-002 rebuild passed 32/32. It
used authenticated Codex CLI 0.166.0 with its clean default configuration,
a maximum of two attempts and a 300-second generation timeout per attempt.
The migration fixture used v1 AI predecessor `20261103T023452Z-4ec8a9`.
The CLI reported 96.245 generation seconds, 24,227 input tokens, 4,129 output
tokens and 152 reasoning output tokens. Resolved model identity and monetary
cost remain unknown. [Reconstruction report](../evidence/20261208T022919Z-5192c7/report.json).

The separate v2 handoff passed 8/8 using the latest successful predecessor,
`20261207T023558Z-721b8b`. It checked HTTP-created data and retention policies
with disclosed synthetic timestamp aging. [Continuity report](2026-12-08-continuity/report.json).
