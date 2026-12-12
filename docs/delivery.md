# Loopback event delivery pilot

The client reads one stored event through its inbox HTTP API and sends its
original UTF-8 body to an explicitly selected IPv4 loopback HTTP receiver.
This implements the first bounded delivery experiment in roadmap item 8.

```sh
export PHOENIX_ADMIN_TOKEN="the-admin-token-used-by-your-local-inbox"
python3 -m phoenix deliver-event --source http://127.0.0.1:8787 \
  --event-id EVENT_ID --destination http://127.0.0.1:9000/webhook --timeout 3
```

Both services must already be running. Every invocation makes at most one POST.
The source must be an origin with an explicit port. The destination can include
a path and query. Both require the literal host `127.0.0.1`, the `http` scheme,
a port from 1 to 65535 and an ASCII URL of at most 2048 characters. Credentials
and fragments in URLs are refused before network use.

The admin token is read from the environment and passed to a temporary worker
through stdin. Only the source GET receives Authorization. The POST copies
captured `content-type`, `x-webhook-id` and `x-event-type` when present and adds
`X-Phoenix-Event-Id`. Transport headers are generated for the receiver.
Header values containing control characters are refused.

| Resource | Limit |
| --- | --- |
| Source event JSON | 512 KiB |
| UTF-8 body | 65,536 bytes |
| Copied header names and values | 8,192 characters, Latin-1 |
| Receiver response inspection | 8,192 bytes plus one lookahead byte |
| Overall worker deadline | 0.1..10 seconds, default 3 |
| Forced worker cleanup | Up to 5 additional seconds |
| Destination POST attempts | At most 1 per invocation |

The worker validates the event ID, body type and SHA-256 before sending.
The parent enforces an overall deadline across worker startup, source GET and
receiver POST, including slow streams. Response contents are discarded after
the bounded read. Receipts contain counts and digests rather than response
bodies or credentials. Redirects are recorded directly. The client performs no
automatic retry and uses a new connection for the receiver.

| Receipt status | Meaning | CLI exit |
| --- | --- | --- |
| `ready` | A dry run successfully validated the source event and any supplied preconditions | 0 |
| `delivered` | A receiver response in the 200..299 range was read | 0 |
| `rejected` | The receiver returned another HTTP status | 1 |
| `source-error` | Fetching or validating the event failed before a POST started | 2 |
| `delivery-unknown` | A POST started but its response could not be established | 2 |

Before attempting the POST, the worker flushes a phase marker. The parent
preserves an observed marker through timeouts or partial results, and validates
attempt counts and HTTP status against the claimed receipt. A missing response
after POST begins leaves an uncertain outcome. Calling the command again may
send the event again. Receiver-side idempotency remains the receiver's responsibility.

The worker source is captured into a temporary file and its SHA-256 appears in
the receipt. Backend reconstruction uses contracts 001/002. Delivery receipts
are separate client observations with no model call or AI-ledger row. This
pilot is for trusted local development services. Delivery to other hosts and a
durable outbox need a subsequent destination policy and contract.

`tests/test_delivery.py` uses independent HTTP receivers and an actual inbox.
It checks raw bytes, metadata, credential isolation, redirects, receiver failure,
malformed/oversized sources, refused inputs, deadlines, uncertain outcomes,
response limits, CLI exits and body boundaries. A separate control injects
inconsistent and partial worker messages.

`tests/delivery_smoke.py` runs those controls using the latest successful v2 AI
inbox. Its `DELIVERY_EVIDENCE=` report identifies the source record, runtime
and hashes of the current worker, HTTP helper, inbox, checks, runner, CLI and
record support. CI and Pages run it without model credentials. Historical
checkout observations can be reproduced from their commit and source snapshots.
See the [first observations](maintenance/2026-11-07-loopback-delivery.md).

