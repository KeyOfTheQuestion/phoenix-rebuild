"""Independent HTTP receivers exercise the single-attempt delivery client."""
import contextlib
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from phoenix import __main__ as cli
from phoenix.delivery import DeliveryError, MAX_EVENT_JSON, deliver_event
from phoenix.records import ROOT
from phoenix.verify import Subject


TOKEN = "synthetic-source-admin"
BODY = " \n投递原文 🔥\n"


def event():
    return {"id": "event-1", "body": BODY, "body_sha256": hashlib.sha256(BODY.encode()).hexdigest(),
            "headers": {"content-type": "text/plain; charset=utf-8", "x-webhook-id": "delivery-key",
                        "x-event-type": "delivery.fixture"}}


class FixtureServer(ThreadingHTTPServer):
    request_queue_size = 32
    daemon_threads = True


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        state = self.server.state
        state["requests"].append({"method": "GET", "headers": dict(self.headers), "path": self.path})
        if state.get("on_get"):
            state["on_get"]()
        status = state["status"]
        if self.server.source and self.headers.get("Authorization") != "Bearer " + TOKEN:
            status = 401
        raw = json.dumps(state["event"], ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        if state["location"]:
            self.send_header("Location", state["location"])
        self.end_headers()
        try:
            if state["trickle"]:
                for byte in raw:
                    self.wfile.write(bytes([byte]))
                    self.wfile.flush()
                    time.sleep(0.05)
            else:
                self.wfile.write(raw)
        except OSError:
            pass

    def do_POST(self):
        state = self.server.state
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        state["requests"].append({"method": "POST", "headers": dict(self.headers), "path": self.path, "body": body})
        if state.get("on_post"):
            state["on_post"]()
        time.sleep(state["delay"])
        try:
            self.send_response(state["status"])
            self.send_header("Content-Length", str(len(state["response"])))
            if state["location"]:
                self.send_header("Location", state["location"])
            self.end_headers()
            self.wfile.write(state["response"])
        except OSError:
            pass


class DeliveryFixture:
    backend = ROOT / "examples/reference/server.py"

    def setUp(self):
        self.servers = []
        self.source, self.source_state = self.server(True)
        self.destination, self.destination_state = self.server(False)

    def server(self, source):
        state = {"requests": [], "event": event(), "status": 200 if source else 202,
                 "response": b"accepted", "location": "", "delay": 0, "trickle": False}
        server = FixtureServer(("127.0.0.1", 0), Handler)
        server.state = state
        server.source = source
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        self.servers.append((server, thread))
        return "http://127.0.0.1:%s" % server.server_port, state

    def tearDown(self):
        for server, thread in self.servers:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def deliver(self, **kwargs):
        parameters = {"source": self.source, "event_id": "event-1", "destination": self.destination + "/receive",
                      "admin_token": TOKEN, "timeout": 3}
        parameters.update(kwargs)
        return deliver_event(**parameters)


class DeliveryTests(DeliveryFixture, unittest.TestCase):
    def test_D01_delivers_the_actual_inbox_body_and_selected_headers(self):
        with tempfile.TemporaryDirectory() as temporary:
            subject = Subject(self.backend, temporary)
            try:
                subject.start()
                status, inbox, _ = subject.request("POST", "/api/inboxes", {"name": "Synthetic delivery inbox"})
                self.assertEqual(status, 201)
                headers = {"Content-Type": "text/plain; charset=utf-8", "X-Webhook-Id": "delivery-key",
                           "X-Event-Type": "delivery.fixture", "Cookie": "synthetic-private-cookie"}
                status, received, _ = subject.request("POST", "/hooks/%s/%s" % (inbox["id"], inbox["token"]),
                                                     BODY, headers, admin=False)
                self.assertEqual(status, 201)
                identifier = received["id"]
                before = subject.request("GET", "/api/events/" + identifier)[1]
                preview = self.deliver(source="http://127.0.0.1:%s" % subject.port, event_id=identifier,
                                       admin_token=subject.token, destination=self.destination + "/receive?fixture=1",
                                       expected_body_sha256=hashlib.sha256(BODY.encode("utf-8")).hexdigest(),
                                       dry_run=True)
                self.assertEqual((preview["status"], preview["attempts"], preview["http_status"]), ("ready", 0, None))
                self.assertTrue(preview["dry_run"])
                self.assertEqual(self.destination_state["requests"], [])
                report = self.deliver(source="http://127.0.0.1:%s" % subject.port, event_id=identifier,
                                      admin_token=subject.token, destination=self.destination + "/receive?fixture=1")
                self.assertEqual((report["status"], report["http_status"], report["attempts"]), ("delivered", 202, 1))
                self.assertEqual(report["body_sha256"], hashlib.sha256(BODY.encode()).hexdigest())
                self.assertEqual(report["request_bytes"], len(BODY.encode()))
                self.assertEqual(len(self.destination_state["requests"]), 1)
                request = self.destination_state["requests"][0]
                self.assertEqual(request["method"], "POST")
                self.assertEqual(request["path"], "/receive?fixture=1")
                self.assertEqual(request["body"], BODY.encode())
                captured = {key.lower(): value for key, value in request["headers"].items()}
                self.assertEqual(captured["x-webhook-id"], "delivery-key")
                self.assertEqual(captured["x-event-type"], "delivery.fixture")
                self.assertEqual(captured["content-type"], headers["Content-Type"])
                self.assertEqual(captured["x-phoenix-event-id"], identifier)
                self.assertNotIn("authorization", captured)
                self.assertNotIn("cookie", captured)
                self.assertNotIn(subject.token, json.dumps(report))
                self.assertEqual(subject.request("GET", "/api/events/" + identifier)[1], before)
                policy = Path(temporary) / "destination-policy.json"
                raw_policy = json.dumps({"schema_version": 1, "destinations": [self.destination + "/approved"]}).encode()
                policy.write_bytes(raw_policy)
                expected = hashlib.sha256(BODY.encode("utf-8")).hexdigest()
                approved = self.deliver(source="http://127.0.0.1:%s" % subject.port, event_id=identifier,
                                        admin_token=subject.token, destination=self.destination + "/approved", policy=policy,
                                        journal=Path(temporary) / "attempts.sqlite3", expected_body_sha256=expected)
                self.assertEqual(approved["status"], "delivered")
                self.assertEqual(approved["destination_policy_sha256"], hashlib.sha256(raw_policy).hexdigest())
                self.assertEqual(self.destination_state["requests"][-1]["body"], BODY.encode())
                from phoenix.delivery_journal import delivery_attempt, delivery_history_page, delivery_summary
                page = delivery_history_page(Path(temporary) / "attempts.sqlite3", 1,
                                             state="finished", event_id=identifier, destination=self.destination + "/approved",
                                             source="http://127.0.0.1:%s" % subject.port)
                self.assertEqual(delivery_attempt(Path(temporary) / "attempts.sqlite3", approved["journal_attempt_id"]),
                                 page["attempts"][0])
                self.assertEqual(page["attempts"][0]["event_id"], identifier)
                self.assertEqual(page["attempts"][0]["receipt"]["destination_policy_sha256"], approved["destination_policy_sha256"])
                self.assertEqual(page["attempts"][0]["receipt"]["expected_body_sha256"], expected)
                self.assertIsNone(page["next_cursor"])
                started_at = page["attempts"][0]["started_at"]
                self.assertEqual(delivery_history_page(Path(temporary) / "attempts.sqlite3", since=started_at), page)
                self.assertEqual(delivery_summary(Path(temporary) / "attempts.sqlite3"),
                                 {"total": 1, "finished": 1, "unconfirmed": 0})
                self.assertEqual(delivery_summary(Path(temporary) / "attempts.sqlite3", event_id=identifier),
                                 {"total": 1, "finished": 1, "unconfirmed": 0})
                self.assertEqual(delivery_summary(Path(temporary) / "attempts.sqlite3", event_id=identifier,
                                                  source="http://127.0.0.1:%s" % subject.port,
                                                  destination=self.destination + "/approved",
                                                  since=started_at),
                                 {"total": 1, "finished": 1, "unconfirmed": 0})
                missing = "synthetic-nonmatching" if identifier != "synthetic-nonmatching" else "another-nonmatching"
                self.assertEqual(delivery_summary(Path(temporary) / "attempts.sqlite3", event_id=missing),
                                 {"total": 0, "finished": 0, "unconfirmed": 0})
                absent = delivery_history_page(Path(temporary) / "attempts.sqlite3", 1,
                                               source="http://127.0.0.1:%s/" % subject.port)
                self.assertEqual(absent, {"attempts": [], "next_cursor": None})
            finally:
                subject.stop()

    def test_D02_redirects_are_reported_without_following_them(self):
        self.destination_state.update(status=302, location=self.destination + "/second")
        report = self.deliver()
        self.assertEqual((report["status"], report["http_status"]), ("rejected", 302))
        self.assertEqual(len(self.destination_state["requests"]), 1)
        self.destination_state["requests"].clear()
        self.source_state.update(status=302, location=self.destination + "/credential-target")
        report = self.deliver()
        self.assertEqual((report["status"], report["attempts"]), ("source-error", 0))
        self.assertEqual(self.destination_state["requests"], [])

    def test_D03_receiver_failure_is_one_attempt(self):
        self.destination_state["status"] = 503
        report = self.deliver()
        self.assertEqual((report["status"], report["http_status"], report["attempts"]), ("rejected", 503, 1))
        self.assertEqual(len(self.destination_state["requests"]), 1)

    def test_D04_invalid_source_events_never_start_delivery(self):
        bad_events = [dict(event(), id="different"), dict(event(), body_sha256="0" * 64),
                      dict(event(), body=42), dict(event(), extra="x" * MAX_EVENT_JSON),
                      dict(event(), body="a" * 65537, body_sha256=hashlib.sha256(b"a" * 65537).hexdigest()),
                      dict(event(), headers={"x-event-type": "bad\r\nAuthorization: injected"})]
        for value in bad_events:
            with self.subTest(fields=tuple(value)):
                self.source_state["event"] = value
                report = self.deliver()
                self.assertEqual((report["status"], report["attempts"]), ("source-error", 0))
        self.assertEqual(self.destination_state["requests"], [])
        self.assertEqual(self.deliver(admin_token="incorrect")["attempts"], 0)

    def test_D05_invalid_addresses_credentials_and_deadlines_refuse_before_network(self):
        for destination in ("http://localhost:80/", "http://127.1:80/", "https://127.0.0.1:80/",
                            "http://127.0.0.1:80@other/", "http://127.0.0.1:80/#fragment", "file:///tmp/unused",
                            self.destination + "/bad\r\nheader"):
            with self.subTest(destination=destination), self.assertRaises(DeliveryError):
                self.deliver(destination=destination)
        for timeout in (0, True, float("nan"), float("inf"), 11):
            with self.subTest(timeout=timeout), self.assertRaises(DeliveryError):
                self.deliver(timeout=timeout)
        with self.assertRaises(DeliveryError):
            self.deliver(source=self.source + "/api")
        with self.assertRaises(DeliveryError):
            self.deliver(admin_token="bad\r\ncredential")
        self.assertEqual(self.source_state["requests"], [])
        self.assertEqual(self.destination_state["requests"], [])

    def test_D06_source_credentials_and_unselected_headers_are_not_forwarded(self):
        self.source_state["event"]["headers"].update(
            authorization="Bearer synthetic-event-secret", cookie="synthetic-cookie", host="source.invalid",
            connection="keep-alive", **{"content-length": "999", "transfer-encoding": "chunked"})
        report = self.deliver()
        self.assertEqual(report["status"], "delivered")
        request = self.destination_state["requests"][0]
        headers = {key.lower(): value for key, value in request["headers"].items()}
        self.assertNotIn("authorization", headers)
        self.assertNotIn("cookie", headers)
        self.assertNotIn("transfer-encoding", headers)
        self.assertNotEqual(headers["host"], "source.invalid")
        self.assertEqual(headers["content-length"], str(len(BODY.encode())))
        self.assertEqual(self.source_state["requests"][0]["headers"]["Authorization"], "Bearer " + TOKEN)

    def test_D07_deadline_after_post_keeps_the_outcome_unknown(self):
        self.destination_state["delay"] = 3
        started = time.monotonic()
        report = self.deliver(timeout=0.8)
        self.assertLess(time.monotonic() - started, 1.8)
        self.assertEqual((report["status"], report["attempts"], report["http_status"]), ("delivery-unknown", 1, None))
        self.assertEqual(len(self.destination_state["requests"]), 1)

    def test_D08_slow_drip_source_is_bounded_by_the_overall_deadline(self):
        self.source_state["trickle"] = True
        started = time.monotonic()
        report = self.deliver(timeout=0.4)
        self.assertLess(time.monotonic() - started, 1.4)
        self.assertEqual((report["status"], report["attempts"]), ("source-error", 0))
        self.assertEqual(self.destination_state["requests"], [])

    def test_D09_receiver_response_capture_is_capped(self):
        self.destination_state["response"] = b"receiver-private-content" * 1000
        report = self.deliver()
        self.assertEqual(report["status"], "delivered")
        self.assertEqual(report["response_bytes_observed"], 8193)
        self.assertTrue(report["response_truncated"])
        self.assertNotIn("receiver-private-content", json.dumps(report))

    def test_D10_cli_uses_the_token_environment_and_truthful_exit_codes(self):
        def run(destination):
            output, errors = io.StringIO(), io.StringIO()
            arguments = ["phoenix", "deliver-event", "--source", self.source, "--event-id", "event-1",
                         "--destination", destination]
            with patch.object(os, "environ", dict(os.environ, PHOENIX_ADMIN_TOKEN=TOKEN)), \
                    patch("sys.argv", arguments), contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
                code = cli.main()
            self.assertNotIn(TOKEN, output.getvalue() + errors.getvalue())
            return code
        self.assertEqual(run(self.destination), 0)
        self.destination_state["status"] = 503
        self.assertEqual(run(self.destination), 1)
        self.assertEqual(run("http://example.invalid/"), 2)

    def test_D11_empty_and_maximum_utf8_bodies_arrive_exactly(self):
        for body in ("", "\x00" * 65536):
            with self.subTest(bytes=len(body.encode())):
                self.source_state["event"] = dict(event(), body=body, body_sha256=hashlib.sha256(body.encode()).hexdigest())
                report = self.deliver()
                self.assertEqual(report["status"], "delivered")
                self.assertEqual(report["request_bytes"], len(body.encode()))
                self.assertEqual(self.destination_state["requests"][-1]["body"], body.encode())

    def test_D12_inconsistent_or_partial_worker_messages_keep_receipts_truthful(self):
        messages = [
            (b'{"result":{"status":"delivered","attempts":0,"http_status":200}}\n', 0),
            (b'{"phase":"post-started"}\n{"result":{"status":"delivered","attempts":1,"http_status":503}}\n', 1),
            (b'{"phase":"post-started"}\n{"res', 1),
        ]
        for output, attempts in messages:
            with self.subTest(output=output), patch("phoenix.delivery.subprocess.Popen") as start:
                process = start.return_value
                process.returncode = 0
                process.communicate.return_value = (output, b"")
                report = self.deliver()
                self.assertEqual(report["attempts"], attempts)
                self.assertEqual(report["status"], "delivery-unknown" if attempts else "source-error")
                self.assertIsNone(report["http_status"])

        expected = hashlib.sha256(BODY.encode("utf-8")).hexdigest()
        for observed in (None, "0" * 64):
            result = {"status": "delivered", "attempts": 1, "http_status": 202}
            if observed is not None:
                result["body_sha256"] = observed
            output = b'{"phase":"post-started"}\n' + json.dumps({"result": result}).encode("utf-8")
            with self.subTest(observed=observed), patch("phoenix.delivery.subprocess.Popen") as start:
                process = start.return_value
                process.returncode = 0
                process.communicate.return_value = (output, b"")
                report = self.deliver(expected_body_sha256=expected)
                self.assertEqual((report["status"], report["attempts"], report["http_status"]),
                                 ("delivery-unknown", 1, None))
                self.assertEqual(report["error"], "worker-result-unavailable")
                self.assertEqual(report["expected_body_sha256"], expected)
                self.assertNotIn("body_sha256", report)


    def test_D13_pinned_digest_blocks_a_self_consistent_source_change(self):
        from phoenix.delivery_journal import delivery_attempt

        changed = "replacement payload"
        observed = hashlib.sha256(changed.encode("utf-8")).hexdigest()
        expected = hashlib.sha256(BODY.encode("utf-8")).hexdigest()
        self.source_state["event"].update(body=changed, body_sha256=observed)
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "attempts.sqlite3"
            argv = ["phoenix", "deliver-event", "--source", self.source, "--event-id", "event-1",
                    "--destination", self.destination, "--journal", str(path), "--expect-body-sha256", expected]
            output = io.StringIO()
            with patch.dict(os.environ, PHOENIX_ADMIN_TOKEN=TOKEN), patch("sys.argv", argv), \
                    contextlib.redirect_stdout(output):
                self.assertEqual(cli.main(), 2)
            receipt = json.loads(output.getvalue())
            self.assertEqual((receipt["status"], receipt["attempts"], receipt["http_status"]),
                             ("source-error", 0, None))
            self.assertEqual(receipt["error"], "source-body-digest-mismatch")
            self.assertEqual(receipt["body_sha256"], observed)
            self.assertEqual(receipt["expected_body_sha256"], expected)
            self.assertNotIn(changed, output.getvalue())
            self.assertTrue(receipt["journal_saved"])
            saved = delivery_attempt(path, receipt["journal_attempt_id"])
            self.assertEqual(saved["state"], "finished")
            self.assertEqual(saved["receipt"]["error"], receipt["error"])
            self.assertEqual(saved["receipt"]["attempts"], 0)
            self.assertEqual(saved["receipt"]["expected_body_sha256"], expected)
            self.assertEqual(saved["receipt"]["body_sha256"], observed)
        self.assertEqual(len(self.source_state["requests"]), 1)
        self.assertEqual(self.destination_state["requests"], [])

    def test_D14_invalid_expected_digest_refuses_before_io(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "attempts.sqlite3"
            for digest in ("", "0" * 63, "A" * 64, "g" * 64, True, "0" * 64 + "\n"):
                with self.subTest(digest=digest), self.assertRaisesRegex(DeliveryError, "expected body SHA-256"):
                    self.deliver(journal=path, expected_body_sha256=digest)
            self.assertFalse(path.exists())
        self.assertEqual(self.source_state["requests"], [])
        self.assertEqual(self.destination_state["requests"], [])


    def test_D15_cli_dry_run_checks_source_and_policy_without_posting(self):
        expected = hashlib.sha256(BODY.encode("utf-8")).hexdigest()
        destination = self.destination + "/receive"
        with tempfile.TemporaryDirectory() as temporary:
            policy = Path(temporary) / "policy.json"
            journal = Path(temporary) / "attempts.sqlite3"
            policy.write_text(json.dumps({"schema_version": 1, "destinations": [destination]}))
            argv = ["phoenix", "deliver-event", "--source", self.source, "--event-id", "event-1",
                    "--destination", destination, "--dry-run", "--destination-policy", str(policy)]

            def run(extra):
                output, errors = io.StringIO(), io.StringIO()
                with patch.dict(os.environ, PHOENIX_ADMIN_TOKEN=TOKEN), patch("sys.argv", argv + extra), \
                        contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
                    code = cli.main()
                self.assertNotIn(TOKEN, output.getvalue() + errors.getvalue())
                return code, output.getvalue(), errors.getvalue()

            code, output, _ = run(["--expect-body-sha256", expected])
            self.assertEqual(code, 0)
            report = json.loads(output)
            self.assertEqual((report["status"], report["attempts"], report["http_status"]), ("ready", 0, None))
            self.assertTrue(report["dry_run"])
            self.assertEqual(report["body_sha256"], expected)
            self.assertEqual(report["request_bytes"], len(BODY.encode("utf-8")))
            self.assertEqual(report["destination_policy_sha256"], hashlib.sha256(policy.read_bytes()).hexdigest())
            self.assertNotIn("journal_attempt_id", report)

            code, output, _ = run(["--expect-body-sha256", "0" * 64])
            self.assertEqual(code, 2)
            self.assertEqual(json.loads(output)["error"], "source-body-digest-mismatch")
            self.assertEqual(run(["--journal", str(journal)])[0], 2)
            self.assertFalse(journal.exists())
            policy.write_text(json.dumps({"schema_version": 1, "destinations": [self.destination + "/other"]}))
            self.assertEqual(run([])[0], 2)
        self.assertEqual(len(self.source_state["requests"]), 2)
        self.assertEqual(self.destination_state["requests"], [])

    def test_D16_dry_run_worker_completion_cannot_claim_delivery_or_skip_body_checks(self):
        observed = hashlib.sha256(BODY.encode("utf-8")).hexdigest()
        cases = [
            (True, [], {"status": "ready", "attempts": 0, "http_status": None}, "source-error"),
            (True, [], {"status": "ready", "attempts": 0, "http_status": None,
                        "body_sha256": "0" * 64, "request_bytes": 1}, "source-error"),
            (True, [{"phase": "post-started"}], {"status": "delivered", "attempts": 1, "http_status": 202,
                                                "body_sha256": observed}, "delivery-unknown"),
            (False, [], {"status": "ready", "attempts": 0, "http_status": None,
                         "body_sha256": observed, "request_bytes": 1}, "source-error"),
        ]
        for dry_run, markers, result, status in cases:
            output = "\n".join(json.dumps(message) for message in [*markers, {"result": result}])
            with self.subTest(dry_run=dry_run, markers=markers, result=result), \
                    patch("phoenix.delivery.subprocess.Popen") as start:
                process = start.return_value
                process.returncode = 0
                process.communicate.return_value = (output.encode("utf-8"), b"")
                report = self.deliver(dry_run=dry_run, expected_body_sha256=observed)
                payload = json.loads(process.communicate.call_args.args[0])
                if dry_run:
                    self.assertNotIn("destination", payload)
                else:
                    self.assertEqual(payload["destination"], self.destination + "/receive")
                self.assertEqual((report["status"], report["attempts"], report["http_status"]),
                                 (status, len(markers), None))
                self.assertEqual(report["error"], "worker-result-unavailable")


if __name__ == "__main__":
    unittest.main(verbosity=2)
