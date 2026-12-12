"""Local attempt history. Unconfirmed records never authorize another POST."""
from contextlib import contextmanager
from datetime import datetime
import base64
import binascii
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile
import uuid

from .delivery import DeliveryError, endpoint, valid_event_id


APPLICATION_ID = 0x50484A31
HISTORY_INDEX = "delivery_attempts_history"
HISTORY_INDEX_SQL = "CREATE INDEX delivery_attempts_history ON delivery_attempts (started_at DESC, id DESC)"
RECEIPT_FIELDS = {
    "schema_version", "kind", "event_id", "started_at", "duration_seconds", "timeout_seconds",
    "worker_sha256", "status", "attempts", "http_status", "error", "body_sha256", "request_bytes",
    "response_bytes_observed", "response_truncated",
    "destination_policy_sha256", "expected_body_sha256",
}


class JournalError(RuntimeError):
    pass


def initialize(path):
    descriptor, name = tempfile.mkstemp(prefix=".phoenix-journal-", dir=str(path.parent))
    os.close(descriptor)
    temporary = Path(name)
    connection = None
    try:
        connection = sqlite3.connect(str(temporary), timeout=1)
        connection.execute("PRAGMA synchronous=FULL")
        with connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("CREATE TABLE delivery_attempts (id TEXT PRIMARY KEY, started_at TEXT NOT NULL, "
                               "event_id TEXT NOT NULL, source_sha256 TEXT NOT NULL, destination_sha256 TEXT NOT NULL, "
                               "worker_sha256 TEXT NOT NULL, receipt_json TEXT)")
            connection.execute(HISTORY_INDEX_SQL)
            connection.execute("PRAGMA application_id=%s" % APPLICATION_ID)
            connection.execute("PRAGMA user_version=1")
        connection.close()
        connection = None
        # Publish only a complete database. Competing creators never replace it.
        try:
            os.link(str(temporary), str(path))
        except FileExistsError:
            pass
    finally:
        if connection is not None:
            connection.close()
        temporary.unlink()


def check_header(path):
    if not path.is_file():
        raise JournalError("A regular Phoenix delivery journal is required")
    with path.open("rb") as handle:
        header = handle.read(100)
    # Check identity before SQLite can recover an unrelated hot journal. Refuse
    # WAL before even a read-only SQLite open can create -wal/-shm sidecars.
    if len(header) != 100 or header[:16] != b"SQLite format 3\x00" \
            or int.from_bytes(header[68:72], "big") != APPLICATION_ID \
            or int.from_bytes(header[60:64], "big") != 1:
        raise JournalError("Not a supported Phoenix delivery journal")
    if header[18:20] != b"\x01\x01":
        raise JournalError("Delivery journal requires SQLite rollback mode")


@contextmanager
def database(path, create=False, readonly=False):
    connection = None
    try:
        path = Path(path).absolute()
        if create and not path.exists():
            initialize(path)
        check_header(path)
        uri = path.as_uri() + ("?mode=ro" if readonly else "?mode=rw")
        connection = sqlite3.connect(uri, uri=True, timeout=1)
        connection.row_factory = sqlite3.Row
        if not readonly:
            connection.execute("PRAGMA synchronous=FULL")
        if connection.execute("PRAGMA application_id").fetchone()[0] != APPLICATION_ID \
                or connection.execute("PRAGMA user_version").fetchone()[0] != 1:
            raise JournalError("Not a supported Phoenix delivery journal")
        columns = [row[1] for row in connection.execute("PRAGMA table_info(delivery_attempts)")]
        if columns != ["id", "started_at", "event_id", "source_sha256", "destination_sha256", "worker_sha256", "receipt_json"]:
            raise JournalError("Invalid delivery journal schema")
        yield connection
    except (OSError, sqlite3.Error, ValueError, TypeError) as error:
        raise JournalError("Delivery journal unavailable: " + type(error).__name__) from error
    finally:
        if connection is not None:
            connection.close()


