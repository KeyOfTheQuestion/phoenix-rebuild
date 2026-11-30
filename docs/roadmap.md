# Roadmap

## v0.1 · Inspectable reconstruction

- [x] Useful standard-library webhook inbox and versioned contract.
- [x] Independent HTTP acceptance, concurrency, restart and legacy-data checks.
- [x] Real Codex CLI generator with bounded attempts and fresh directories.
- [x] Failed attempts, candidate source, contract, hashes and reported usage.
- [x] Static bilingual notebook with inspectable evidence.
- [x] Re-run an archived candidate using its archived verifier.
- [x] Check the complete evidence bundle before replaying archived code, and execute the verified bytes without changing the archive (2026-10-21; [repair and checks](maintenance/2026-10-21-replay-integrity.md)).

## Next bounded improvements (one meaningful change per iteration)

1. [Implemented 2026-10-23; archive integration 2026-10-24; rebuild integration 2026-10-26] Optional disposable Docker acceptance runner with resource limits, no host credentials forwarded and an actual boundary probe ([profile](container-runner.md), [initial verification](maintenance/2026-10-23-container-runner.md)). `replay --container` uses verified archive bytes. `rebuild --container` now verifies generated candidates with frozen inputs, preflights the runtime before model use, and retains runtime failures without host fallback or another generation attempt ([verification record](maintenance/2026-10-26-container-rebuild.md)). Generation itself still uses the host CLI; local verification remains the default.
2. [Done in initial release] Freeze the exact verifier source at the start of generation, even if the harness changes while a provider runs.
3. Capture the actual resolved model identity when the CLI exposes a reliable field.
4. [Done 2026-10-22] Add an end-to-end browser check for ledger filters, language and artifact links, including a Pages publication check ([verification record](maintenance/2026-10-22-notebook-browser-checks.md)).
   [Evidence permalinks 2026-11-17](maintenance/2026-11-17-evidence-permalinks.md)
   open a specific published run directly in the notebook.
   [Outcome filtering 2026-11-18](maintenance/2026-11-18-notebook-outcomes.md)
   distinguishes acceptance, generation, and verification environment failures.
   [Per-record replay instructions 2026-11-19](maintenance/2026-11-19-notebook-replay.md)
   connect a published observation to the archive replay CLI.
   [Shareable filter views completed 2026-11-21](maintenance/2026-11-20-shared-filters.md)
   restore source and outcome filters from the page address.
   [Contract filtering 2026-11-22](maintenance/2026-11-22-contract-filter.md)
   separates the 001 and 002 records while preserving combined shareable filters.
