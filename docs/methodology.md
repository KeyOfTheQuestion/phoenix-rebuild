# Methodology and evidence

## What is measured

The unit of observation is an attempt: one complete generated candidate for a
versioned contract. The current subject is a Python/SQLite webhook inbox. A pass
for contract-001 AI reconstruction requires all 19 independent HTTP checks, including concurrent idempotency,
credential handling, restart persistence, and old-data compatibility. Tests
exercise the service as a client; they do not import its implementation.
Contract-002 AI reconstruction requires all 32 composed checks: 19 baseline
checks expecting schema version 2 and 13 migration/retention checks.

The reference implementation is written with AI assistance and reviewed during
project development. Its records are `reference-verification`, not independent
AI rebuilds. `ai-rebuild` records come from the executable generator adapter.

## Generation

The adapter creates a temporary directory outside the repository and stages the
public contract and JSON output schema. It starts an authenticated Codex CLI in
read-only mode, with personal configuration excluded by default. The prompt
requests a full Python implementation without tool calls or access to other
files. No reference source, repository history, or verifier is staged there.
This is procedural separation, not a security proof of source blindness. The CLI
and its authentication still run on the user's machine. `--use-user-config`
explicitly includes personal model settings and MCP configuration.

Each failed generation or acceptance in a rebuild cycle remains a separate ledger entry.
Acceptance failure summaries may be passed to a new attempt; no previous source
is copied. This makes subsequent attempts feedback-assisted, not independent
one-shot samples. Do not interpret the pass ratio as a benchmark score.

`rebuild --container` explicitly selects Docker for acceptance after the host CLI
returns generated source. Runtime/image preparation happens before any model
call. The contract, verifier and predecessor are frozen before generation; only
the contract/schema are staged during generation. The frozen verifier is loaded
inside Docker in this mode, not on the host. Generation still uses the existing
authenticated host CLI and its configured usage allowance.

An acceptance failure can supply check feedback to the bounded next attempt.
A container runtime, timeout or report-validation error instead preserves the
generated source, prompt, provenance and predecessor as `verification-error`,
with zero checks and no acceptance verdict, and stops without another model
call or host fallback. Preflight refusal before generation creates no attempt.
Reports record the requested verification mode separately from actual execution;
generation failure still means `not-executed`. Existing archived reports are not
relabelled. The notebook distinguishes runtime errors and actual execution modes.

## Data continuity

For current reconstruction runs, the verifier first starts the chosen predecessor and creates
an inbox plus an event using its HTTP API. It then shuts the predecessor down,
starts the candidate against the same SQLite file, and checks the existing event
and its idempotency key. Restart tests stop and restart the candidate itself.
This checks compatibility with the archived predecessor, not arbitrary historical
versions or all possible database states. Early records used a verifier-created
v1 schema fixture; inspect the archived verifier and `compatibility_fixture`.

## Evidence bundle

Each run publishes `server.py`, `contract.md`, `report.json`, and `manifest.json`.
Current records also archive `verifier.py` and, when used, `predecessor.py`.
Actual generation runs include the exact `prompt.md`. The report contains:

- UTC timestamps and check outcomes, including failure messages;
- SHA-256 of the candidate, contract, and verifier;
- predecessor hash and compatibility fixture type, when available;
- generator version, requested model or default-selection policy, and attempt;
- usage returned by the generator (otherwise null);
- monetary cost, always null until a trustworthy billing source is integrated.

New acceptance reports also contain `execution_runtime`, measured in the
evaluator: Python implementation/version and the loaded SQLite library version.
The candidate and predecessor are started with that evaluator's `sys.executable`.
No interpreter path, machine name, account name or environment-variable dump is
published. The same observation is included in new ledger summaries. The audit
checks its shape when present, while legacy missing/null observations remain
unknown. Versions describe the evaluator and its ordinary subjects, not an
independently attested process or protection against a malicious candidate.

Fresh replay results measure the current runtime; they do not copy the original
run's version as a new observation or edit its report. Local replay adds this
client observation after the frozen evaluator returns. Docker measures versions
inside the actual container after evaluation; host validation requires a complete
observation and never substitutes the host Python/SQLite versions. Older frozen
verifiers retain their exact code and receive this wrapper observation only in
the new replay output. See the [runtime verification record](maintenance/2026-11-02-runtime-evidence.md).