def index_delivery_history(path, *, dry_run=False):
    """Inspect or explicitly add the optional order index to an existing journal."""
    if type(dry_run) is not bool:
        raise JournalError("Index dry_run must be a boolean")
    with database(path, readonly=dry_run) as connection, connection:
        connection.execute("BEGIN" if dry_run else "BEGIN IMMEDIATE")
        existing = connection.execute("SELECT type, name FROM sqlite_master WHERE type IN ('index', 'table', 'view') AND name = ? COLLATE NOCASE",
                                      (HISTORY_INDEX,)).fetchone()
        if existing is not None and existing["type"] != "index":
            raise JournalError("Unexpected history index definition; existing objects were not replaced")
        created = existing is None
        if created:
            if dry_run:
                return {"index": HISTORY_INDEX, "created": False, "dry_run": True, "would_create": True}
            connection.execute(HISTORY_INDEX_SQL)
        metadata = next((row for row in connection.execute("PRAGMA index_list(delivery_attempts)")
                         if row["name"] == (HISTORY_INDEX if created else existing["name"])), None)
        keys = [(row["name"], row["desc"], row["coll"])
                for row in connection.execute("PRAGMA index_xinfo(delivery_attempts_history)") if row["key"]]
        if metadata is None or metadata["unique"] or metadata["partial"] \
                or keys != [("started_at", 1, "BINARY"), ("id", 1, "BINARY")]:
            raise JournalError("Unexpected history index definition; existing objects were not replaced")
        if dry_run:
            return {"index": HISTORY_INDEX, "created": False, "dry_run": True, "would_create": False}
        return {"index": HISTORY_INDEX, "created": created}


def start_attempt(path, metadata):
    identifier = uuid.uuid4().hex
    with database(path, create=True) as connection, connection:
        connection.execute("INSERT INTO delivery_attempts VALUES (?, ?, ?, ?, ?, ?, NULL)",
                           (identifier, metadata["started_at"], metadata["event_id"], metadata["source_sha256"],
                            metadata["destination_sha256"], metadata["worker_sha256"]))
    return identifier


def finish_attempt(path, identifier, receipt):
    filtered = {key: value for key, value in receipt.items() if key in RECEIPT_FIELDS}
    with database(path) as connection, connection:
        updated = connection.execute("UPDATE delivery_attempts SET receipt_json=? WHERE id=? AND receipt_json IS NULL",
                                     (json.dumps(filtered, ensure_ascii=True, sort_keys=True), identifier))
        if updated.rowcount != 1:
            raise JournalError("Attempt missing or already finished")


def decode_history_cursor(cursor):
    try:
        if not isinstance(cursor, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,256}", cursor):
            raise ValueError
        raw = base64.b64decode(cursor + "=" * (-len(cursor) % 4), altchars=b"-_", validate=True)
        position = json.loads(raw.decode("ascii"))
        if not isinstance(position, list) or len(position) != 3 or type(position[0]) is not int or position[0] != 1 \
                or not isinstance(position[1], str) or not 1 <= len(position[1]) <= 64 \
                or any(not 32 <= ord(c) <= 126 for c in position[1]) \
                or not isinstance(position[2], str) or not re.fullmatch(r"[0-9a-f]{32}", position[2]):
            raise ValueError
        if json.dumps(position, separators=(",", ":"), ensure_ascii=True).encode("ascii") != raw \
                or base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=") != cursor:
            raise ValueError
        return position[1], position[2]
    except (ValueError, TypeError, binascii.Error, RecursionError) as error:
        raise JournalError("Invalid delivery history cursor") from error


def _attempt_record(row):
    item = dict(row)
    receipt_json = item.pop("receipt_json")
    if receipt_json is None:
        item.update(state="unconfirmed", receipt=None)
    else:
        item.update(state="finished", receipt=json.loads(receipt_json))
    return item


def delivery_attempt(path, identifier):
    """Read one attempt by its journal ID."""
    if not isinstance(identifier, str) or not re.fullmatch(r"[0-9a-f]{32}", identifier):
        raise JournalError("Invalid delivery attempt ID")
    with database(path, readonly=True) as connection:
        row = connection.execute("SELECT * FROM delivery_attempts WHERE id = ?", (identifier,)).fetchone()
        if row is None:
            return None
        return _attempt_record(row)


def _source_fingerprint(source):
    try:
        endpoint(source, source=True)
    except DeliveryError:
        raise JournalError("Invalid delivery history source origin") from None
    return hashlib.sha256(source.encode("ascii")).hexdigest()


def _destination_fingerprint(destination):
    try:
        endpoint(destination)
    except DeliveryError:
        raise JournalError("Invalid delivery history destination URL") from None
    return hashlib.sha256(destination.encode("ascii")).hexdigest()


