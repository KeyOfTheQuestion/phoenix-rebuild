# Summarize receipt presence for an event · 2026-12-07

`delivery-journal-summary --journal FILE --event-id ID` now counts all local
attempts matching one exact stored event ID. Python callers can pass
`delivery_summary(path, event_id=identifier)`. The existing header-compatible
ID validator runs before database access, and a bound equality predicate
selects rows before the single read-only aggregation. Omitting the option
retains whole-journal counts; a nonmatching ID returns zeros.
[Command semantics](../delivery.md#summarize-one-stored-event-id).

Matching preserves case and spaces and covers the selected ID across source
and receiver fingerprints in this journal. The output retains its count-only
shape without echoing the supplied ID. Receipt presence still does not imply
successful delivery: saved rejected or uncertain outcomes count as finished,
and unconfirmed rows never authorize a resend. No HTTP request, schema change,
index upgrade, mutation, recovery or reconstruction check is added.

The initial regressions failed because the API did not accept the new keyword.
J13 now prepares 137 attempts with three sparse matches below the first 100
history rows, one saved uncertain receipt, and a 134-row second cohort. It
checks both counts, a nonmatching ID, unchanged whole-journal behavior, exact
SQL-like literal handling and the actual CLI without writes or requests.
J14 verifies malformed values before the database boundary and actual CLI
refusal without value/path echo or file creation. D01 additionally checks its
real AI-backed delivery receipt and a nonmatching event. All 14 journal checks
passed. Independent SQLite/API/CLI probes confirmed case/space-sensitive and
Latin-1 IDs, SQL-like literals, absent IDs, byte preservation and early refusal;
review found no issue requiring changes.

All 209 unit tests passed on CPython 3.9.6 / SQLite 3.43.2. Independent reference
HTTP acceptance passed 19/19, and evidence audit passed. The separate delivery
smoke invoked outside the checkout passed 75/75 using today's actual AI inbox.
Its two added checks are local client observations, outside AI metrics.
[Client report](2026-12-07-delivery-sources/python39.json),
[exact sources and observed unit summary](2026-12-07-delivery-sources/manifest.json).

Today's single bounded contract-002 reconstruction used authenticated Codex CLI
0.166.0 and its clean default configuration, two attempts maximum and a
300-second generation timeout per attempt. The first attempt passed 32/32;
no second attempt occurred. The required v1 migration fixture used successful
AI predecessor `20261103T023452Z-4ec8a9`. The CLI reported 104.458 generation seconds,
24,225 input tokens, 4,811 output tokens and 631 reasoning output tokens. Resolved
model identity and monetary cost remain unknown.
[AI report](../evidence/20261207T023558Z-721b8b/report.json).

Separately, the latest successful v2 AI predecessor
`20261206T023243Z-8d9c6b` handed HTTP-created data and retention policies to today's
candidate. All eight continuity checks passed with disclosed synthetic timestamp
aging. Its complete frozen bundle remains outside the AI ledger and the 32-check
verdict. [Continuity report](2026-12-07-continuity/report.json).
The notebook adds only the new real AI attempt; historical evidence is unchanged.