The script can be invoked by absolute path from outside the checkout:
`python3 /path/to/phoenix-rebuild/tests/delivery_smoke.py` (replace the path).
Its CLI subprocess checks explicitly use the script's checkout root, rather
than relying on the caller's current directory to import `phoenix`.
CI's Python matrix and Pages run this check from `runner.temp`. This uses the
current client checks and does not add model calls or backend acceptance items.
[Working-directory regression](maintenance/2026-11-24-delivery-verification-cwd.md).

## Pin the body digest

```sh
python3 -m phoenix deliver-event --source http://127.0.0.1:8787 \
  --event-id EVENT_ID --destination http://127.0.0.1:9000/webhook \
  --expect-body-sha256 "$EXPECTED_DIGEST" --journal ./deliveries.sqlite3
```

Set `EXPECTED_DIGEST` to a trusted digest of the exact original UTF-8 body
bytes, including any whitespace or trailing newline. The client first checks
the fetched event against its own reported digest, then compares the
computed SHA-256 to the supplied value before the POST phase begins.
The check covers the body bytes. Event identity and forwarded headers follow
the existing delivery checks.

The flag accepts 64 lowercase hexadecimal characters. A malformed value
returns exit 2 before journal creation or network access. A valid value
that differs from the fetched body returns `source-error` with
`error: source-body-digest-mismatch`, `attempts: 0` and `http_status: null`.
The result carries the requested `expected_body_sha256` and, when the body
was validated, the observed `body_sha256`. When final persistence succeeds,
the journal keeps the same digest evidence. A timeout receipt may contain the
expected digest alone, which records what was requested.
If a worker reports that it started a POST but its completion lacks the
matching digest, the client reports `delivery-unknown`.

Python callers can pass `expected_body_sha256=DIGEST` to `deliver_event`.
[Verification record](maintenance/2026-11-15-delivery-body-pin.md).

## Check a delivery without sending it

```sh
python3 -m phoenix deliver-event --source http://127.0.0.1:8787 \
  --event-id EVENT_ID --destination http://127.0.0.1:9000/webhook --dry-run
```

A dry run checks the destination URL format and any supplied destination
policy, then fetches and validates the source event under the existing worker
deadline. It also enforces `--expect-body-sha256` if supplied. On success the
receipt carries `dry_run: true`, `status: ready`, `attempts: 0`,
`http_status: null`, the validated body digest and the number of bytes
that would be sent. Source or precondition failures return exit 2.

The receiver port need not be listening. The parent validates its URL and
omits it from the dry-run worker input. A later send fetches and validates
the event again. Use `--expect-body-sha256` to require the digest observed
in a preflight.
Combining `--dry-run` with `--journal` returns exit 2 before network access
or journal creation. Python callers can set `dry_run=True`.
[Verification record](maintenance/2026-11-16-delivery-dry-run.md).

## Optional local attempt journal

Use a new local file to keep an attempt even if the client is interrupted:

```sh
python3 -m phoenix deliver-event --source http://127.0.0.1:8787 \
  --event-id EVENT_ID --destination http://127.0.0.1:9000/webhook \
  --journal ./deliveries.sqlite3
python3 -m phoenix delivery-history --journal ./deliveries.sqlite3 --limit 20
```

The parent commits an `unconfirmed` row before starting the network worker.
The row identifies this invocation, event, UTC start and worker hash, with
SHA-256 fingerprints of the source and destination URL strings. It stores no
URLs, tokens, request bodies or receiver response contents. Fingerprints are
comparison values, not encryption of guessable URLs. Files remain local and are
ignored by Git; they are never uploaded to the AI ledger automatically.

After the worker finishes, a second transaction stores a filtered receipt and
the row becomes `finished`. Its receipt can still say `delivery-unknown`.
Every journaled stdout receipt includes `journal_attempt_id` and `journal_saved`.
If final persistence fails, the observed HTTP result stays in stdout with
`journal_saved: false`, `journal_error: final-receipt-not-saved` and CLI exit 2.
That storage failure does not mean the receiver missed the event.

| Journal state | What is known |
| --- | --- |
| `unconfirmed`, receipt `null` | This invocation was recorded; the client may still be running or may have stopped before or after sending. |
| `finished` | A final client receipt was persisted; inspect its status and HTTP outcome. |