Contract-002 reference archives additionally freeze `baseline.py`, `retention.py`,
`records.py` and `audit.py`, plus a standalone `verifier.py` package entrypoint.
The profile is `retention-composed-v1` (archive-format version 1, contract 002).
The same public ledger can contain these 32-check reference records, explicitly
labelled by contract and kind; AI metrics still count only `ai-rebuild` rows.
Legacy records without contract/profile fields retain their original contract-001
interpretation and are never rewritten. The audit selects strict check sets and
dependency bindings. Contract-002 AI attempts use `retention-ai-v1` with the same
full verifier closure plus the exact `prompt.md`, generator provenance and an
explicit AI kind; reference archives retain `retention-composed-v1`. Profiles
cannot be interchanged. Failed generation archives still bind the full frozen
inputs, declare zero checks and make no acceptance claim.

SHA-256 detects mismatched artifacts; the maintainer controls both artifacts and
hashes. These are not signed, independently attested credentials. The raw provider
logs stay in ignored local storage because they may include machine or account
context. The public prompt, output and usage are the reproducible record, not a
complete signed transcript. `human_interventions: 0` means the adapter did not
manually edit that generated candidate. It does not mean the contract, harness,
or generation workflow was built without human input.

## Known limits

The optional delivery journal is a local client observation, separate from
backend reconstruction and the public ledger. It commits an unconfirmed row
before network use and later saves a filtered receipt. An interrupted or
unpersisted final outcome stays unconfirmed; it is never converted to failure
or automatically resent. The extended delivery smoke includes actual SQLite
and process-interruption checks, plus the existing worker-protocol fault
injection. These add no model calls or reconstruction checks. See the
[journal record and limitations](maintenance/2026-11-08-delivery-journal.md).

- Default generation and replay without `--container` execute code in a local
  child process with a minimal environment, retaining the user's operating-system
  permissions and network access.
- Default CLI configuration can change across CLI versions. An unspecified model
  is reported as a selection policy, not assigned a guessed model name.
