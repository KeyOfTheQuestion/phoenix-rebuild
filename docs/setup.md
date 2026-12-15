# Setup

## The dependency-free path

Clone this repository and use Python 3.9+. No installation step is required:

```sh
python3 -m phoenix verify
python3 -m phoenix audit
python3 -m phoenix serve
```

The notebook runs at http://127.0.0.1:8788. The reference service defaults to
http://127.0.0.1:8787 and needs a nonempty `PHOENIX_ADMIN_TOKEN`. Set
`PHOENIX_DB_PATH` and `PORT` to change its data file and local port.

## Local delivery history

Optional local delivery history uses no extra dependency: add `--journal
./deliveries.sqlite3` to `deliver-event`, then read it with `python3 -m phoenix
delivery-history --journal ./deliveries.sqlite3`. The directory must exist and
support hard links. Unconfirmed records are never retried by history. See the
[journal states and failure semantics](delivery.md#optional-local-attempt-journal).

The history response includes `next_cursor`. Continue with `--cursor TOKEN`
while that value is non-null; `--limit` still accepts 1..100 rows per page.
Pages remain read-only and do not resend attempts. See [continuation semantics
and limits](delivery.md#continue-delivery-history).

Use `--destination-policy .phoenix/destinations.json` to require a captured
exact-match list of approved local receiver URLs. Create the local directory
and file using the [policy format](delivery.md#optional-destination-policy).
Invalid or unmatched policies refuse before HTTP or journal creation; omitting
the option retains the original explicit-URL behavior.

## AI generation

The GitHub CI compatibility matrix uses `ubuntu-24.04` so the declared Python
3.9 floor has an available official build. It still checks 3.9, 3.12 and 3.13.
The [retained runner-migration failure](maintenance/2026-11-10-history-pagination.md#ci-runner-migration-failure-and-platform-correction)
explains the label change; this does not alter local interpreter selection or
the existing Pages/container/browser job platforms.

Install the official [Codex CLI](https://developers.openai.com/codex/cli/),
authenticate it with `codex login`, and run:

```sh
python3 -m phoenix rebuild --attempts 2 --timeout 300
# Optional explicit selection; replace with a model available to your account:
python3 -m phoenix rebuild --model YOUR_AVAILABLE_MODEL
# Optional Docker acceptance after host-CLI generation:
python3 -m phoenix rebuild --container --verification-timeout 90
```

No API key is embedded in Phoenix. The CLI uses your existing authentication.
Generation consumes your provider's usage allowance and may incur charges under
your account's terms. Phoenix does not purchase credits or change subscriptions.
Each run is bounded to at most five attempts and has a per-attempt timeout.

The Python interpreter running Phoenix also launches its candidate/predecessor.
Use `python3.9 -m phoenix rebuild --attempts 2 --timeout 300` with an already
installed Python 3.9 to check the minimum supported version. No interpreter is
installed or silently substituted by Phoenix. New acceptance/replay JSON and
evidence dialogs show `execution_runtime` (Python implementation/version and
SQLite version); old missing metadata remains unknown. Replay measures the
current run and leaves the archived report intact. Inside Docker the observation
is measured in the container, not on the client. A single runtime pass is not
a compatibility matrix; see the [scope and verification](maintenance/2026-11-02-runtime-evidence.md).

On POSIX, compare an archived run using `python3 -m phoenix replay-matrix RUN_ID
--python python3.9 --python python3.14 --timeout 30`. Each name/path must refer
to an installed executable. Relative paths are made absolute before staging;
the selected symlink path is retained, including a virtual environment's Python.
The command accepts 1..4 invocations, defaults to 90 seconds per invocation and
allows 1..300 seconds. Timeout cleanup requests SIGTERM, then SIGKILL for that
invocation's process group, with separate bounded waits (1 and 5 seconds).
Remaining requested runtimes still run. Exit 0 means all passed, 1 means an
acceptance failure, and 2 means an input/archive refusal or any runtime/report
error. There is no installation or fallback. Private runtime diagnostics stay
in ignored `.phoenix/matrix-errors/`; public JSON uses ordinal runtime indices
and measured versions, never interpreter paths. Redirect JSON to a new file to
retain it; no ledger entry is published. See the [controls and limits](maintenance/2026-11-03-runtime-matrix.md).

By default the adapter passes `--ignore-user-config`. This prevents unrelated
MCP servers, settings, and unsupported configured model aliases from disrupting
the run. Authentication is still resolved by the CLI. To explicitly use your
personal provider/configuration, pass `--use-user-config`. No global configuration
is modified. Inspect ignored `.phoenix/generator-errors/latest.log` locally when
the generator fails. It is not automatically published.

With `--container`, Docker/image preparation must succeed before calling the
generator. `--timeout` bounds each generation attempt; `--verification-timeout`
bounds container execution separately (1..300 seconds, default 90). Generation
still uses the authenticated host CLI; only subsequent acceptance runs inside
Docker. Verifier and predecessor bytes are frozen before generation and are not
staged until it exits. A later runtime failure preserves the generated source,
prompt and provenance as `verification-error`, stops the cycle without another
model attempt, and exits 2. This means no acceptance verdict, rather than a failed
contract check. The notebook displays that distinction. Preflight refusal before
generation creates no reconstruction record. Default generation stays local.

### Pin a runtime matrix

Record the manifest digest from a trusted checkout using
`LC_ALL=C shasum -a 256 docs/evidence/RUN_ID/manifest.json`. Supply the first
field to the matrix command:

```sh
python3 -m phoenix replay-matrix RUN_ID --python python3.9 --python python3.14 \
  --expect-manifest-sha256 DIGEST
```

A malformed digest or a mismatch exits 2 before any interpreter lookup or
payload read. A matching digest still requires the full ledger and bundle
checks. Every invocation uses the same verified snapshots, and the fresh
matrix JSON includes one `manifest_sha256` for the whole matrix.
[Verification record](maintenance/2026-12-15-matrix-manifest-pin.md).

## Execution boundary

Optional Docker verification is available with `python3 -m phoenix container-verify`.
It requires a Linux cgroup-v2 Docker engine and first-use registry access. It runs
the unchanged HTTP verifier and candidate inside a restricted, disposable
container with no host credentials forwarded and no external network. See the
[container setup and precise limits](container-runner.md). A missing runtime
returns exit code 2; it never silently executes the candidate on the host.

To repeat a trusted archived run without another model call:

```sh
python3 -m phoenix replay PUBLISHED_RUN_ID
python3 -m phoenix replay PUBLISHED_RUN_ID --container --timeout 90
```

Replay validates the ledger, manifest and recorded hashes before executing
archived code from verified bytes. Local replay uses temporary candidate/predecessor copies
and leaves the archive unchanged. Exit code 0 means acceptance passed, 1 means
acceptance failed, and 2 means the requested record was refused (including a
generation failure or inconsistent evidence). Hash consistency is not a security
sandbox or an independent signature.

`replay --container` uses the archived verifier and predecessor/fixture, rather
than the current harness used by `container-verify`. It passes only already
verified source bytes to Docker, does not load the archived verifier on the host,
and reports the record ID and hashes alongside its runtime observations.
An unavailable Docker runtime returns exit code 2 without host fallback.

The default generator returns code as structured text; local verification and replay without `--container` run it using a
temporary working directory and a minimal environment. This is normal local
execution of code, **not a security sandbox**. It can access files and network
resources allowed to the operating-system user. Evaluate only trusted candidates,
or run the entire repository inside a disposable VM/container without secrets.
Do not treat a Git worktree, a subprocess, or a prompt instruction as isolation.

The notebook is a static site. It runs no candidate code in visitors' browsers
and has no model API calls, registration, tracking, or server secret.

## Contract 002 generation and reference checks

Contract 002 supports explicit per-inbox expiry and atomic migration from v1,
with retention disabled initially. Generate it with the full 32-check frozen
acceptance package and a successful contract-001 predecessor:

```sh
python3 -m phoenix rebuild --contract 002 --attempts 2 --timeout 300 \
  --predecessor docs/evidence/20261103T023452Z-4ec8a9/server.py
```

The default remains contract 001 with local acceptance. For contract 002, add
`--container --verification-timeout 90` to preflight Docker before provider use,
then evaluate the generated source with the complete frozen package inside
Docker. Only the host CLI generates code; it receives no verifier/predecessor.
Later container/runtime report errors preserve the complete zero-check bundle
without host fallback or another model call. Completed AI archives support
local, Docker and runtime-matrix replay. See the
[container-generation controls](maintenance/2026-11-05-retention-container-rebuild.md). This 32-check fixture
still requires a v1 predecessor; use the separate continuity command below for a v2-to-v2 handoff.

The distinct `retention-ai-v1` profile includes the exact generation prompt and
all frozen dependencies. Generation failures retain zero-check bundles; local
evaluator errors retain generated source as `verification-error`, with no
acceptance verdict, mode switch or another model attempt. Private diagnostics
stay in ignored `.phoenix/generator-errors/latest-verification.log`. See the
[actual generation, method change and checks](maintenance/2026-11-04-retention-ai.md).

The separate AI-assisted reference makes no model call. To run its checks:

```sh
python3 -m phoenix verify-retention
python3 -m phoenix verify-retention --full
python3 -m phoenix verify-retention --full --publish
python3 -m phoenix verify-retention --predecessor docs/evidence/RUN_ID/server.py
```

The default is the original 13-check pilot. `--full` composes it with 19 baseline
checks that explicitly expect schema version 2. The result needs all 32 distinct
check IDs to pass. Candidate/predecessor bytes are captured once for both phases;
each phase creates its own predecessor-populated database. Incomplete checks or
changed source bindings cannot produce a combined pass. These reference checks
remain separate from AI generation and its metrics. See the
[composed verification and method change](maintenance/2026-10-28-retention-composed.md).

These are local subprocess checks of trusted code, not a hostile-code sandbox.
Migration data comes from the predecessor's HTTP API. After migration has been
checked, only synthetic v2 events are backdated directly in SQLite while stopped
to exercise expiry deterministically. The pilot reports this method explicitly,
does not call a model and does not publish AI attempts. Default baseline
verification and generation remain on contract 001. See the
[complete pilot contract](../specs/webhook-inbox-retention.md) and
[verification record](maintenance/2026-10-27-retention-pilot.md).

`--full --publish` archives the exact entrypoint, all four project-module
dependencies, candidate, predecessor and contract used by the reference check.
It publishes a contract-002 reference row, not an AI attempt. Only full 32-check
mode supports publication. `python3 -m phoenix replay RUN_ID` verifies every
artifact and binding, then loads the frozen modules from temporary verified
copies. The current workspace verifier is not imported and the archive is not
written to. Add `--container --timeout 90` for a contract-002 archive to execute
its full verified dependency package inside Docker, with no archived code loaded
on the host. All eight source/contract hashes, the 32-check profile and boundary
observations must match. Docker remains optional; runtime failures exit 2 without
host fallback. See the [archive profile](maintenance/2026-10-29-retention-archive.md)
and [container replay checks](maintenance/2026-10-30-retention-container.md).

### Pin a published replay

Record the SHA-256 of `docs/evidence/RUN_ID/manifest.json` from a trusted
checkout with `LC_ALL=C shasum -a 256 docs/evidence/RUN_ID/manifest.json`.
Pass the first field, exactly 64 lowercase hexadecimal characters, to replay:

```sh
python3 -m phoenix replay RUN_ID --expect-manifest-sha256 DIGEST
```

Local and Docker replay exit 2 on a mismatch before reading the report or
source bytes. A match still requires verification of the ledger, artifact
hashes and report bindings. A completed pinned replay includes
`manifest_sha256` in its fresh output. Treat the recorded digest as a
statement of which exact manifest to use and select a trusted archive.
[Verification record](maintenance/2026-12-14-replay-manifest-pin.md).

## V2-to-v2 policy and data continuity

Choose trusted candidate and predecessor files that both implement contract 002:

```sh
python3 -m phoenix verify-continuity --candidate path/to/trusted/v2.py \
  --predecessor path/to/trusted/previous-v2.py --output-dir path/to/new-continuity-bundle
python3 -m phoenix replay-continuity path/to/new-continuity-bundle
```

`verify-continuity` runs eight separate HTTP checks of existing policies, event
data and idempotency across handoff, restart, explicit expiry and expired-key reuse.
It creates enabled, explicitly disabled and longer-policy inboxes through the v2
predecessor. Synthetic timestamps are backdated through SQLite only while stopped,
then observed again through predecessor HTTP before handoff. This does not claim
that real time elapsed.

Omit `--output-dir` to print the report without saving a bundle. With a new output
directory, the command saves five frozen inputs (candidate, predecessor, contract,
continuity verifier and HTTP helper), plus `report.json` and `manifest.json`.
Replay checks the complete file set, hashes, kind/profile and source bindings
before loading code; it executes verified temporary copies and leaves the bundle
unchanged. Preserve failed observations as well as passes.

Both commands are local-only trusted-code execution with normal user permissions.
They make no model calls and add no AI ledger rows. The eight checks do not replace
or extend the existing 32-check reconstruction/migration fixture, which continues
to require a v1 predecessor. See the [fixture, evidence and limits](maintenance/2026-11-06-v2-continuity.md).

### Pin a continuity bundle

Record the SHA-256 of `manifest.json` from a trusted copy. For example, run
`LC_ALL=C shasum -a 256 path/to/trusted-bundle/manifest.json` and keep the first field.
Supply that previously recorded value to replay:

```sh
python3 -m phoenix replay-continuity path/to/bundle --expect-manifest-sha256 DIGEST
```

Replay requires 64 lowercase hexadecimal characters when a pin is supplied.
Invalid input or a mismatch exits 2 before reading the bundle's report and
source bytes. A match still requires all artifact hashes,
report bindings and profile checks. Replay reports `manifest_sha256` for the
captured bytes with or without a pin. Reformatting the JSON changes that
fingerprint. The digest identifies the manifest bytes, and the operator still
decides which bundle to trust.
[Verification record](maintenance/2026-12-13-continuity-manifest-pin.md).


## Explicit loopback delivery

Run `python3 -m phoenix deliver-event --source http://127.0.0.1:8787 --event-id
EVENT_ID --destination http://127.0.0.1:9000/webhook --timeout 3` after starting
both local services. Set `PHOENIX_ADMIN_TOKEN` to the inbox's existing admin
token. The token travels to the worker through stdin and is used only for the
source GET. Exit 0 records a 2xx receiver response, 1 records another receiver
status, and 2 records refusal, source failure or an uncertain delivery.

The overall worker deadline covers startup and both HTTP operations. A POST
that has started may have reached the receiver even if the deadline expires.
The receipt preserves that uncertainty. See [bounds and receipt semantics](delivery.md).

## Publish the notebook with GitHub Pages

The included Pages workflow publishes `docs/` on pushes to `main`. Enable Pages
with GitHub Actions as the build source. The published URL is:
https://keyofthequestion.github.io/phoenix-rebuild/

Verification and evidence integrity checks run before publication. AI rebuilds
are initiated on a trusted local machine, not on public pull-request jobs with
an account key. The normal CI requires no model credentials.

## Development

```sh
python3 -m unittest discover -s tests -v
python3 -m compileall -q phoenix examples/reference
python3 -m phoenix verify
python3 -m phoenix audit
```

Reconstruction results are evidence: keep historical attempts even when improving
the harness. Describe material method changes in the changelog, and give each run
its own contract and verifier snapshots.

## Notebook browser checks

These optional development tools require Python 3.10+; the following example
uses Python 3.12 in a local, ignored environment. The reference service and
independent HTTP harness continue to need only Python 3.9+ and its standard
library.

```sh
python3.12 -m venv .phoenix/browser-env
.phoenix/browser-env/bin/python -m pip install -r requirements-browser.txt
.phoenix/browser-env/bin/python -m playwright install --only-shell chromium
.phoenix/browser-env/bin/python tests/browser_smoke.py
```

On Linux, use `install --with-deps --only-shell chromium` to install Chromium's
system libraries as well. See the official [Playwright browser installation guide](https://playwright.dev/python/docs/browsers).
The pinned Playwright package and matching browser binary are test dependencies;
the public site still has no frontend build step or browser automation dependency.

The suite starts and stops its own local HTTP server on an assigned free port,
uses fresh browser contexts, and checks the real site under a project subpath.
It covers ledger counts, filtering, language persistence, every record's dialog
and artifact URLs, contract navigation, and failed ledger/report loading.
`python3 -m unittest discover -s tests -v` keeps running only the dependency-free
unit checks. Run `tests/browser_smoke.py` explicitly for browser coverage.
CI runs both suites; the existing Pages workflow also requires both to pass.

## Local candidate checkpoints

After syntax validation and before local or Docker acceptance, `rebuild` saves
a unique private directory under ignored `.phoenix/rebuild-checkpoints/`.
It contains `server.py`, `predecessor.py`, the captured contract/verifier package,
`prompt.md`, and `checkpoint.json` with reported generator provenance and a null
acceptance verdict. Contract 002 includes its full four-module verifier closure.
`manifest.json` is written last and maps every other filename to its SHA-256.
A missing, unreadable or mismatching manifest means incomplete or changed input,
not a usable evidence bundle. The checkpoint is outside the generator workspace.

A process exit after that write leaves the checkpoint available for manual
inspection. A successful public `publish` return removes only that attempt's
checkpoint; an interrupted evaluator or failed publication leaves it in place.
If cleanup fails, the command warns and the published report remains authoritative.
An older checkpoint is never deleted by a later attempt. For validated
contract-001 attempts, publication stages captured candidate/predecessor bytes
in fresh temporary files instead of reopening their mutable acceptance paths.
This also applies when container verification returns a runtime error. Generation
failures before a valid candidate retain their existing publication behavior. Checkpoint creation
failure stops before acceptance and does not trigger another model call.

Inspect filenames, manifest hashes and metadata before deciding how to handle a
leftover. Compare the candidate hash with existing published reports: publication
may have completed before interruption or cleanup. Checkpoints are not discovered
by `audit`, do not enter `docs/runs.json`, and are never automatically executed,
resumed or converted to successes/failures. The current `replay` command accepts
only published evidence, not this local format. Do not copy a checkpoint into a
public archive and infer a missing verdict. Keep it local until reviewed.

This preserves completed generated bytes across process termination, not across
power loss or storage failure. Before a valid candidate is returned, a separate
input-only checkpoint now retains invocation inputs as described below; it cannot
supply missing generated output or a missing acceptance verdict.
The local snapshot is not a hostile-code sandbox, independent attestation, or
a guarantee that partially completed publication can be recovered automatically.

## Pre-generation input checkpoints

Before each model invocation, `rebuild` saves a private, unique directory under
ignored `.phoenix/generation-checkpoints/`. It captures the exact prompt, public
contract, frozen verifier package and predecessor outside the generator workspace.
Only the contract and response schema are still staged for the provider. Docker
preflight and CLI version discovery precede this step and retain their existing
failure behavior. A checkpoint storage error stops before the model call.

The format uses `checkpoint.json` with kind `pending-generation-checkpoint`,
contract ID, capture time, initial generator provenance and a null acceptance
verdict. There is no `server.py`. Initial usage remains unknown even if the
provider later completes. `manifest.json`, written last, binds every other file;
missing or mismatched inputs mean incomplete/changed storage. Contract 002
includes its complete captured verifier support package. No credentials, raw
provider logs or generated output are added to this input-only snapshot.

Interruption or failed public publication leaves the input snapshot in place.
Successful publication of either a completed attempt or a generation failure
removes only this invocation's input checkpoint. Published generation-failure
artifact sets remain unchanged; this does not add a predecessor to legacy v1
failure bundles. A cleanup error warns and
leaves the published report authoritative. Older input checkpoints and the
separate candidate checkpoints are not removed by that cleanup. During acceptance
there can be both an input-only and a validated-candidate checkpoint.

These local directories are not ledger rows, acceptance reports or supported
replay bundles. They are never automatically executed, retried, resumed or
published. A leftover alone establishes neither model completion nor failure;
publication might have finished before cleanup. Review the full file set and
hashes alongside existing public evidence before drawing conclusions. Retention
across process exit does not promise power-loss durability, automatic publication
recovery, source blindness or protection against a hostile process.

## Read-only checkpoint inspection

```sh
python3 -m phoenix inspect-checkpoint .phoenix/generation-checkpoints/DIRECTORY
python3 -m phoenix inspect-checkpoint .phoenix/rebuild-checkpoints/DIRECTORY
```

Replace `DIRECTORY` with a local snapshot directory. The command supports the
version-1 `pending-generation-checkpoint` and `unverified-rebuild-checkpoint`
formats for contracts 001 and 002. It checks the complete expected file set,
manifest digests, metadata kind/version/contract and stored null acceptance
verdict. Stored capture time must include UTC. Duplicate JSON fields, extra
metadata fields, missing/changed/unexpected artifacts, symlinked checkpoint
directories or files, and nonregular artifacts are refused. It does not follow
final-component file symlinks; intermediate parent-directory aliases may resolve
normally. Read consistency is not an atomic filesystem snapshot or a boundary
against hostile concurrent replacement.

Exit 0 emits JSON with `kind: local-checkpoint-inspection`, `status: consistent`,
the checkpoint kind, contract, artifact count, `manifest_sha256`, candidate digest
when present, and `acceptance_verdict: null`. Exit 2 emits a static refusal diagnostic, without
copying private paths or source contents into it. The Python API is
`phoenix.checkpoints.inspect_checkpoint(path)`, raising `CheckpointError` on refusal.
The inspector does not compile/import checkpoint source, launch a model or
subprocess, resume a run, write files, repair a manifest or update the ledger.
Even syntactically invalid source can have consistent stored hashes; inspection
adds no acceptance outcome or proof of authorship. A maintainer controls both
files and hashes. Review existing published evidence before deciding what a
leftover means, and preserve uncertainty.

Inspection limits are 32 KiB for the manifest, 64 KiB for metadata, 4 MiB per
other artifact, and 16 MiB in total artifact bytes (manifest excluded). These
are byte limits, not an execution-time guarantee for arbitrary storage. The
reader rejects special files and uses nonblocking/no-follow open flags where
the operating system provides them. Unknown future checkpoint formats are
refused rather than executed or silently interpreted.

### Pin the inspected manifest

```sh
python3 -m phoenix inspect-checkpoint DIRECTORY --expect-manifest-sha256 DIGEST
```

Use a previously recorded `manifest_sha256` for `DIGEST`: exactly 64 lowercase
hexadecimal characters. Python callers can use
`inspect_checkpoint(path, expected_manifest_sha256=digest)`. An invalid digest
is refused before filesystem access. A mismatch exits 2 after reading the
bounded manifest and before reading checkpoint metadata or source artifacts.
A matching digest continues every existing metadata, file-set and artifact-hash
check; it cannot bypass consistency validation. Inspection validation errors
never echo the provided value or checkpoint path; ordinary argparse syntax
errors retain their existing command-line parsing behavior.

`manifest_sha256` hashes the exact captured `manifest.json` bytes. JSON whitespace
or line-ending changes therefore change it even when parsed values are equal.
It distinguishes complete input bindings, including prompt/verifier/predecessor
and stored metadata, while a candidate digest alone describes only `server.py`.
Generation-input checkpoints have no candidate, but still have a manifest
fingerprint. A fingerprint identifies bytes rather than authorship or a passing
implementation. The command still returns a null acceptance verdict and writes
no ledger row. Keep its non-atomic filesystem and storage bounds in mind when
interpreting observations; a supplied digest does not broaden those boundaries.