An interruption can leave a row unconfirmed even after a receiver accepted the
POST. History neither labels it failed nor retries it. Another explicit
`deliver-event` invocation creates another attempt and may deliver a duplicate.
This log has no queue, automatic recovery/resend or exactly-once guarantee.

The journal uses SQLite rollback mode with `synchronous=FULL` and a one-second
lock wait per connection. Journal setup and final persistence are separate from
the existing worker-wide network deadline. A new file has mode 0600 and is
initialized privately before exclusive hard-link publication; its directory must
already exist on a filesystem supporting same-directory hard links. Concurrent
first use cannot observe an empty published database. Existing file permissions
are not changed. This does not promise recovery from every OS/storage failure.

The client checks the raw SQLite identity, version and rollback-mode header
before opening an existing file with SQLite. Unrelated databases and WAL-mode
files are refused before HTTP use, avoiding recovery writes or WAL sidecar
creation during refusal. Unsupported, locked or unavailable journals prevent
the invocation from contacting either service. This concerns trusted local
files; it is not protection against adversarial path replacement.

History opens a supported journal read-only, returns a page of 1..100 attempts
(default 20), and never creates a missing file or contacts services. The journal
has no automatic deletion or size cap; manage its storage locally. The
[journal observations](maintenance/2026-11-08-delivery-journal.md) include actual
process interruption, competing clients, a failed final commit, unrelated hot
rollback journals and WAL refusal. Those initial journal observations recorded 21 checks;
the earlier 12-check reports retain their original sources and outcomes.

## Optional destination policy

An invocation can require an explicit approved receiver list. Create the
ignored local directory with `mkdir -p .phoenix`, then save this UTF-8 JSON as
`.phoenix/destinations.json`:

```json
{
  "schema_version": 1,
  "destinations": ["http://127.0.0.1:9000/webhook"]
}
```

```sh
python3 -m phoenix deliver-event --source http://127.0.0.1:8787 \
  --event-id EVENT_ID --destination http://127.0.0.1:9000/webhook \
  --destination-policy .phoenix/destinations.json --journal ./deliveries.sqlite3
```

The file must be a regular file of at most 16,384 bytes, containing exactly
`schema_version` (integer 1) and `destinations` (1..16 distinct URL strings).
Every entry must satisfy the existing literal IPv4 loopback HTTP address rules,
including unused entries. Duplicate JSON keys, unknown fields, malformed JSON,
unsupported versions, duplicate URLs and unavailable/nonregular files are refused.
Directory and FIFO refusals release their file descriptors.

The destination argument must match one approved string exactly, including
port, path, query, escaping and an optional trailing slash. There are no
wildcards, prefix matching, URL normalization or hostname resolution rules.
The client still follows no redirects and sends at most one POST. These
additional restrictions never permit an address refused by the original client.

Validation happens before either HTTP operation or journal creation. Refusal
returns CLI exit 2 with a diagnostic that omits policy contents, file paths and
destination values; it creates no journal attempt and no AI ledger entry.
The option is per invocation. Omitting it retains the original explicit-URL
behavior; this is an operator guard, not account-wide or OS enforcement.

The policy is read once before the invocation starts its network work. Edits
after that capture affect subsequent invocations, not an in-progress POST.
Every returned final receipt includes `destination_policy_sha256`, the SHA-256
of exactly those captured bytes, including whitespace. A saved final journal
receipt retains the same field for delivered, rejected, source-error and
delivery-unknown outcomes. Policy URLs, paths and contents are not stored there.
Interrupted `unconfirmed` rows keep their prior format: they do not establish
which policy was used. History does not re-check policies or resend attempts.

Policy files are plaintext local configuration. The hash is a comparison value,
not encryption or an independent signature. As with the journal, trusted local
files are assumed; this does not defend against a malicious caller replacing
the code or choosing to omit the option. Captured bytes are bounded; arbitrary
filesystem I/O is outside the network worker's absolute deadline. The FIFO and
descriptor-lifetime observations use POSIX hosts. Delivery to external hosts,
durable queues and recovery resends remain future work.

