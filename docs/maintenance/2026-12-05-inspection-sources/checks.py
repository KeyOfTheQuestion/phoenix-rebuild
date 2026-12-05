"""Read-only inspection controls; synthetic checkpoints, never model invocations."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from phoenix import rebuild
from phoenix.records import ROOT


class CheckpointInspectionTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="phoenix-inspection-test-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)

    def make(self, contract="002", candidate=True, sources=None):
        artifacts = {"contract.md": b"Synthetic contract\n", "verifier.py": b"raise AssertionError('never execute verifier')\n",
                     "predecessor.py": b"raise AssertionError('never execute predecessor')\n"}
        if contract == "002":
            artifacts.update({name: b"raise AssertionError('never import support')\n"
                              for name in ("baseline.py", "retention.py", "records.py", "audit.py")})
        if candidate:
            artifacts["server.py"] = b"not valid Python; inspection is only about stored bytes\n"
        if sources:
            artifacts.update(sources)
        writer = rebuild.checkpoint_candidate if candidate else rebuild.checkpoint_generation
        with patch.object(rebuild, "ROOT", self.root):
            return writer(artifacts, "Synthetic prompt\n", {"generator": "synthetic-inspection-fixture", "usage": None}, contract)

    def inspect(self, directory):
        from phoenix.checkpoints import inspect_checkpoint
        return inspect_checkpoint(directory)

    def refuse(self, directory):
        from phoenix.checkpoints import CheckpointError
        with self.assertRaises(CheckpointError) as caught:
            self.inspect(directory)
        self.assertNotIn(str(self.root), str(caught.exception))

    def rewrite(self, directory, name, data):
        (directory / name).write_bytes(data)
        manifest = json.loads((directory / "manifest.json").read_text())
        manifest[name] = hashlib.sha256(data).hexdigest()
        (directory / "manifest.json").write_text(json.dumps(manifest))

    def test_both_contracts_and_stages_are_readonly_and_never_execute_sources(self):
        # Import the trusted inspector before blocking compilation of checkpoint sources.
        from phoenix.checkpoints import inspect_checkpoint
        for contract in ("001", "002"):
            for candidate in (False, True):
                with self.subTest(contract=contract, candidate=candidate):
                    directory = self.make(contract, candidate)
                    before = {p.name: p.read_bytes() for p in directory.iterdir()}
                    with patch("subprocess.run", side_effect=AssertionError("No subprocess allowed")), \
                            patch("builtins.compile", side_effect=AssertionError("No source compilation allowed")):
                        report = inspect_checkpoint(directory)
                    self.assertEqual(report["status"], "consistent")
                    self.assertEqual(report["contract_id"], contract)
                    self.assertIsNone(report["acceptance_verdict"])
                    self.assertEqual(report["candidate_sha256"],
                                     hashlib.sha256(before["server.py"]).hexdigest() if candidate else None)
                    self.assertEqual({p.name: p.read_bytes() for p in directory.iterdir()}, before)
        self.assertFalse((self.root / "docs").exists())

    def test_incomplete_changed_and_extra_artifacts_refuse_without_repair(self):
        for action in ("missing-manifest", "truncated-manifest", "missing-source", "changed-source", "extra-file"):
            with self.subTest(action=action):
                directory = self.make()
                if action == "missing-manifest":
                    (directory / "manifest.json").unlink()
                elif action == "truncated-manifest":
                    (directory / "manifest.json").write_bytes(b'{"checkpoint.json":')
                elif action == "missing-source":
                    (directory / "server.py").unlink()
                elif action == "changed-source":
                    (directory / "server.py").write_bytes(b"changed bytes")
                else:
                    (directory / "unexpected.txt").write_text("synthetic stray file")
                before = {p.name: p.read_bytes() for p in directory.iterdir()}
                self.refuse(directory)
                self.assertEqual({p.name: p.read_bytes() for p in directory.iterdir()}, before)
        missing = self.root / "missing"
        self.refuse(missing)
        self.assertFalse(missing.exists())

    def test_rehashed_invalid_metadata_and_unsafe_manifest_fields_refuse(self):
        for change in ({"schema_version": True}, {"kind": "ai-rebuild"}, {"contract_id": "003"},
                       {"acceptance_verdict": "passed"}, {"provenance": []}, {"created_at": "not a timestamp"}):
            with self.subTest(change=change):
                directory = self.make()
                metadata = json.loads((directory / "checkpoint.json").read_text())
                metadata.update(change)
                self.rewrite(directory, "checkpoint.json", json.dumps(metadata).encode())
                self.refuse(directory)
        directory = self.make()
        metadata = json.loads((directory / "checkpoint.json").read_text())
        del metadata["acceptance_verdict"]
        self.rewrite(directory, "checkpoint.json", json.dumps(metadata).encode())
        self.refuse(directory)
        for manifest in ([], {"../private-source": "0" * 64}, {"checkpoint.json": True}):
            with self.subTest(manifest=manifest):
                directory = self.make()
                (directory / "manifest.json").write_text(json.dumps(manifest))
                self.refuse(directory)
        directory = self.make()
        raw = (directory / "manifest.json").read_text()
        (directory / "manifest.json").write_text('{"checkpoint.json":"' + "0" * 64 + '",' + raw[1:])
        self.refuse(directory)

    def test_symlinks_and_nonregular_artifacts_refuse_without_following_them(self):
        directory = self.make()
        link = self.root / "checkpoint-link"
        link.symlink_to(directory, target_is_directory=True)
        self.refuse(link)
        outside = self.root / "synthetic-private-source"
        outside.write_text("Synthetic private content")
        (directory / "server.py").unlink()
        (directory / "server.py").symlink_to(outside)
        self.refuse(directory)
        self.assertEqual(outside.read_text(), "Synthetic private content")
        (directory / "server.py").unlink()
        (directory / "server.py").mkdir()
        self.refuse(directory)
        if hasattr(os, "mkfifo"):
            (directory / "server.py").rmdir()
            os.mkfifo(str(directory / "server.py"))
            self.refuse(directory)

    def test_oversized_source_and_total_input_are_bounded(self):
        from phoenix.checkpoints import MAX_FILE_BYTES, MAX_TOTAL_BYTES
        directory = self.make(sources={"server.py": b"x" * (MAX_FILE_BYTES + 1)})
        self.refuse(directory)
        block = b"x" * (MAX_TOTAL_BYTES // 6 + 1)
        self.assertLessEqual(len(block), MAX_FILE_BYTES)
        directory = self.make(sources={name: block for name in
                                      ("server.py", "baseline.py", "retention.py", "records.py", "audit.py", "predecessor.py")})
        self.refuse(directory)

    def test_cli_reports_consistency_or_static_refusal_and_keeps_every_byte(self):
        directory = self.make("001", False)
        before = {p.name: p.read_bytes() for p in directory.iterdir()}
        command = [sys.executable, "-m", "phoenix", "inspect-checkpoint", str(directory)]
        result = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report["kind"], "local-checkpoint-inspection")
        self.assertEqual(report["status"], "consistent")
        self.assertIsNone(report["acceptance_verdict"])
        self.assertNotIn(str(directory), result.stdout + result.stderr)
        self.assertEqual({p.name: p.read_bytes() for p in directory.iterdir()}, before)
        (directory / "contract.md").write_bytes(b"changed")
        result = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, "")
        self.assertNotIn(str(directory), result.stderr)


    def test_manifest_fingerprint_and_matching_pin_cover_both_contracts_and_stages(self):
        from phoenix.checkpoints import inspect_checkpoint
        for contract in ("001", "002"):
            for candidate in (False, True):
                with self.subTest(contract=contract, candidate=candidate):
                    directory = self.make(contract, candidate)
                    before = {p.name: p.read_bytes() for p in directory.iterdir()}
                    digest = hashlib.sha256(before["manifest.json"]).hexdigest()
                    report = inspect_checkpoint(directory, expected_manifest_sha256=digest)
                    self.assertEqual(report["manifest_sha256"], digest)
                    self.assertIsNone(report["acceptance_verdict"])
                    self.assertEqual(report, inspect_checkpoint(directory))
                    self.assertEqual({p.name: p.read_bytes() for p in directory.iterdir()}, before)

    def test_manifest_pin_detects_rebound_inputs_and_byte_only_manifest_changes(self):
        from phoenix.checkpoints import CheckpointError, inspect_checkpoint
        for candidate in (False, True):
            with self.subTest(candidate=candidate):
                directory = self.make(candidate=candidate)
                old = hashlib.sha256((directory / "manifest.json").read_bytes()).hexdigest()
                self.rewrite(directory, "prompt.md", b"A changed synthetic prompt with a matching updated digest")
                changed = inspect_checkpoint(directory)
                self.assertNotEqual(changed["manifest_sha256"], old)
                with self.assertRaises(CheckpointError):
                    inspect_checkpoint(directory, expected_manifest_sha256=old)
                before = {p.name: p.read_bytes() for p in directory.iterdir()}
                # The same JSON values with different whitespace still have different bytes.
                (directory / "manifest.json").write_bytes(b" " + before["manifest.json"])
                reformatted = inspect_checkpoint(directory)
                self.assertNotEqual(reformatted["manifest_sha256"], changed["manifest_sha256"])
                with self.assertRaises(CheckpointError):
                    inspect_checkpoint(directory, expected_manifest_sha256=changed["manifest_sha256"])
                for name, source in before.items():
                    if name != "manifest.json":
                        self.assertEqual((directory / name).read_bytes(), source)

    def test_invalid_or_mismatched_manifest_pin_refuses_before_payload_reads(self):
        from phoenix import checkpoints
        for digest in ("", 1, True, "F" * 64, "0" * 63, "synthetic-private-pin"):
            with self.subTest(digest=digest), patch.object(checkpoints, "Path", side_effect=AssertionError("No filesystem access")):
                with self.assertRaises(checkpoints.CheckpointError) as caught:
                    checkpoints.inspect_checkpoint(self.root / "missing", expected_manifest_sha256=digest)
                self.assertNotIn("synthetic-private-pin", str(caught.exception))
        directory = self.make()
        digest = hashlib.sha256((directory / "manifest.json").read_bytes()).hexdigest()
        wrong = ("0" if digest[0] != "0" else "1") + digest[1:]
        original_read = checkpoints._read_regular
        with patch.object(checkpoints, "_read_regular", wraps=original_read) as reads:
            with self.assertRaises(checkpoints.CheckpointError):
                checkpoints.inspect_checkpoint(directory, expected_manifest_sha256=wrong)
        self.assertEqual([call.args[0].name for call in reads.call_args_list], ["manifest.json"])

    def test_cli_manifest_pin_matches_refuses_and_still_checks_artifact_hashes(self):
        directory = self.make("001", False)
        before = {p.name: p.read_bytes() for p in directory.iterdir()}
        digest = hashlib.sha256(before["manifest.json"]).hexdigest()
        wrong = ("0" if digest[0] != "0" else "1") + digest[1:]
        base = [sys.executable, "-m", "phoenix", "inspect-checkpoint", str(directory), "--expect-manifest-sha256"]
        for expected, code in ((digest, 0), (wrong, 2), ("synthetic-private-pin", 2)):
            with self.subTest(code=code):
                result = subprocess.run(base + [expected], cwd=ROOT, capture_output=True, text=True, timeout=10)
                self.assertEqual(result.returncode, code, result.stderr)
                self.assertNotIn(str(directory), result.stdout + result.stderr)
                self.assertNotIn("synthetic-private-pin", result.stdout + result.stderr)
                if code == 0:
                    self.assertEqual(json.loads(result.stdout)["manifest_sha256"], digest)
                else:
                    self.assertEqual(result.stdout, "")
                self.assertEqual({p.name: p.read_bytes() for p in directory.iterdir()}, before)
        (directory / "prompt.md").write_bytes(b"changed without updating the manifest")
        result = subprocess.run(base + [digest], cwd=ROOT, capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, "")


if __name__ == "__main__":
    unittest.main()
