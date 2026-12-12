# Page through delivery attempts by start time · 2026-12-12

`delivery-history` accepts the same UTC bounds as the journal summary.
The lower bound includes the recorded start time and the upper bound excludes
it. Repeat both bounds and all other filters with `next_cursor` to continue
through the same selection. Each page reads committed rows independently.
[Command reference](../delivery.md#filter-delivery-history-by-start-time).

H37 crosses a timestamp tie using a Python first page and a CLI continuation
on an older journal without the history index. It checks the lower and upper
bound, receipt state, empty windows, a one-sided bound and unchanged journal
bytes. H38 checks refusal before database access. D01 uses the recorded start
time of a receipt created by real loopback delivery.

CPython 3.9.6 with SQLite 3.43.2 passed 217 unit tests, 19 independent HTTP
checks and the evidence audit. The delivery smoke suite passed 83/83 from
outside the checkout. The report records SHA-256 for the archived AI inbox
and the implementation and test files used in the suite.
[Delivery report](2026-12-12-delivery-report.json).

The first contract-002 attempt passed 32/32. The cycle used authenticated
Codex CLI 0.166.0 with its clean default configuration, up to two attempts and
a 300-second generation limit each. The migration fixture used v1 AI
predecessor `20261103T023452Z-4ec8a9`. The CLI reported 91.965 generation
seconds, 25,955 input tokens, 3,991 output tokens and 152 reasoning output
tokens. Resolved model identity and monetary cost remain unknown.
[Reconstruction report](../evidence/20261212T023550Z-fd5a93/report.json).

The separate v2 handoff from `20261211T023034Z-342e49` passed 8/8. The fixture
created data over HTTP and backdated synthetic event timestamps while the
predecessor was stopped to exercise retention.
[Continuity report](2026-12-12-continuity/report.json).