See the [actual policy observations](maintenance/2026-11-09-destination-policy.md).
Those policy observations recorded 30 checks and froze the policy module and checks
alongside the existing source closure. Earlier 12/21-check reports remain intact.

## Continue delivery history

The first query returns the newest page with a `next_cursor` field:

```sh
python3 -m phoenix delivery-history --journal ./deliveries.sqlite3 --limit 20
python3 -m phoenix delivery-history --journal ./deliveries.sqlite3 --limit 20 \
  --cursor TOKEN_FROM_NEXT_CURSOR
```

Use the returned non-null token with the same journal to read older pages.
`next_cursor: null` means that this query found no additional row. Each page
returns at most 1..100 rows, default 20; an empty journal returns an empty list
and null cursor. Even an exact terminal page has no continuation token.

The order is `(started_at DESC, id DESC)`. Continuation uses a strict comparison
against the last visible pair, so equal timestamps use the ID tie-breaker and
records with newer keys do not shift subsequent pages. A read-only SELECT
fetches at most `limit + 1` rows to detect continuation. Sorting/scanning work
is not bounded by that returned-row limit; no query-latency guarantee is made.

New journals create an index on `(started_at DESC, id DESC)` in the same
transaction as the table, before the completed database is published. It
supports the ordinary first-page and cursor-page ordering without a temporary
sort in the observed SQLite plans. Additional filters can still require
scanning many rows. This trades index storage and write maintenance for ordered
access; it does not promise a maximum query time. Existing journals without
the index remain readable and writable, with no automatic index upgrade or
changes during read-only history queries.
[Index and legacy compatibility observations](maintenance/2026-11-25-history-index.md).

Pages are not a transaction snapshot across invocations. Receipt finalization
can become visible on a later page without changing order. A late commit with
an older key can appear later; external timestamp edits/deletions or clock
changes are not hidden by a snapshot promise. History never freezes writers,
retries delivery, changes receipt states or writes the journal.

The token is unpadded URL-safe base64 of canonical compact ASCII JSON
`[1, started_at, id]`, at most 256 characters. The key is a printable ASCII
string of 1..64 characters and the ID is 32 lowercase hexadecimal characters.
Malformed types, unsupported versions, invalid/oversized text, noncanonical JSON
or base64, and padded tokens refuse before the journal is opened, with CLI exit
2 and a diagnostic omitting the token. The cursor contains only a key already
visible in local history. It is unsigned, unencrypted and not bound to a journal
identity; it grants no authorization and can be edited to choose a seek position.

Python callers can use `delivery_history_page(path, limit=20, cursor=None)` to
receive `{"attempts": [...], "next_cursor": ...}`. The existing
`delivery_history(path, limit=20)` still returns a list with the same newest-row
behavior. The CLI's `next_cursor` is additive. Column layout, journal version,
supported file mode, permission checks and missing-file behavior are unchanged.

The [pagination observations](maintenance/2026-11-10-history-pagination.md)
include complete traversal of 123 synthetic rows, timestamp ties, newer inserts,
finalization between pages and the legacy API. H05 instruments the database
boundary for invalid-input refusal; negative controls exercise canonical checks.
D01 also reads the actual AI-backed delivery receipt through the page API.
The expanded delivery smoke records 38 checks; old reports retain their bytes.

## Index an existing delivery journal

```sh
python3 -m phoenix delivery-journal-index --journal ./deliveries.sqlite3
```

This explicit maintenance command adds the time/ID order index to an existing
supported journal. It never creates a missing journal or connects to a receiver.
The JSON result has `kind: local-delivery-history-index`, the index name, and
`created: true` when added or `false` when the canonical index already exists.
Both outcomes exit 0. Refusal or a database error exits 2 with a diagnostic.
Python callers can use `index_delivery_history(path)`.