def delivery_history_page(path, limit=20, cursor=None, *, state=None, event_id=None, destination=None, source=None,
                          since=None, until=None):
    if type(limit) is not int or not 1 <= limit <= 100:
        raise JournalError("History limit must be an integer from 1 to 100")
    if state not in (None, "unconfirmed", "finished"):
        raise JournalError("History state must be unconfirmed or finished")
    if event_id is not None and not valid_event_id(event_id):
        raise JournalError("Use an event ID of 1..200 printable header characters")
    position = decode_history_cursor(cursor) if cursor is not None else None
    filters = []
    parameters = []
    _add_time_filters(filters, parameters, since, until)
    if position is not None:
        filters.append("(started_at, id) < (?, ?)")
        parameters.extend(position)
    if event_id is not None:
        filters.append("event_id = ?")
        parameters.append(event_id)
    if source is not None:
        filters.append("source_sha256 = ?")
        parameters.append(_source_fingerprint(source))
    if destination is not None:
        filters.append("destination_sha256 = ?")
        parameters.append(_destination_fingerprint(destination))
    if state == "unconfirmed":
        filters.append("receipt_json IS NULL")
    elif state == "finished":
        filters.append("receipt_json IS NOT NULL")
    clause = " WHERE " + " AND ".join(filters) if filters else ""
    parameters.append(limit + 1)
    with database(path, readonly=True) as connection:
        rows = connection.execute("SELECT * FROM delivery_attempts" + clause +
                                  " ORDER BY started_at DESC, id DESC LIMIT ?", parameters).fetchall()
        result = [_attempt_record(row) for row in rows[:limit]]
        next_cursor = None
        if len(rows) > limit:
            last = result[-1]
            raw = json.dumps([1, last["started_at"], last["id"]], separators=(",", ":"), ensure_ascii=True).encode("ascii")
            next_cursor = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
            decode_history_cursor(next_cursor)
        return {"attempts": result, "next_cursor": next_cursor}


def delivery_history(path, limit=20):
    return delivery_history_page(path, limit)["attempts"]


def _time_bound(value):
    if value is None:
        return None
    message = "Use a UTC timestamp in YYYY-MM-DDTHH:MM:SS[.ffffff]Z or +00:00 format"
    if not isinstance(value, str):
        raise JournalError(message)
    match = re.fullmatch(r"([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2})"
                         r"(?:\.([0-9]{1,6}))?(?:Z|\+00:00)", value)
    if match is None:
        raise JournalError(message)
    stamp, fraction = match.groups()
    if fraction is not None:
        stamp += "." + fraction.ljust(6, "0")
    try:
        # Use the same string format as the stored UTC start times for SQLite comparisons.
        return datetime.fromisoformat(stamp + "+00:00").isoformat()
    except ValueError:
        raise JournalError(message) from None


def _add_time_filters(filters, parameters, since, until):
    since = _time_bound(since)
    until = _time_bound(until)
    if since is not None and until is not None and since > until:
        raise JournalError("The start must be no later than the end")
    if since is not None:
        filters.append("started_at >= ?")
        parameters.append(since)
    if until is not None:
        filters.append("started_at < ?")
        parameters.append(until)


def delivery_summary(path, *, event_id=None, source=None, destination=None, since=None, until=None):
    """Count committed receipt presence with an optional half-open start-time window."""
    if event_id is not None and not valid_event_id(event_id):
        raise JournalError("Use an event ID of 1..200 printable header characters")
    filters = []
    parameters = []
    _add_time_filters(filters, parameters, since, until)
    if event_id is not None:
        filters.append("event_id = ?")
        parameters.append(event_id)
    if source is not None:
        filters.append("source_sha256 = ?")
        parameters.append(_source_fingerprint(source))
    if destination is not None:
        filters.append("destination_sha256 = ?")
        parameters.append(_destination_fingerprint(destination))
    clause = " WHERE " + " AND ".join(filters) if filters else ""
    with database(path, readonly=True) as connection:
        row = connection.execute("SELECT COUNT(*) AS total, COUNT(receipt_json) AS finished FROM delivery_attempts" + clause,
                                 parameters).fetchone()
        return {"total": row["total"], "finished": row["finished"], "unconfirmed": row["total"] - row["finished"]}
