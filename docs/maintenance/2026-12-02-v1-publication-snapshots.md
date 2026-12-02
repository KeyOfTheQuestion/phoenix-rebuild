# Publish captured contract-001 inputs · 2026-12-02

Validated contract-001 attempts now publish the candidate and predecessor bytes
captured before acceptance, through fresh temporary publication files. This
closes a gap identified during the preceding checkpoint review: the v1 branch
still reopened its mutable acceptance paths. A later replacement could archive
changed candidate code or produce a predecessor digest mismatch; deleting either
file could stop publication. Contract 002 already published captured snapshots.

The change covers ordinary local results and container outcomes, including
runtime errors with no acceptance verdict. Earlier generation-failure handling
remains unchanged. Captured verifier/contract bytes and prompt/provenance remain
the existing inputs. Successful publication still clears only that attempt's
local checkpoint; failed publication still retains it. This is a publication
consistency fix, not a hostile-code sandbox or an atomic-publication guarantee.
[Implementation and regression source manifest](2026-12-02-publication-sources/manifest.json).

The new local regression first runs real 19-check HTTP acceptance with a
synthetic CLI fixture, then replaces or removes candidate/predecessor files
before returning the result. It checks original archived bytes, source bindings,
and independent bundle validation. A separate synthetic container control
removes both paths before either a successful result or a runtime exception.
Before the fix these controls produced digest mismatches and missing-file errors;
the final 28 rebuild adapter checks passed. The controls call no model and do
not enter the public AI ledger. Independent review found no blocker.

A session interruption stopped the first full unit invocation. Its partial log
is preserved locally; it was not reported as passing. The complete non-model
verification was rerun: all 189 unit tests passed on CPython 3.9.6 / SQLite
3.43.2, independent reference HTTP acceptance passed 19/19, and evidence audit
passed. [Observed unit summary](2026-12-02-publication-sources/unit-summary.txt).
The separate delivery client run outside the checkout passed 70/70 against the
existing December 1 AI inbox `20261201T023638Z-f6f524`, with complete source
snapshots. [Client report](2026-12-02-delivery-sources/python39.json),
[source manifest](2026-12-02-delivery-sources/manifest.json).

Today's single bounded reconstruction invocation reached its first-attempt
startup log and was interrupted before any new candidate checkpoint or published
report was recovered. No replacement model cycle was started. The configured
limit was two attempts and 300 generation seconds per attempt, using the existing
authenticated CLI and its clean default configuration, with v1 AI predecessor
`20261103T023452Z-4ec8a9`. Usage, resolved model identity, monetary cost and the
acceptance outcome remain unknown. The retained [startup log and explicit
unknown-verdict observation](2026-12-02-interrupted-rebuild/observation.json)
are separate maintenance evidence. No new 32-check reconstruction or eight-check
v2 handoff success is claimed; the notebook's AI ledger is unchanged.