The command uses a `BEGIN IMMEDIATE` transaction and the journal's existing
one-second lock wait. Building the index can hold up writers; the lock wait
does not bound the build's execution time. A commit failure rolls back the
change and returns an error instead of reporting creation. Rows, receipts,
column layout and journal version are preserved. Repeated or concurrent
requests do not rebuild an existing canonical index.

A same-name index must be the nonunique, nonpartial binary-collation index
on `started_at DESC, id DESC` for `delivery_attempts`. Equivalent ASCII casing
of the index name is accepted in both normal and preview modes without renaming
or rebuilding the existing index. The result retains the canonical command name.
Unexpected definitions
or same-name objects on other tables are refused without replacement.
Unrelated files and unsupported/WAL journals retain the existing refusal
rules. This operation is optional; ordinary history reads and delivery writes
do not automatically install the index in old journals.
[Explicit upgrade checks](maintenance/2026-11-26-journal-index-upgrade.md).

### Preview index maintenance without writing

```sh
python3 -m phoenix delivery-journal-index --journal ./deliveries.sqlite3 --dry-run
```

The preview opens an existing supported journal read-only and inspects its
schema in one read transaction. It returns `dry_run: true`, `created: false`,
and `would_create: true` if the order index is absent or `false` if the
canonical index exists. It does not build the index or request a reserved
write lock. Missing/unsupported journals and known table/view/index name or
definition conflicts are refused with exit code 2. Triggers occupy a separate
SQLite namespace and are preserved when their name also matches the index.

The result describes that read snapshot, not a reservation for a later write.
Omitting `--dry-run` performs the normal upgrade with fresh checks and write
locking. Python callers can pass the keyword `dry_run=True` to
`index_delivery_history`; its mode argument must be a boolean.
[Preview checks and limits](maintenance/2026-11-27-index-preview.md).

## Filter delivery history by state

```sh
python3 -m phoenix delivery-history --journal ./deliveries.sqlite3 --state unconfirmed
python3 -m phoenix delivery-history --journal ./deliveries.sqlite3 --state finished --limit 20
```

`unconfirmed` selects attempts awaiting a saved receipt. `finished` selects
attempts with any saved outcome, including `delivery-unknown` and `rejected`.
Omit `--state` to read both states.

The query filters rows before applying the page limit. Pass the same state
with `--cursor TOKEN` to continue that filtered list. Each read sees the journal
state at query time. An attempt finalized between pages leaves the unconfirmed
list. Python callers can pass `state="unconfirmed"` or `state="finished"` to
`delivery_history_page`.

## Filter delivery history by event ID

```sh
python3 -m phoenix delivery-history --journal ./deliveries.sqlite3 --event-id EVENT_ID --state finished
python3 -m phoenix delivery-history --journal ./deliveries.sqlite3 --event-id EVENT_ID \
  --state finished --cursor TOKEN_FROM_NEXT_CURSOR
```

Use the event ID returned by the inbox. SQLite matches it exactly and
case-sensitively against the stored `event_id` before applying the page limit.
If a journal contains attempts from different source origins with the same
event ID, the query returns matches from each origin unless `--source` also
selects one exact source fingerprint. An absent match returns
an empty `attempts` list and a null cursor. The filter accepts the same event
IDs as `deliver-event`, and invalid values return exit code 2 before opening
the journal.

Repeat the same event and state filters when continuing a page. Python callers
can pass `event_id=EVENT_ID` to `delivery_history_page`.
[Event filter observations](maintenance/2026-11-13-history-event.md).

## Filter delivery history by source origin

```sh
python3 -m phoenix delivery-history --journal ./deliveries.sqlite3 \
  --source http://127.0.0.1:8787 --event-id EVENT_ID --state finished
```

Use the exact inbox origin string originally passed to `deliver-event --source`.
The reader accepts an IPv4 loopback HTTP origin with an explicit port, validates
it before opening the journal, and compares its SHA-256 to the existing
`source_sha256` column before applying the page limit. An origin with an optional
trailing slash is valid, but its fingerprint differs from the slashless string.
There is no URL normalization. A nonempty path, query, fragment, credentials,
non-loopback host or malformed port is refused with exit code 2 and a diagnostic
that omits the supplied source. A valid source without matches returns an empty
page and null cursor.