5. [Pilot 2026-10-27; composed acceptance 2026-10-28; reference archive 2026-10-29; container replay 2026-10-30; AI generation 2026-11-04] Contract 002 now has atomic migration, bounded expiry and full frozen 32-check AI reconstruction via `rebuild --contract 002`. AI archives use `retention-ai-v1`; reference rows retain their separate profile and stay outside AI metrics. Both support local, Docker and runtime-matrix replay. Default generation remains contract 001 with local acceptance; v2 generation also supports explicit Docker acceptance (2026-11-05). The first actual v2 attempt passed 32/32 on Python 3.9 and replayed on 3.9/3.14 ([evidence and limits](maintenance/2026-11-04-retention-ai.md)).
6. [Done in initial release] Exercise continuity between two different successful AI rebuilds (use `rebuild --predecessor docs/evidence/RUN/server.py`).
7. Add another provider adapter with the same evidence format.
8. [Loopback pilot 2026-11-07] `deliver-event` now reads one stored event and
   posts its original bytes to an explicitly selected IPv4 loopback receiver,
   with a worker-wide deadline, response cap, selected headers and truthful
   uncertain outcomes ([method and checks](maintenance/2026-11-07-loopback-delivery.md)).
   [Local attempt journal 2026-11-08](maintenance/2026-11-08-delivery-journal.md)
   now commits an unconfirmed record before network use and retains filtered
   final receipts, without recovery resends. The optional
   [exact loopback destination policy 2026-11-09](maintenance/2026-11-09-destination-policy.md)
   validates a captured allowlist before network/journal activity and binds
   its hash to final receipts. [Read-only journal pagination 2026-11-10](maintenance/2026-11-10-history-pagination.md)
   adds bounded returned pages and keyset continuation beyond the newest 100 rows,
   preserving receipt uncertainty and the legacy list API. [Receipt lookup 2026-11-11](maintenance/2026-11-11-receipt-lookup.md)
   retrieves a single saved attempt by ID, including records outside the first page.
   [History state filter 2026-11-12](maintenance/2026-11-12-history-state.md)
   pages pending receipts or saved outcomes directly.
   [History event filter 2026-11-13](maintenance/2026-11-13-history-event.md)
   traces attempts for one event across pages and receipt states.
   [History receiver filter 2026-11-14](maintenance/2026-11-14-history-destination.md)
   matches the exact receiver URL's stored fingerprint across pages.
   [Body digest precondition 2026-11-15](maintenance/2026-11-15-delivery-body-pin.md)
   lets callers require the expected payload before sending it.
   [Delivery preflight 2026-11-16](maintenance/2026-11-16-delivery-dry-run.md)
   checks the source and preconditions before connecting to the receiver.
   [History source filter 2026-11-23](maintenance/2026-11-23-history-source.md)
   distinguishes matching event IDs across exact source-origin fingerprints,
   together with state, receiver and cursor filters.
   [Delivery verification portability 2026-11-24](maintenance/2026-11-24-delivery-verification-cwd.md)
   fixes CLI subprocess imports when the smoke script is invoked outside the
   checkout; CI and Pages now retain that regression coverage.
   [New-journal history index 2026-11-25](maintenance/2026-11-25-history-index.md)
   supports time/ID ordering while retaining unindexed legacy journal access.
   [Explicit legacy-journal indexing 2026-11-26](maintenance/2026-11-26-journal-index-upgrade.md)
   adds the optional index on request, preserving rows and receipts and refusing
   conflicting definitions without replacement.
   [Readonly index preview 2026-11-27](maintenance/2026-11-27-index-preview.md)
   inspects the current journal before an optional upgrade, without reserving
   the writer lock or claiming an index was created.
   [Index-name compatibility 2026-11-30](maintenance/2026-11-30-index-name-case.md)
   accepts equivalent SQLite index-name casing without loosening definition checks.
   Delivery to other hosts, a policy for those
   destinations and a durable outbox remain follow-ups before webhook replay.
9. [Runtime observations implemented 2026-11-02; installed-runtime matrix
   implemented 2026-11-03] New acceptance/replay results and evidence dialogs record actual
   Python/SQLite runtime identity ([verification](maintenance/2026-11-02-runtime-evidence.md)).
   Daily instructions prefer an already-installed Python 3.9. `replay-matrix` now
   checks the same verified archive in 1..4 explicitly installed POSIX runtimes,
   retaining all results with deadlines and no fallback ([verification](maintenance/2026-11-03-runtime-matrix.md)).
   An exhaustive compatibility matrix is not claimed. The [October 30 failure](maintenance/2026-10-30-retention-container.md#cross-runtime-failure-discovered-by-ci)
   demonstrates why a 19/19 pass on Python 3.14 is insufficient to establish
   Python 3.9 compatibility. Preserve both runtime observations and candidate bytes.
10. [Implemented 2026-11-06] Add `verify-continuity` and `replay-continuity` for a
    distinct eight-check v2-to-v2 fixture covering existing/disabled policies,
    events, idempotency, restart and bounded expiry. Optional complete frozen
    bundles remain outside the AI ledger and replay from validated temporary
    copies. This fixture is local only; the existing 32-check reconstruction
    still starts from a v1 predecessor ([method and evidence](maintenance/2026-11-06-v2-continuity.md)).
11. [Done 2026-11-05] Extend the existing preflight/failure-preservation behavior
    to Docker acceptance during contract-002 generation. The adapter supplies
    the full frozen `retention-ai-v1` package, preserves failures without host
    fallback and supports independent archive replay. Existing CI/Pages exercise
    real Docker with temporary synthetic CLI generation ([verification](maintenance/2026-11-05-retention-container-rebuild.md)).

No success streak or daily claim is published before the corresponding evidence
exists. Community requirements must describe observable behavior and acceptance
examples. New safety or compatibility promises need executable checks.
