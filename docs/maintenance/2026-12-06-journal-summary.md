# Count whole-journal receipt presence · 2026-12-06

`delivery-journal-summary --journal FILE` now returns read-only `total`,
`finished` and `unconfirmed` counts for the whole existing local attempt journal.
Python callers can use `delivery_summary(path)`. Both base counts come from one
SQLite aggregation statement; unconfirmed is their difference. Empty journals
return zeros and unindexed legacy journals need no upgrade.
[Command and limits](../delivery.md#summarize-local-receipt-presence).

`finished` means a non-null saved receipt, including rejected or uncertain
outcomes. The command does not parse/validate receipt JSON or infer successful
HTTP delivery. An unconfirmed row may precede, follow or outlive the receiver
request; it never authorizes a resend. These are committed local observations,
not a durable queue, success metric or backend reconstruction check. The query
can scan the journal; no overall latency bound is claimed.

The first regressions failed because the summary API was absent. J10 now checks
an empty journal and 137 mixed-presence rows, including rejected/unknown receipts,
without the optional order index. It verifies unchanged file bytes, absence of
receiver/source requests and counts beyond a 20-row history page. J11 tests API
and real CLI refusal for missing, raw unrelated, foreign SQLite and WAL files,
with unchanged bytes/sidecars. J12 holds an actual reserved writer with an
uncommitted receipt change and new row; both API and CLI still observe the same
committed counts, and rollback restores the fixture. D01 also checks the receipt
saved by actual AI-backed HTTP delivery against the summary. All 12 journal
checks passed. Independent review found no issue; a separate temporary SQLite
and CLI probe also covered a malformed non-null receipt and byte preservation.
The reviewer's full fixture invocation was blocked at loopback setup by its
sandbox, so it was not treated as a fixture pass; root checks used authorized
loopback access and completed normally.

All 207 unit tests passed on CPython 3.9.6 / SQLite 3.43.2. Independent reference
HTTP acceptance passed 19/19 and evidence audit passed. The client smoke run
outside the checkout passed 73/73 using today's actual AI inbox. Its three new
checks are client observations, separate from the AI ledger.
[Client report](2026-12-06-delivery-sources/python39.json),
[exact sources and controls](2026-12-06-delivery-sources/manifest.json).

Today's single bounded contract-002 reconstruction used existing authenticated
Codex CLI 0.166.0 with its clean default configuration, two attempts maximum and
a 300-second generation timeout per attempt. Its first attempt passed 32/32;
no second attempt occurred. The required v1 migration fixture used successful
AI predecessor `20261103T023452Z-4ec8a9`. The CLI reported 90.874 generation seconds,
25,553 input tokens, 4,239 output tokens and 327 reasoning output tokens. Resolved
model identity and monetary cost remain unknown.
[AI report](../evidence/20261206T023243Z-8d9c6b/report.json).

Separately, the latest successful v2 AI predecessor
`20261205T023246Z-83930f` handed HTTP-created data and retention policies to today's
candidate. All eight continuity checks passed, with disclosed synthetic timestamp
aging. That complete bundle stays outside the AI ledger and 32-check verdict.
[Continuity report](2026-12-06-continuity/report.json).
The notebook adds only the new real AI attempt; historical evidence is unchanged.