Combine `--source` with `--event-id`, `--destination` and `--state`; repeat all
filters with `--cursor TOKEN`. Python callers can use `source=ORIGIN` in
`delivery_history_page`. History remains read-only and makes no network calls.
No journal migration is needed: source fingerprints were already stored for
every attempt, and the original URL is omitted from history JSON.
[Source filter observations](maintenance/2026-11-23-history-source.md).

## Filter delivery history by receiver URL

```sh
python3 -m phoenix delivery-history --journal ./deliveries.sqlite3 \
  --destination http://127.0.0.1:9000/webhook --event-id EVENT_ID --state finished
```

Supply the same IPv4 loopback HTTP URL string used for delivery. The reader
validates the URL and compares its SHA-256 to the journal's existing
`destination_sha256` before applying the page limit. Matching uses the entire
string, including the port, path, query and any trailing slash. The URL is
hashed in memory and omitted from the JSON output. Use a synthetic URL in
examples and keep secrets out of command-line arguments.

The query opens the journal read-only and makes no HTTP requests. A valid URL
with no matching rows returns an empty page with a null cursor. An invalid
URL returns exit code 2 before journal access. Repeat all filters with
`--cursor TOKEN`. Python callers can pass `destination=URL` to
`delivery_history_page`.
[Receiver filter observations](maintenance/2026-11-14-history-destination.md).

## Look up a delivery receipt

Use the `journal_attempt_id` from `deliver-event` with the same journal file.

```sh
python3 -m phoenix delivery-receipt --journal ./deliveries.sqlite3 --attempt-id ID
```

The lookup reads one row by its primary key. A found attempt has the same
fields as a history row. Its state is `unconfirmed` with `receipt: null` while
the final receipt is pending, or `finished` with the stored receipt. Read
`receipt.status` on a finished attempt to determine the delivery outcome.

| Exit | Meaning |
| --- | --- |
| 0 | The output contains the matching record under `attempt`. |
| 1 | The journal has no matching row. Output contains `attempt: null`. |
| 2 | The identifier is malformed or the journal could not be read. A diagnostic goes to stderr. |

IDs contain 32 lowercase hexadecimal characters. Validation precedes journal
access. Python callers can use `delivery_attempt(path, identifier)` to retrieve
the record or `None`. Both entry points use read-only access.

## Filter delivery history by start time

```sh
python3 -m phoenix delivery-history --journal ./deliveries.sqlite3 --limit 20 \
  --since 2026-12-12T00:00:00Z --until 2026-12-13T00:00:00Z --state finished
```