- HTTP acceptance is intentionally bounded. It cannot establish absence of bugs.
- An archived pass describes the runtime used for that observation. Replaying the
  same checked bytes on another Python/SQLite version can fail acceptance while
  the archive remains internally consistent. The [October 30 cross-runtime
  failure](maintenance/2026-10-30-retention-container.md#cross-runtime-failure-discovered-by-ci)
  preserves such a result; it does not overwrite the original passing record.
- Tests are public and are not protected against an agent deliberately searching
  for them. The experiment measures cooperative reconstruction, not adversarial
  benchmark integrity.
- Small-sample results do not support statistical claims or model rankings.
- The service is a local development example with one admin, not a production
  multi-tenant product. No outbound replay is implemented in contract 001.
- Automatic improvement is bounded by a task backlog and visible commits.
  A scheduled run can fail or be skipped when the host or authentication is down.

## Notebook verification

The notebook has a separate optional Chromium suite, run in CI and before Pages
publication. It serves the real static files under `/phoenix-rebuild/`, exercises
filters and language persistence, opens every record's dialog, follows report
links, and checks all displayed artifact URLs against the archived manifest.
It also verifies contract navigation and visible failures for unavailable ledger
or report requests. These browser checks do not execute generated services and
do not count as reconstruction attempts or extra backend acceptance checks.

The notebook's evidence dialogs provide a `?run=RUN_ID` permalink. The page
looks up the exact ID in the published ledger before requesting its report.
The browser checks cover a fresh context, a reload, localized link text and
an unknown run that triggers no report request.
[Permalink verification](maintenance/2026-11-17-evidence-permalinks.md).

Evidence dialogs show a run-specific replay command for safe record IDs
with a verifier digest and a completed or verification-error status.
Generation failures have no replay command. Browser checks cover exact
commands, translated instructions, clearing stale text and refusing
shell-like identifiers in synthetic responses.
[Replay instruction verification](maintenance/2026-11-19-notebook-replay.md).

The outcome selector matches the exact ledger status and intersects with
the existing source filter. The overall counts continue to use the full
ledger. Browser checks compare displayed record IDs for each outcome and
use a synthetic verification error to distinguish it from an acceptance
failure. [Outcome verification](maintenance/2026-11-18-notebook-outcomes.md).

The notebook restores `kind=ai-rebuild` and an exact `status` from
the page address. Filter changes replace those parameters while retaining
the evidence ID and fragment. Unrecognized values use the default view.
The query selects matching records in the current ledger. Browser
history navigation restores the corresponding filters.
[Shareable filter verification](maintenance/2026-11-20-shared-filters.md).

The contract selector intersects with source and outcome, restoring `contract=001`
or `contract=002` from the URL. Legacy rows without a contract ID retain their
existing 001 interpretation. Overall metrics still use the full ledger, and
filtering neither changes a run's acceptance scope nor rewrites historical rows.
[Contract filter verification](maintenance/2026-11-22-contract-filter.md).

The suite uses fresh browser contexts and local synthetic failure responses.
It covers Chromium desktop behavior, not all browsers, mobile devices or
accessibility requirements. See the [2026-10-22 verification record](maintenance/2026-10-22-notebook-browser-checks.md).

## Optional container verification

`container-verify` runs the unchanged HTTP harness, candidate and predecessor
inside one Docker container. It checks an actual boundary probe, disables
external networking, uses a read-only root and input mount, and limits CPU,
memory, temporary storage and PIDs. Only source snapshots are mounted; host
credentials are not forwarded. The image is pinned by digest. A runtime or
policy failure returns an error without falling back to host execution.

This is a separate verification mode with the current harness. Archived replay
also supports `replay RUN_ID --container`: it validates the full bundle and
supplies the checked candidate, archived verifier and recorded predecessor bytes
without loading archived code on the host. Records without a predecessor keep
the archived verifier's original fixture. Result metadata binds the record,
contract, verifier and source hashes to the container check.

Neither mode adds a reconstruction attempt to the ledger. Daily generation and
replay without `--container` retain local subprocess execution. The shared container/UID
does not protect the evaluator from a deliberately adversarial candidate, and
Docker shares the host kernel. See the [profile and limits](container-runner.md)
and [2026-10-24 archived replay verification record](maintenance/2026-10-24-container-replay.md).

`rebuild --container` does publish a reconstruction bundle, because it calls the
real generator before acceptance. It retains the same container policy and
limitations. `--verification-timeout` bounds container execution separately from
the generator's `--timeout`. The daily reconstruction on the current host
continues to use local execution because Docker is unavailable. Linux CI tests
the adapter with a clearly labelled synthetic CLI fixture returning existing
archived source, plus real Docker acceptance; those fixtures are temporary, make
no model calls and are never added to the public ledger. See the
[2026-10-26 verification record](maintenance/2026-10-26-container-rebuild.md).

## Contract 002 migration, retention and reconstruction

The separate `verify-retention` command checks an AI-assisted development
reference against the second contract's migration and retention behavior. It
uses a v1 predecessor to create an inbox/event through HTTP, compares all v1
logical rows before and after migration, then checks original token and
idempotency behavior. Repeated startup and default-disabled retention must
preserve those rows. Only later does it backdate synthetic v2 fixture events via
SQLite while the service is stopped, explicitly distinguishing fixture aging
from elapsed real-world time and from migration evidence.

Thirteen focused checks cover policy validation/persistence, explicit bounded
expiry, concurrent batch accounting, preservation of recent and other-inbox
events, and idempotency-key reuse after deletion. The pilot runs local trusted
code and makes no model call. Its reports are separate maintenance evidence,
with source/contract/verifier/shared-client hashes; they do not enter the AI
ledger, count as AI successes, or replace the frozen 19-check contract-001
verifier. See the [2026-10-27 pilot record](maintenance/2026-10-27-retention-pilot.md).

`verify-retention --full` now composes those 13 checks with the 19 baseline HTTP
checks using an explicit schema-version-2 expectation. The shared baseline has
a keyword-only health expectation; its default remains version 1, with the same
19 identifiers and pass rule. Its source hash changes, and new reports expose
`expected_schema_version`; archived verifier files and historical outcomes are
not modified. A schema-v2 baseline cannot enter the contract-001 ledger: the
audit rejects explicit schema expectations other than 1 for contract 001, while permitting old
records without that newer field.

Composed mode captures candidate/predecessor bytes before either phase and
checks their returned hashes. Each phase uses a separate synthetic database
populated through predecessor HTTP. Baseline IDs receive `B-` prefixes, yielding
32 distinct checks; both phase verdicts and the complete check set must pass.
The focused phase's contract/verifier/shared-client hashes must match the values
captured before composition or the combined verdict is refused. These checks retain local process permissions; this is consistency
control for cooperative subjects, not protection against malicious processes.
This composed acceptance is now also used for v2 AI reconstruction. See the
[2026-10-28 method and negative-control evidence](maintenance/2026-10-28-retention-composed.md).

`verify-retention --full --publish` now captures the complete verifier package
before evaluation, runs those captured modules and publishes the same byte
snapshots. Replay verifies the ledger, complete artifact set and all source
bindings before loading anything. It stages only captured verified bytes and
loads a uniquely named temporary package, without importing current workspace
modules. Package modules are removed from the host's module registry afterward;
bytecode and database files stay in disposable directories. This freezes project
source dependencies, not the operating system or Python/SQLite runtime.
It retains normal local process permissions and is not a hostile-code sandbox.
Contract-002 `--container` replay now stages the complete verified dependency
package and loads it only inside Docker. The host checks all eight source/contract
hashes, the selected AI/reference kind and profile, the full 32-check passing set,
and the actual container boundary probe. It never substitutes current workspace
modules. Runtime or validation errors return exit code 2 without host fallback;
replay neither changes historical records nor calls a model. The container policy
and shared-kernel/cooperative-evaluator limitations remain the same. See the
[2026-10-29 archive verification](maintenance/2026-10-29-retention-archive.md)
and [2026-10-30 container integration](maintenance/2026-10-30-retention-container.md).

`rebuild --contract 002` now captures the full contract, AI entrypoint, baseline,
retention checks, records/audit helpers and v1 predecessor before generation.
Only the contract and output schema enter the generation directory; the prompt
still forbids tools and access to other source. The AI entrypoint wraps the same
composed checks with explicit `ai-rebuild` / `retention-ai-v1` metadata; it does
not weaken the 32-check pass rule. The actual generated bytes and all frozen
inputs are published with the exact prompt. An evaluator exception instead
preserves a zero-check `verification-error` with `local-subprocess-attempted`,
keeps diagnostics private and stops without retrying the model or changing mode.
Generation failure and acceptance failure remain separate outcomes.

Contract 001 and local acceptance remain the defaults. Contract-002 generation
now also supports `--container`: the existing Docker/image preflight precedes
provider use, and the adapter passes its frozen AI entrypoint, four helpers,
contract, candidate and predecessor to the runner after generation. The runner
checks all eight bindings, the 32-check profile and the actual boundary probe;
the host does not load the archived verifier. Runtime/report failures preserve
the full zero-check `verification-error` bundle without host fallback or another
model call. Generation failures remain `not-executed`, even when Docker was
requested. CI/Pages exercise the adapter with an explicitly synthetic CLI and
real Docker, then independently replay its disposable archive. The public ledger
is unchanged by those controls. See the
[integration and actual daily evidence](maintenance/2026-11-05-retention-container-rebuild.md).
Completed AI v2 archives also support Docker and runtime-matrix replay with the same full bindings.
The 32-check migration fixture still requires a successful v1 predecessor;
the separate continuity fixture below checks v2-to-v2 policy/data handoff.
The contract-002 text removes its old
reference-only pilot label and documents AI eligibility; endpoint and schema
requirements remain unchanged, but the exact contract hash changes. Historical
contract snapshots and outcomes are preserved. See the
[first real v2 AI attempt and verification](maintenance/2026-11-04-retention-ai.md).

## Separate v2-to-v2 continuity observation

`verify-continuity --candidate FILE --predecessor FILE` checks two trusted
contract-002 implementations with eight distinct checks. It creates three inboxes,
enabled/explicitly-disabled/longer retention policies and four keyed UTF-8 events
through the v2 predecessor's HTTP API. While stopped, only synthetic event
timestamps are backdated in SQLite. The predecessor is restarted to capture its
logical rows and HTTP responses before handing the same database to the candidate.
Fixture aging is disclosed; no elapsed real-world retention period is claimed.

| Check | Observation |
| --- | --- |
| V01 | The v2 predecessor creates and reopens the complete HTTP fixture. |
| V02 | Candidate startup reports schema 2 and preserves every inbox, event and policy row. |
| V03 | Enabled, explicitly disabled and longer-policy responses remain unchanged. |
| V04 | Existing bodies, headers, timestamps, hook tokens, duplicate IDs and conflict behavior survive. |
| V05 | Candidate restart preserves rows, policies and idempotency without implicit expiry. |
| V06 | Explicit expiry with limit 1 removes only the oldest eligible event. |
| V07 | Disabled and longer-policy events remain protected. |
| V08 | An expired key can create a replacement; duplicate state and policies survive restart. |

Before execution, the command captures the candidate, predecessor, contract,
continuity verifier and HTTP helper. Optional `--output-dir DIR` saves those five
inputs, `report.json` and `manifest.json` in a new directory, preserving failures
as well as passes. `replay-continuity DIR` checks the complete file set, every
hash, report kind/profile and source binding before loading any archived code.
It runs captured verified bytes in temporary copies without modifying the bundle
or substituting the working checkout's verifier/helper. Hashes establish file
consistency, not independent attestation or protection against malicious code.

These local-only commands retain normal user permissions, make no model call
and write no AI ledger row. Their eight-check observation is separate from the
19/32-check reconstruction verdicts and does not establish compatibility with
all historical v2 implementations or database states. The 32-check rebuild still
uses a v1 predecessor. Historical archives and contract/checker bytes remain
unchanged. See the [fixture and recorded evidence](maintenance/2026-11-06-v2-continuity.md).


## Loopback delivery observation

`deliver-event` is a separate client operation using an explicit source origin,
event ID and loopback receiver. It validates source bytes and digest, copies
three selected event headers and attempts one POST. A captured standalone worker
runs with an overall 0.1..10-second deadline. Responses are inspected up to 8192
bytes plus one lookahead byte, and their contents are discarded. The phase
marker is flushed before the attempt so partial results retain uncertainty.

`tests/delivery_smoke.py` uses an archived AI inbox and independent synthetic
receivers. It reports measured runtime and checkout source hashes. A separate
control injects malformed worker results. These observations use no model and
add no AI ledger entry. The [pilot specification](delivery.md) defines the local
address policy and bounded receipt semantics. [Dated observations](maintenance/2026-11-07-loopback-delivery.md)
retain the exact sources used for checkout verification.

An optional `--destination-policy FILE` now requires an exact loopback URL
allowlist before either HTTP operation or journal creation. The bounded regular
file is captured once; final receipts bind those bytes with
`destination_policy_sha256`. Edits apply to later invocations. Interrupted
journal rows retain their existing format and do not establish policy usage.
The smoke adds file validation, exact-match refusal, policy-change and resource
lifetime observations, while retaining the existing worker fault injection.
This optional operator guard neither expands destinations nor changes backend
contracts or AI acceptance counts. See the [policy observations and limits](maintenance/2026-11-09-destination-policy.md).

`delivery-history --cursor TOKEN` now continues read-only pages ordered by start
time and ID. The unsigned token is a validated seek position, not a transaction
snapshot or an authorization credential. Newer keys do not shift continuation,
while receipt finalization or late/backdated writes may become visible. The
legacy Python list API remains. H01..H08 use synthetic SQLite fixtures; H05
instruments the database boundary, with separate canonical-guard negative
controls. D01 additionally pages an actual AI-backed delivery receipt. These
remain client observations, not new reconstruction checks or AI attempts. See
the [pagination evidence](maintenance/2026-11-10-history-pagination.md).

`delivery-receipt --attempt-id ID` reads a single journal record by primary key.
The client smoke exercises lookup beyond the first page and verifies that a
receipt from actual loopback delivery matches the history row. It also checks
early input validation and the CLI outcomes for found, absent and malformed IDs.
[Receipt lookup evidence](maintenance/2026-11-11-receipt-lookup.md).

`delivery-history --state unconfirmed|finished` applies the receipt-presence
predicate before the page limit. The client smoke covers sparse matches,
finalization between pages, input validation and a finished receipt written by
actual loopback delivery. [State filter evidence](maintenance/2026-11-12-history-state.md).

`delivery-history --event-id ID` combines an exact, bound event ID predicate
with the receipt-state and seek predicates before the page limit. The tests
exercise sparse matches, literal SQL-like ID text, CLI continuation with both
filters, and invalid-input refusal before opening the journal. D01 reads a
matching finished receipt from actual loopback delivery.
[Event filter evidence](maintenance/2026-11-13-history-event.md).

`delivery-history --destination URL` uses the original destination URL's
SHA-256 as a bound journal predicate. The smoke exercises exact query-string
matching, continuation with event and state filters, malformed input before
journal access and a matching receipt from actual loopback delivery.
[Receiver filter evidence](maintenance/2026-11-14-history-destination.md).

`delivery-history --source ORIGIN` validates the original loopback source string
and applies its SHA-256 as a bound predicate before the page limit. H20..H22
exercise sparse matches with all other filters, early invalid-origin refusal,
exact trailing-slash behavior and real CLI continuation. D01 also filters a
saved receipt from actual AI-backed delivery by source. Schema and receipt
uncertainty remain unchanged; these observations add no AI attempts or backend
acceptance checks. [Source filter evidence](maintenance/2026-11-23-history-source.md).

The delivery smoke can be invoked by absolute path from another working
directory. Its H22 history CLI and J04 interrupted-delivery subprocesses select the tested checkout root
for Python module discovery; no global directory switch is used. CI and Pages
exercise the same smoke from their temporary directory. Directory selection
adds no backend acceptance items.
[Working-directory regression](maintenance/2026-11-24-delivery-verification-cwd.md).

New delivery journals create a time/ID order index before atomic publication
of the database file. H23 captures the actual first-page and continuation SQL
and checks its SQLite query plan for temporary sorting. H24 removes the optional
index to exercise read-only traversal and subsequent writes in the legacy
format. Existing journals are not automatically indexed. These client checks
add no reconstruction items, and their observed plans do not establish a
latency bound or eliminate scans for other filters.
[Index observations](maintenance/2026-11-25-history-index.md).

`delivery-journal-index --journal FILE` explicitly adds the optional order index
to an existing supported journal under a write transaction. H25..H30 check
logical row/receipt preservation, idempotence and concurrent callers, exact
definition refusal, CLI results, missing/unrelated/WAL files, and rollback
when writer or reader locks prevent the operation or its commit. Normal
history reads and delivery writes still do not upgrade old journals. These
client checks add no model calls or backend reconstruction items.
[Upgrade observation](maintenance/2026-11-26-journal-index-upgrade.md).

The same command's `--dry-run` mode opens the existing journal read-only and
inspects index existence/definition inside one read transaction. H31..H35
check actual SQL and unchanged file bytes, CLI creation intent, schema-name
collisions and trigger compatibility, concurrent reserved writer access, and
invalid-mode/missing-file refusal. H27 exercises invalid definitions in both
modes. Preview reports `created: false`; it is not a reservation for later
maintenance and does not add a model call or backend reconstruction item.
[Preview observation](maintenance/2026-11-27-index-preview.md).

`deliver-event --expect-body-sha256 DIGEST` adds a client-supplied body
precondition before the POST marker. The negative control serves a changed
body with its matching source digest and observes zero receiver requests.
The real AI inbox control verifies an exact UTF-8 match, and the journal
retains the requested and observed digests when a final receipt is saved.
[Body digest evidence](maintenance/2026-11-15-delivery-body-pin.md).

`deliver-event --dry-run` uses the delivery worker's bounded source
validation and stops before the receiver phase. The smoke checks a real AI
inbox, source and policy failures, journal refusal, zero receiver requests
and invalid worker receipts. A successful `ready` receipt binds the validated
body digest and size.
[Preflight evidence](maintenance/2026-11-16-delivery-dry-run.md).

The CI verify matrix is explicitly pinned to Ubuntu 24.04 after the moving
`ubuntu-latest` image selected Ubuntu 26.04 without a Python 3.9 x64 build.
The [setup failure and official manifest observation](maintenance/2026-11-10-history-pagination.md#ci-runner-migration-failure-and-platform-correction)
are retained separately from backend verdicts. Python versions, checks and
action revisions remain; no unavailable-runtime pass is inferred.

## Reproduce, don't infer

`replay-matrix RUN_ID --python PYTHON_A --python PYTHON_B` repeats the same
verified frozen archive in up to four explicitly selected installed runtimes
on POSIX. The ledger/manifest/report is checked once before execution, and each
runtime receives fresh temporary copies of those same captured source bytes.
The maintained matrix worker, whose SHA-256 is included, loads archived code
only in the requested child interpreter with `-I -B`; it does not import the
working checkout's verifier. Contract-002 dependency packages and original
legacy SQL fixtures are retained. Parent validation binds source hashes, runtime
metadata, check counts and complete passing 19/32-check sets before accepting
any verdict. The JSON contains all per-runtime results, including failures and
runtime errors, without changing archived evidence or the public ledger.

This adds verification invocations, not new AI attempts. Aggregate counts refer
to requested invocations, not unique Python versions or extra backend checks.
`--timeout` is a per-runtime deadline (default 90, range 1..300), plus bounded
process-group cleanup. Missing/broken runtimes have no fallback, and one failure
does not suppress the remaining results. Only version observations are public;
raw diagnostics remain local. Matrix mode retains local user permissions and
network access, and is not a hostile-code sandbox. Source consistency and
timeouts do not attest the requested executable or exhaust Python/SQLite
compatibility. See the [actual matrix and negative control](maintenance/2026-11-03-runtime-matrix.md).

Run `python3 -m phoenix replay RUN_ID` for trusted records with an archived verifier.
Replay validates the requested ledger entry, manifest, report and artifact hashes
before loading any archived code. It rejects unlisted artifacts, symlinked files,
unsafe record IDs and generation failures with exit code 2. In local mode it compiles the
verified verifier bytes directly and writes the checked candidate and predecessor
bytes into a temporary directory; it neither reopens the original source files
after validation nor writes bytecode into the archive. This guards consistency,
not the trustworthiness of code whose manifest was also deliberately replaced.
The [2026-10-21 maintenance record](maintenance/2026-10-21-replay-integrity.md)
documents the original bypass, regression cases and verification.

With `--container`, replay sends the same verified source bytes to the Docker
runner and executes the archived verifier only inside the restricted container.
`--timeout` bounds container execution (90 seconds by default); image preparation
has separate deadlines. Missing Docker returns exit code 2 with no host fallback.

For an earlier record, run `python3 -m phoenix verify --candidate
docs/evidence/RUN_ID/server.py` with the current harness and disclose the change.
Run `python3 -m phoenix audit` to validate the published ledger and artifact
consistency. Never manually change a failure into a pass.

## Interrupted maintenance observation · 2026-11-30

The November 28 heartbeat was resumed on November 30. Its one bounded rebuild
invocation was interrupted before any new published report was recoverable.
The startup log is retained in a [separate maintenance observation](maintenance/2026-11-30-interrupted-rebuild/observation.json);
it is not an acceptance failure or success and adds no AI ledger row. No second
model cycle was started to replace the missing outcome. Generation usage, model
identity, cost and acceptance verdict remain unknown. The delivery compatibility
checks reuse the existing November 27 AI inbox and explicitly identify it.

## Local pre-acceptance checkpoints · 2026-12-01

`rebuild` now writes validated generated bytes, the exact captured verification
inputs, prompt and reported provenance to a unique ignored local checkpoint
before starting acceptance. A complete manifest is written last; no acceptance
verdict is assigned. Normal publication removes only that attempt's snapshot.
Process interruption or publication failure leaves it for manual inspection,
without automatic replay, model retry or ledger insertion. Generation before
a valid candidate and power-loss durability remain outside this change.
[Inspection rules](setup.md#local-candidate-checkpoints),
[verification record](maintenance/2026-12-01-rebuild-checkpoint.md).

## Contract-001 publication snapshots · 2026-12-02

Validated contract-001 attempts now publish the candidate and predecessor bytes
captured before acceptance, using fresh temporary publication copies. Previously
this branch reopened mutable acceptance paths even though the adapter had already
captured their bytes. A later replacement could archive different code, and a
later deletion could stop publication. Both local results and Docker runtime
errors now retain those captured inputs. Contract 002 already used this approach.

Synthetic controls run real local HTTP acceptance before replacing or removing
its input paths, and separately inject removal after a synthetic container result
or runtime error. They check archived bytes, report hashes and the independent
bundle audit. No model is called by these controls. They address publication
consistency, not hostile-process isolation or atomic multi-file publication.
[Verification record](maintenance/2026-12-02-v1-publication-snapshots.md).

## Pre-generation input capture · 2026-12-03

Before each actual model invocation, the adapter now retains its exact prompt,
frozen contract/verifier package and predecessor in an input-only local checkpoint.
It has no candidate or acceptance verdict, stays outside the generation directory
and public ledger, and records initial usage as unknown. Process interruption
therefore need not discard all captured inputs while generated output is absent.
Successful attempt publication retires only that invocation's input copy; a
failed publication leaves it for manual inspection. No automatic recovery or
additional model attempt is introduced. Existing validated-candidate checkpoints
remain a separate stage. [Format and limits](setup.md#pre-generation-input-checkpoints),
[observations](maintenance/2026-12-03-generation-inputs.md).

## Checkpoint inspection · 2026-12-04

`inspect-checkpoint DIRECTORY` now checks both local checkpoint stages without
loading their source or assigning an acceptance outcome. It validates the exact
supported file set, metadata and captured hashes using bounded reads. Its
`consistent` result keeps the verdict null and adds no ledger entry. Synthetic
controls cover all four contract/stage combinations, malformed or rehashed
metadata, changed/missing/extra files, symlinks/special files, byte limits and
the real CLI. Invalid-Python fixtures and blocked compilation/subprocess calls
exercise the no-execution boundary. Hash consistency still does not attest
author, correctness or an atomic filesystem snapshot.
[Operator instructions](setup.md#read-only-checkpoint-inspection),
[verification record](maintenance/2026-12-04-checkpoint-inspection.md).

## Bind checkpoint inspection to manifest bytes · 2026-12-05

Inspection results now include SHA-256 of the exact captured manifest. An optional
`--expect-manifest-sha256` precondition requires a previously recorded fingerprint
before metadata/source reads; malformed values are refused before filesystem
access. A match still requires all existing format and artifact checks. This
distinguishes different input bindings, including checkpoints without candidates,
while keeping acceptance unknown. Reformatting JSON changes its byte fingerprint.
No authentication, atomic-snapshot, acceptance or additional generation claim
is introduced. [Operator instructions](setup.md#pin-the-inspected-manifest),
[verification](maintenance/2026-12-05-checkpoint-manifest-pin.md).

## Local journal counts · 2026-12-06

`delivery-journal-summary --journal FILE` reports whole-journal row counts by
receipt presence through one read-only SQLite aggregate. The two counts come
from the same statement; `unconfirmed` is their difference. Saved receipts
with rejection or uncertainty still count as `finished`. This is not a success
metric or recovery decision. No receiver request, JSON extension, new schema
or reconstruction check is introduced. Synthetic controls cover empty and
137-row journals, absent optional indexing, refused files and committed reads
while a reserved writer holds uncommitted changes. The actual AI-backed HTTP
delivery control also checks its saved receipt against the summary.
[Command semantics](delivery.md#summarize-local-receipt-presence),
[verification](maintenance/2026-12-06-journal-summary.md).

## Event-scoped journal counts · 2026-12-07

The journal summary now accepts an optional exact event ID. The existing ID
validation precedes database access, and a bound equality predicate selects
rows before the single read-only aggregate. Omitted filters retain whole-journal
counts, while absent IDs yield zeros. Sparse matches beyond a history page and
cohorts over 100 rows are exercised separately, including SQL-like literal IDs
and actual CLI refusal/selection. The actual AI-backed delivery fixture checks
both its saved event's counts and a nonmatching ID. Counts remain local receipt
presence observations, with no success inference, resend or AI ledger entry.
[Command semantics](delivery.md#summarize-one-stored-event-id),
[verification](maintenance/2026-12-07-summary-event.md).

## Source-scoped journal counts · 2026-12-08

The journal summary accepts the exact inbox origin used during delivery.
It validates the origin before database access and binds its fingerprint in
the existing read-only aggregate. The event ID and source filters intersect,
which lets an operator distinguish identical event IDs from different inbox
services. The synthetic journal controls cover source-only and combined counts,
trailing-slash differences, missing matches, malformed origins and the actual
CLI. The AI-backed delivery fixture checks the source of its saved receipt.
[Verification record](maintenance/2026-12-08-summary-source.md).

## Receiver-scoped journal counts · 2026-12-09

The summary validates the receiver URL and binds its exact fingerprint in
the same read-only aggregate as event and source. The controls distinguish
receiver paths and query strings, count saved rejected and unknown outcomes
as finished, and check invalid input before SQLite access. The delivery smoke
suite exercises the combined query against a receipt from a loopback POST.
[Verification record](maintenance/2026-12-09-summary-destination.md).

## Time-scoped journal counts · 2026-12-11

The summary normalizes supplied UTC bounds to the format Phoenix records for
attempt start times and binds them in the existing read-only aggregate. The
lower bound is inclusive and the upper bound is exclusive. Controls cover
whole seconds, microsecond boundaries, equal bounds, a combined event filter,
invalid ranges and the CLI. Receipt presence reflects the committed journal
at read time.
[Verification record](maintenance/2026-12-11-summary-time.md).

## Time-scoped history pages · 2026-12-12

History uses the same UTC timestamp validation and half-open range predicates
as the journal summary. Page limits apply after the time, state and cursor
predicates. The cursor retains its time and ID format. The controls cross a
timestamp tie on an unindexed journal and refuse invalid ranges before any
database access.
[Verification record](maintenance/2026-12-12-history-time.md).

## Bind v2 continuity replay to manifest bytes · 2026-12-13

An optional SHA-256 precondition requires the exact captured manifest before
reading the report or executable payloads. Replay parses those same manifest
bytes, verifies the file set, artifact hashes and report bindings, and records
the observed digest in the fresh result. A previously trusted digest can
distinguish otherwise valid bundles, including a JSON reformat. The replay
still runs trusted local copies under normal user permissions.
[Verification record](maintenance/2026-12-13-continuity-manifest-pin.md).

## Bind published replay to manifest bytes · 2026-12-14

`replay RUN_ID` can require a previously recorded manifest digest in both
local and Docker modes. The validator hashes the captured manifest before
reading payloads and then checks those same manifest bytes against the
complete archive and ledger. A completed pinned replay records the verified
digest in its fresh output. Existing archived reports retain their bytes.
[Verification record](maintenance/2026-12-14-replay-manifest-pin.md).

## Bind runtime matrix replay to manifest bytes · 2026-12-15

The matrix accepts the same optional manifest digest as published replay. It
checks exact manifest bytes once before resolving interpreters and stages a
fresh copy of the same verified inputs for each invocation. The matrix
result binds all observations to the verified manifest digest when supplied.
[Verification record](maintenance/2026-12-15-matrix-manifest-pin.md).
