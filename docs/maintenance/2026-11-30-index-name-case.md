# Preserve equivalent SQLite index names · 2026-11-30

SQLite resolves index identifiers without ASCII case sensitivity. The journal
maintenance lookup already followed that rule, but the later metadata match
compared the stored name against one lowercase literal. A valid uppercase or
mixed-case order index was therefore refused as a conflicting definition.
The command now matches the actual name returned by the same schema snapshot.
Its table, key order, collation, uniqueness and partial-index checks remain strict.
Both normal maintenance and the read-only preview accept an equivalent existing
index without renaming or rebuilding it, reporting `created: false`.

H36 first reproduced the defect with two real SQLite name variants. It now
checks both API modes, both actual CLI modes, unchanged database bytes and
directory entries, preserved stored names and pagination, plus unchanged refusal
of incorrect keys under both variants. The existing H27 definition matrix also
stays in the full checks. An independent reviewer reran all 36 history tests
and found no blocker.

All 181 unit tests passed on CPython 3.9.6 / SQLite 3.43.2. Independent reference
HTTP acceptance passed 19/19, and the evidence audit passed. The full delivery
client invoked outside the checkout passed 70/70 against existing successful
AI inbox `20261127T023413Z-b1bdf7`. This is a new client maintenance observation,
not a new AI reconstruction result.
[Client report](2026-11-30-delivery-sources/python39.json),
[frozen source manifest](2026-11-30-delivery-sources/manifest.json).

This work resumes the November 28 heartbeat on November 30. The single bounded
real reconstruction invocation reached its first-attempt startup log, then the
session was interrupted. No new report or candidate bundle was recovered after
resumption; no second model cycle was started. The invocation log and an explicit
unknown-verdict observation are [retained separately](2026-11-30-interrupted-rebuild/observation.json).
The public AI ledger remains unchanged; no fresh 32-check or v2 handoff success,
usage, model identity or monetary cost is claimed. Prior successful evidence
remains available in the notebook.