Use either UTC bound or both. `--since` includes the start and `--until`
excludes the end. History accepts the same timestamp format as the
[journal summary](#summarize-attempts-by-start-time). Repeat the same bounds
and other filters when continuing with `--cursor`. The cursor records a
position by timestamp and ID, and each page reads the journal independently.
Invalid or reversed bounds are refused before opening the journal. Equal
bounds return an empty page. Python callers can pass `since` and `until`
to `delivery_history_page`.
[Verification record](maintenance/2026-12-12-history-time.md).

## Summarize local receipt presence

```sh
python3 -m phoenix delivery-journal-summary --journal ./deliveries.sqlite3
```

By default this read-only command counts the whole existing journal, including
rows beyond the newest history page. Exit 0 returns `kind: local-delivery-journal-summary`
and integer fields `total`, `finished` and `unconfirmed`. An empty valid journal
returns zero for all three. Python callers can use `delivery_summary(path)`.

Counts use one SQLite aggregation statement and the same committed read view.
`finished` means `receipt_json IS NOT NULL`, including rejected, source-error or
uncertain saved outcomes; it does not validate receipt JSON or count successes.
`unconfirmed` is the difference between all rows and those with saved receipts.
It can include an active worker, an interrupted attempt, or a request accepted
by a receiver whose final receipt could not be committed. It never authorizes
a resend. Later calls can observe new attempts or receipt finalization.

The command reads stored journal counts through SQLite. It uses any supplied
source origin or receiver URL to compute a filter fingerprint. Legacy unindexed journals
remain supported. Missing, unrelated, unsupported or WAL files retain the
existing refusal behavior; exit 2 prints a diagnostic without echoing the path.
Counting can scan the journal and hold a read lock until the statement ends.
SQLite uses a one-second lock wait. The scan itself can take longer.
[Observations and limits](maintenance/2026-12-06-journal-summary.md).

### Summarize one stored event ID

```sh
python3 -m phoenix delivery-journal-summary --journal ./deliveries.sqlite3 --event-id EVENT_ID
```

The optional event predicate is bound before the single aggregation statement
returns its counts. It uses the exact stored ID without trimming or case
normalization. For a specific inbox origin, combine it with `--source ORIGIN`.
A nonmatching ID returns zeros. With no filters, the summary covers all rows.
The response retains its three count fields and does not echo the supplied ID;
keep the query context when storing a summary.

Python callers can use `delivery_summary(path, event_id=identifier)`. Validation
uses the existing 1..200-character header-compatible event-ID rule before journal
access. CR/LF, unsupported values and excessive lengths are refused with the
existing exit-2 diagnostic behavior. SQL-like text is treated as a literal ID.
The filter adds no receipt interpretation, HTTP request, resend, schema change,
mutation or new reconstruction check. Counts still describe receipt presence,
and the existing read/locking limitations remain.
[Filtered-count observations](maintenance/2026-12-07-summary-event.md).

### Summarize attempts from one inbox origin

```sh
python3 -m phoenix delivery-journal-summary --journal ./deliveries.sqlite3 \
  --source http://127.0.0.1:8787 --event-id EVENT_ID
```

Use `--source ORIGIN` alone for counts across that inbox service, or add
`--event-id` to narrow the same query to one stored event ID. The command uses
the same origin validation and exact SHA-256 fingerprint as history filtering.
Match the original source string, including its trailing slash if supplied.
No matching rows yields three zero counts. The command reports receipt
presence for committed rows in a single read statement.

Python callers can use `delivery_summary(path, source=origin, event_id=identifier)`.
Invalid origins are refused before SQLite access. The response contains counts
and the report kind. [Verification record](maintenance/2026-12-08-summary-source.md).

### Summarize attempts to one receiver URL

```sh
python3 -m phoenix delivery-journal-summary --journal ./deliveries.sqlite3 \
  --destination 'http://127.0.0.1:8790/receive?channel=demo' --event-id EVENT_ID
```

Use the exact URL supplied at delivery time, including its path and query string.
The command validates the loopback URL before opening SQLite and uses the same
SHA-256 fingerprint as `delivery-history`. Every supplied filter must match.
The command returns three zero counts when no rows match. It neither contacts
the receiver nor prints its URL. Python callers can use
`delivery_summary(path, destination=url, event_id=identifier, source=origin)`.
[Verification record](maintenance/2026-12-09-summary-destination.md).

### Summarize attempts by start time

```sh
python3 -m phoenix delivery-journal-summary --journal ./deliveries.sqlite3 \
  --since 2026-12-11T00:00:00Z --until 2026-12-12T00:00:00Z
```

Use either bound on its own or combine both with any event, source or receiver
filter. `--since` includes attempts that started at the given instant.
`--until` excludes attempts starting at or after it. Use UTC timestamps with
seconds, an optional fraction of one to six digits, and either `Z` or `+00:00`.
The command refuses invalid timestamps and reversed ranges before reading the
journal. Equal bounds yield zero counts. Adjacent windows can share a boundary
without counting the same attempt twice.

The query selects attempts by their recorded start time and counts their
receipts as of the read. Python callers can use
`delivery_summary(path, since=start, until=end)`.
[Verification record](maintenance/2026-12-11-summary-time.md).
