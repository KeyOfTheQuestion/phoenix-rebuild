"""Actual HTTP, SQLite and process interruption checks for local attempt history."""
import concurrent.futures
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from phoenix import __main__ as cli
from phoenix import delivery_journal as journal
from test_delivery import BODY, TOKEN, DeliveryFixture


class JournalTests(DeliveryFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.directory = tempfile.TemporaryDirectory()
        self.path = Path(self.directory.name) / "attempts.sqlite3"

    def tearDown(self):
        super().tearDown()
        self.directory.cleanup()

    def test_J01_final_receipts_are_private_redacted_and_persistent(self):
        delivered = self.deliver(destination=self.destination + "/receive?secret=synthetic-query", journal=self.path)
        self.destination_state["status"] = 503
        rejected = self.deliver(journal=self.path)
        self.source_state["status"] = 401
        failed = self.deliver(journal=self.path)
        rows = journal.delivery_history(self.path)
        self.assertEqual([r["receipt"]["status"] for r in rows], ["source-error", "rejected", "delivered"])
        self.assertEqual({r["id"] for r in rows}, {r["journal_attempt_id"] for r in [delivered, rejected, failed]})
        self.assertTrue(all(r["journal_saved"] for r in [delivered, rejected, failed]))
        self.assertTrue(all(r["state"] == "finished" for r in rows))
        raw = self.path.read_bytes()
        for secret in [TOKEN, BODY, self.source, self.destination, "synthetic-query"]:
            self.assertNotIn(secret.encode(), raw)
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)

    def test_J02_unavailable_or_unrelated_journal_refuses_before_http(self):
        unrelated = self.path
        with contextlib.closing(sqlite3.connect(str(unrelated))) as connection, connection:
            connection.execute("CREATE TABLE user_work (value TEXT)")
            connection.execute("INSERT INTO user_work VALUES ('keep me')")
        original = unrelated.read_bytes()
        for path in [unrelated, Path(self.directory.name), Path(self.directory.name) / "absent" / "db"]:
            with self.subTest(path=str(path)), self.assertRaises(journal.JournalError):
                self.deliver(journal=path)
        self.assertEqual(unrelated.read_bytes(), original)
        self.assertEqual(self.source_state["requests"], [])
        self.assertEqual(self.destination_state["requests"], [])

    def test_J03_history_is_bounded_read_only_and_never_delivers(self):
        with self.assertRaises(journal.JournalError):
            journal.delivery_history(self.path)
        self.assertFalse(self.path.exists())
        first = self.deliver(journal=self.path)
        last = self.deliver(journal=self.path)
        before = self.path.read_bytes()
        self.assertEqual(journal.delivery_history(self.path, 1)[0]["id"], last["journal_attempt_id"])
        for limit in [0, 101, True, "1"]:
            with self.subTest(limit=limit), self.assertRaises(journal.JournalError):
                journal.delivery_history(self.path, limit)
        output = io.StringIO()
        with patch("sys.argv", ["phoenix", "delivery-history", "--journal", str(self.path), "--limit", "1"]), \
                contextlib.redirect_stdout(output):
            self.assertEqual(cli.main(), 0)
        self.assertEqual(json.loads(output.getvalue())["attempts"][0]["id"], last["journal_attempt_id"])
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(len(self.destination_state["requests"]), 2)
        self.assertNotEqual(first["journal_attempt_id"], last["journal_attempt_id"])

    def test_J04_killed_client_retains_unconfirmed_attempt_without_retry(self):
        self.destination_state["delay"] = 3
        process = subprocess.Popen([sys.executable, "-m", "phoenix", "deliver-event", "--source", self.source,
                                    "--event-id", "event-1", "--destination", self.destination,
                                    "--journal", str(self.path), "--timeout", "5"],
                                   cwd=Path(__file__).resolve().parents[1], env=dict(os.environ, PHOENIX_ADMIN_TOKEN=TOKEN),
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        try:
            deadline = time.monotonic() + 3
            while not self.destination_state["requests"] and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertEqual(len(self.destination_state["requests"]), 1)
            rows = journal.delivery_history(self.path)
            self.assertEqual((rows[0]["state"], rows[0]["receipt"]), ("unconfirmed", None))
            os.killpg(process.pid, signal.SIGKILL)
            process.wait(timeout=3)
            self.assertEqual(journal.delivery_history(self.path), rows)
            self.assertEqual(len(self.destination_state["requests"]), 1)
        finally:
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait(timeout=3)

    def test_J05_concurrent_clients_retain_distinct_attempts(self):
        # Initialize once, then exercise real competing SQLite transactions.
        self.deliver(journal=self.path)
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda _: self.deliver(journal=self.path), range(8)))
        self.assertEqual(len({r["journal_attempt_id"] for r in results}), 8)
        self.assertTrue(all(r["status"] == "delivered" and r["journal_saved"] for r in results))
        self.assertEqual(len(journal.delivery_history(self.path)), 9)
        self.assertEqual(len(self.destination_state["requests"]), 9)

    def test_J06_failed_final_commit_keeps_http_outcome_and_unconfirmed_row(self):
        locks = []
        def lock_after_post():
            connection = sqlite3.connect(str(self.path), check_same_thread=False)
            connection.execute("BEGIN IMMEDIATE")
            locks.append(connection)
        self.destination_state["on_post"] = lock_after_post
        output = io.StringIO()
        arguments = ["phoenix", "deliver-event", "--source", self.source, "--event-id", "event-1",
                     "--destination", self.destination, "--journal", str(self.path)]
        try:
            with patch("sys.argv", arguments), patch.dict(os.environ, PHOENIX_ADMIN_TOKEN=TOKEN), \
                    contextlib.redirect_stdout(output):
                self.assertEqual(cli.main(), 2)
            receipt = json.loads(output.getvalue())
            self.assertEqual((receipt["status"], receipt["http_status"], receipt["attempts"]), ("delivered", 202, 1))
            self.assertIs(receipt["journal_saved"], False)
            self.assertEqual(journal.delivery_history(self.path)[0]["state"], "unconfirmed")
            self.assertEqual(len(self.destination_state["requests"]), 1)
            self.assertNotIn(TOKEN, output.getvalue())
        finally:
            for connection in locks:
                connection.rollback()
                connection.close()

    def test_J07_simultaneous_first_use_publishes_only_initialized_database(self):
        barrier = threading.Barrier(8)
        def send(_):
            barrier.wait(timeout=3)
            return self.deliver(journal=self.path)
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(send, range(8)))
        self.assertTrue(all(r["journal_saved"] and r["status"] == "delivered" for r in results))
        self.assertEqual(len(journal.delivery_history(self.path)), 8)
        self.assertEqual(len(self.destination_state["requests"]), 8)
        self.assertEqual({p.name for p in self.path.parent.iterdir()}, {self.path.name})

    def test_J08_refusing_unrelated_hot_database_preserves_recovery_files(self):
        with contextlib.closing(sqlite3.connect(str(self.path))) as connection, connection:
            connection.execute("CREATE TABLE user_work (value BLOB)")
            connection.executemany("INSERT INTO user_work VALUES (zeroblob(4096))", [()] * 300)
        script = """import os, sqlite3, sys
connection = sqlite3.connect(sys.argv[1])
connection.execute('PRAGMA cache_size=10')
connection.execute('PRAGMA cache_spill=10')
connection.execute('BEGIN IMMEDIATE')
connection.execute('UPDATE user_work SET value=randomblob(4096)')
os._exit(0)
"""
        subprocess.run([sys.executable, "-c", script, str(self.path)], check=True)
        rollback = Path(str(self.path) + "-journal")
        self.assertTrue(rollback.is_file())
        self.assertNotEqual(rollback.read_bytes()[:8], b"\x00" * 8)
        before = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in self.path.parent.iterdir()}
        with self.assertRaises(journal.JournalError):
            self.deliver(journal=self.path)
        self.assertEqual({p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in self.path.parent.iterdir()}, before)
        self.assertEqual(self.source_state["requests"], [])
        self.assertEqual(self.destination_state["requests"], [])

    def test_J09_wal_history_refuses_without_creating_sidecars(self):
        self.deliver(journal=self.path)
        with contextlib.closing(sqlite3.connect(str(self.path))) as connection:
            self.assertEqual(connection.execute("PRAGMA journal_mode=WAL").fetchone()[0], "wal")
        before = {p.name: p.read_bytes() for p in self.path.parent.iterdir()}
        with self.assertRaises(journal.JournalError):
            journal.delivery_history(self.path)
        with self.assertRaises(journal.JournalError):
            self.deliver(journal=self.path)
        self.assertEqual({p.name: p.read_bytes() for p in self.path.parent.iterdir()}, before)
        self.assertEqual(len(self.destination_state["requests"]), 1)

    def test_J10_summary_counts_all_rows_and_receipt_presence_without_delivery_or_writes(self):
        journal.initialize(self.path)
        self.assertEqual(journal.delivery_summary(self.path), {"total": 0, "finished": 0, "unconfirmed": 0})
        metadata = {"started_at": "synthetic-start", "event_id": "synthetic-event",
                    "source_sha256": "0" * 64, "destination_sha256": "1" * 64, "worker_sha256": "2" * 64}
        identifiers = [journal.start_attempt(self.path, metadata) for _ in range(137)]
        for identifier, status in zip(identifiers, ("delivered", "rejected", "delivery-unknown")):
            journal.finish_attempt(self.path, identifier, {"status": status, "attempts": 1})
        # Legacy unindexed journals remain supported without implicit maintenance.
        with journal.database(self.path) as connection, connection:
            connection.execute("DROP INDEX delivery_attempts_history")
        before = {p.name: p.read_bytes() for p in self.path.parent.iterdir()}
        self.assertEqual(journal.delivery_summary(self.path), {"total": 137, "finished": 3, "unconfirmed": 134})
        self.assertEqual(len(journal.delivery_history(self.path)), 20)
        self.assertEqual({p.name: p.read_bytes() for p in self.path.parent.iterdir()}, before)
        self.assertEqual(self.source_state["requests"], [])
        self.assertEqual(self.destination_state["requests"], [])

    def test_J11_summary_refuses_missing_unrelated_and_wal_journals_without_changes(self):
        command = [sys.executable, "-m", "phoenix", "delivery-journal-summary", "--journal", str(self.path)]
        for fixture in ("missing", "raw-file", "unrelated-sqlite", "wal"):
            with self.subTest(fixture=fixture):
                if self.path.exists():
                    self.path.unlink()
                if fixture == "raw-file":
                    self.path.write_bytes(b"Synthetic private unrelated bytes")
                elif fixture == "unrelated-sqlite":
                    with contextlib.closing(sqlite3.connect(str(self.path))) as connection:
                        connection.execute("CREATE TABLE user_work (value TEXT)")
                elif fixture == "wal":
                    journal.initialize(self.path)
                    with journal.database(self.path) as connection:
                        connection.execute("PRAGMA journal_mode=WAL")
                before = {p.name: p.read_bytes() for p in self.path.parent.iterdir()}
                with self.assertRaises(journal.JournalError):
                    journal.delivery_summary(self.path)
                result = subprocess.run(command, cwd=Path(__file__).resolve().parents[1],
                                        capture_output=True, text=True, timeout=10)
                self.assertEqual(result.returncode, 2)
                self.assertEqual(result.stdout, "")
                self.assertNotIn(str(self.path), result.stderr)
                self.assertNotIn("Synthetic private", result.stderr)
                self.assertEqual({p.name: p.read_bytes() for p in self.path.parent.iterdir()}, before)
        self.assertEqual(self.source_state["requests"], [])
        self.assertEqual(self.destination_state["requests"], [])

    def test_J12_summary_and_cli_observe_committed_counts_while_writer_is_pending(self):
        metadata = {"started_at": "synthetic-start", "event_id": "synthetic-event",
                    "source_sha256": "0" * 64, "destination_sha256": "1" * 64, "worker_sha256": "2" * 64}
        identifier = journal.start_attempt(self.path, metadata)
        journal.start_attempt(self.path, metadata)
        journal.finish_attempt(self.path, identifier, {"status": "delivery-unknown", "attempts": 1})
        before = {p.name: p.read_bytes() for p in self.path.parent.iterdir()}
        with journal.database(self.path) as writer:
            writer.execute("BEGIN IMMEDIATE")
            writer.execute("UPDATE delivery_attempts SET receipt_json = NULL")
            writer.execute("INSERT INTO delivery_attempts SELECT ?, started_at, event_id, source_sha256, "
                           "destination_sha256, worker_sha256, receipt_json FROM delivery_attempts LIMIT 1", ("a" * 32,))
            try:
                self.assertEqual(journal.delivery_summary(self.path), {"total": 2, "finished": 1, "unconfirmed": 1})
                result = subprocess.run([sys.executable, "-m", "phoenix", "delivery-journal-summary", "--journal", str(self.path)],
                                        cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, timeout=10)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(json.loads(result.stdout), {"kind": "local-delivery-journal-summary",
                                                            "total": 2, "finished": 1, "unconfirmed": 1})
                self.assertNotIn(str(self.path), result.stdout + result.stderr)
            finally:
                writer.rollback()
        self.assertEqual({p.name: p.read_bytes() for p in self.path.parent.iterdir()}, before)
        self.assertEqual(self.source_state["requests"], [])
        self.assertEqual(self.destination_state["requests"], [])

    def test_J13_summary_event_filter_counts_sparse_and_large_cohorts_with_literal_ids(self):
        metadata = {"started_at": "synthetic-start", "event_id": "other-event",
                    "source_sha256": "0" * 64, "destination_sha256": "1" * 64, "worker_sha256": "2" * 64}
        identifiers = [journal.start_attempt(self.path, metadata) for _ in range(137)]
        target = "synthetic' OR 1=1 --"
        oldest = sorted(identifiers)[:3]
        with journal.database(self.path) as connection, connection:
            connection.executemany("UPDATE delivery_attempts SET event_id = ? WHERE id = ?",
                                   [(target, identifier) for identifier in oldest])
        journal.finish_attempt(self.path, oldest[0], {"status": "delivery-unknown", "attempts": 1})
        self.assertTrue(all(row["event_id"] != target for row in journal.delivery_history(self.path, 100)))
        before = {p.name: p.read_bytes() for p in self.path.parent.iterdir()}
        self.assertEqual(journal.delivery_summary(self.path, event_id=target), {"total": 3, "finished": 1, "unconfirmed": 2})
        self.assertEqual(journal.delivery_summary(self.path, event_id="other-event"), {"total": 134, "finished": 0, "unconfirmed": 134})
        self.assertEqual(journal.delivery_summary(self.path, event_id="absent-event"), {"total": 0, "finished": 0, "unconfirmed": 0})
        self.assertEqual(journal.delivery_summary(self.path), {"total": 137, "finished": 1, "unconfirmed": 136})
        result = subprocess.run([sys.executable, "-m", "phoenix", "delivery-journal-summary", "--journal", str(self.path),
                                 "--event-id", target], cwd=Path(__file__).resolve().parents[1],
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {"kind": "local-delivery-journal-summary", "total": 3,
                                                    "finished": 1, "unconfirmed": 2})
        self.assertNotIn(target, result.stdout + result.stderr)
        self.assertNotIn(str(self.path), result.stdout + result.stderr)
        self.assertEqual({p.name: p.read_bytes() for p in self.path.parent.iterdir()}, before)
        self.assertEqual(self.source_state["requests"], [])
        self.assertEqual(self.destination_state["requests"], [])

    def test_J14_summary_event_validation_precedes_database_and_does_not_echo_inputs(self):
        with patch.object(journal, "database", side_effect=AssertionError("Database must not open")):
            for event_id in ("", "x" * 201, 1, True, "synthetic-private\r\nevent"):
                with self.subTest(event_id=event_id):
                    with self.assertRaises(journal.JournalError) as caught:
                        journal.delivery_summary(self.path, event_id=event_id)
                    self.assertNotIn("synthetic-private", str(caught.exception))
        result = subprocess.run([sys.executable, "-m", "phoenix", "delivery-journal-summary", "--journal", str(self.path),
                                 "--event-id", "synthetic-private\r\nevent"], cwd=Path(__file__).resolve().parents[1],
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, "")
        self.assertNotIn("synthetic-private", result.stderr)
        self.assertNotIn(str(self.path), result.stderr)
        self.assertFalse(self.path.exists())
        self.assertEqual(self.source_state["requests"], [])
        self.assertEqual(self.destination_state["requests"], [])

    def test_J15_summary_source_distinguishes_the_same_event_across_exact_origins(self):
        metadata = {"started_at": "synthetic-start", "event_id": "shared",
                    "destination_sha256": "1" * 64, "worker_sha256": "2" * 64}
        origin = "http://127.0.0.1:8787"
        for source, event_id, finished in ((origin, "shared", True), (origin, "shared", False),
                                          (origin, "other", True), (origin + "/", "shared", False),
                                          ("http://127.0.0.1:8788", "shared", True)):
            identifier = journal.start_attempt(self.path, dict(
                metadata, event_id=event_id, source_sha256=hashlib.sha256(source.encode("ascii")).hexdigest()))
            if finished:
                journal.finish_attempt(self.path, identifier, {"status": "delivery-unknown", "attempts": 1})
        before = {p.name: p.read_bytes() for p in self.path.parent.iterdir()}
        self.assertEqual(journal.delivery_summary(self.path, source=origin), {"total": 3, "finished": 2, "unconfirmed": 1})
        expected = {"total": 2, "finished": 1, "unconfirmed": 1}
        self.assertEqual(journal.delivery_summary(self.path, event_id="shared", source=origin), expected)
        self.assertEqual(journal.delivery_summary(self.path, event_id="shared", source=origin + "/"),
                         {"total": 1, "finished": 0, "unconfirmed": 1})
        self.assertEqual(journal.delivery_summary(self.path, source="http://127.0.0.1:8789"),
                         {"total": 0, "finished": 0, "unconfirmed": 0})
        command = [sys.executable, "-m", "phoenix", "delivery-journal-summary",
                   "--journal", str(self.path), "--event-id", "shared", "--source"]
        result = subprocess.run(command + [origin], cwd=Path(__file__).resolve().parents[1],
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {"kind": "local-delivery-journal-summary", **expected})
        self.assertNotIn(origin, result.stdout + result.stderr)
        invalid = "http://127.0.0.1:synthetic-private/"
        result = subprocess.run(command + [invalid], cwd=Path(__file__).resolve().parents[1],
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, "")
        self.assertNotIn("synthetic-private", result.stderr)
        self.assertNotIn(str(self.path), result.stderr)
        self.assertEqual({p.name: p.read_bytes() for p in self.path.parent.iterdir()}, before)
        self.assertEqual(self.source_state["requests"], [])
        self.assertEqual(self.destination_state["requests"], [])

    def test_J16_summary_source_validation_precedes_database_access(self):
        with patch.object(journal, "database", side_effect=AssertionError("Database must not open")):
            for invalid in ("", 1, True, "http://localhost:8787", "https://127.0.0.1:8787",
                            "http://127.0.0.1:8787/path", "http://127.0.0.1:8787/?key=value",
                            "http://127.0.0.1:8787/#fragment", "http://127.0.0.1:synthetic-private/"):
                with self.subTest(source=invalid), self.assertRaisesRegex(journal.JournalError, "source"):
                    journal.delivery_summary(self.path, source=invalid)
        self.assertFalse(self.path.exists())

    def test_J17_summary_destination_intersects_event_and_source(self):
        origin = self.source
        receiver = self.destination + "/receive?key=synthetic"
        metadata = {"started_at": "synthetic-start", "worker_sha256": "2" * 64}
        rows = (
            (receiver, origin, "shared", "rejected"),
            (receiver, origin, "shared", None),
            (receiver, origin, "other", "delivery-unknown"),
            (receiver, origin + "/", "shared", None),
            (receiver + "-other", origin, "shared", "delivered"),
            (self.destination + "/other?key=synthetic", origin, "shared", "delivered"),
        )
        for destination, source, event_id, status in rows:
            identifier = journal.start_attempt(self.path, dict(
                metadata, event_id=event_id,
                destination_sha256=hashlib.sha256(destination.encode("ascii")).hexdigest(),
                source_sha256=hashlib.sha256(source.encode("ascii")).hexdigest()))
            if status is not None:
                journal.finish_attempt(self.path, identifier, {"status": status, "attempts": 1})
        before = {p.name: p.read_bytes() for p in self.path.parent.iterdir()}
        self.assertEqual(journal.delivery_summary(self.path, destination=receiver),
                         {"total": 4, "finished": 2, "unconfirmed": 2})
        expected = {"total": 2, "finished": 1, "unconfirmed": 1}
        self.assertEqual(journal.delivery_summary(self.path, destination=receiver,
                                                  event_id="shared", source=origin), expected)
        self.assertEqual(journal.delivery_summary(self.path, destination=self.destination),
                         {"total": 0, "finished": 0, "unconfirmed": 0})
        command = [sys.executable, "-m", "phoenix", "delivery-journal-summary",
                   "--journal", str(self.path), "--event-id", "shared",
                   "--source", origin, "--destination", receiver]
        result = subprocess.run(command, cwd=Path(__file__).resolve().parents[1],
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {"kind": "local-delivery-journal-summary", **expected})
        self.assertNotIn(receiver, result.stdout + result.stderr)
        self.assertEqual({p.name: p.read_bytes() for p in self.path.parent.iterdir()}, before)
        self.assertEqual(self.source_state["requests"], [])
        self.assertEqual(self.destination_state["requests"], [])

    def test_J18_summary_destination_validation_precedes_database_access(self):
        private = "http://127.0.0.1:8787/#synthetic-private"
        with patch.object(journal, "database", side_effect=AssertionError("Database must not open")):
            for invalid in ("", 1, True, "http://localhost:8787", "https://127.0.0.1:8787", private):
                with self.subTest(destination=invalid), self.assertRaisesRegex(journal.JournalError, "destination"):
                    journal.delivery_summary(self.path, destination=invalid)
        result = subprocess.run([sys.executable, "-m", "phoenix", "delivery-journal-summary",
                                 "--journal", str(self.path), "--destination", private],
                                cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, "")
        self.assertIn("destination URL", result.stderr)
        self.assertNotIn(private, result.stderr)
        self.assertNotIn(str(self.path), result.stderr)
        self.assertFalse(self.path.exists())

    def test_J19_summary_timestamp_window_includes_start_and_excludes_end(self):
        metadata = {"event_id": "shared", "source_sha256": "0" * 64,
                    "destination_sha256": "1" * 64, "worker_sha256": "2" * 64}
        rows = (
            ("2026-12-10T23:59:59.999999+00:00", "shared", True),
            ("2026-12-11T00:00:00+00:00", "shared", True),
            ("2026-12-11T00:00:00.099999+00:00", "shared", False),
            ("2026-12-11T00:00:00.099999+00:00", "other", False),
            ("2026-12-11T00:00:00.100000+00:00", "shared", True),
        )
        for started_at, event_id, finished in rows:
            identifier = journal.start_attempt(self.path, dict(metadata, started_at=started_at, event_id=event_id))
            if finished:
                journal.finish_attempt(self.path, identifier, {"status": "rejected", "attempts": 1})
        before = {p.name: p.read_bytes() for p in self.path.parent.iterdir()}
        since = "2026-12-11T00:00:00.000Z"
        until = "2026-12-11T00:00:00.1+00:00"
        expected = {"total": 2, "finished": 1, "unconfirmed": 1}
        self.assertEqual(journal.delivery_summary(self.path, since=since, until=until, event_id="shared"), expected)
        self.assertEqual(journal.delivery_summary(self.path, since=since), {"total": 4, "finished": 2, "unconfirmed": 2})
        self.assertEqual(journal.delivery_summary(self.path, until=until), {"total": 4, "finished": 2, "unconfirmed": 2})
        self.assertEqual(journal.delivery_summary(self.path, since=since, until="2026-12-11T00:00:00+00:00"),
                         {"total": 0, "finished": 0, "unconfirmed": 0})
        result = subprocess.run([sys.executable, "-m", "phoenix", "delivery-journal-summary", "--journal", str(self.path),
                                 "--since", since, "--until", until, "--event-id", "shared"],
                                cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {"kind": "local-delivery-journal-summary", **expected})
        self.assertEqual({p.name: p.read_bytes() for p in self.path.parent.iterdir()}, before)
        self.assertEqual(self.source_state["requests"], [])
        self.assertEqual(self.destination_state["requests"], [])

    def test_J20_summary_timestamp_validation_precedes_database_access(self):
        with patch.object(journal, "database", side_effect=AssertionError("Database must not open")):
            for invalid in (True, 1, "", "2026-12-11", "2026-12-11T00:00:00",
                            "2026-12-11T00:00:00+08:00", "2026-12-11T00:00:00.1234567Z",
                            "2026-02-30T00:00:00Z", "2026-12-11T00:00:60Z"):
                with self.subTest(bound=invalid), self.assertRaisesRegex(journal.JournalError, "UTC"):
                    journal.delivery_summary(self.path, since=invalid)
            with self.assertRaisesRegex(journal.JournalError, "later"):
                journal.delivery_summary(self.path, since="2026-12-11T00:00:00.000001Z",
                                         until="2026-12-11T00:00:00Z")
        private = "synthetic-private-filter"
        result = subprocess.run([sys.executable, "-m", "phoenix", "delivery-journal-summary", "--journal", str(self.path),
                                 "--until", private], cwd=Path(__file__).resolve().parents[1],
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, "")
        self.assertIn("UTC", result.stderr)
        self.assertNotIn(private, result.stderr)
        self.assertNotIn(str(self.path), result.stderr)
        self.assertFalse(self.path.exists())
