"""Inspect local checkpoint bytes without executing, recovering or publishing them."""
from datetime import datetime, timedelta
import hashlib
import json
import os
from pathlib import Path
import re
import stat

MAX_FILE_BYTES = 4 * 1024 * 1024
MAX_TOTAL_BYTES = 16 * 1024 * 1024
METADATA_BYTES = 64 * 1024
MANIFEST_BYTES = 32 * 1024
BASE_FILES = {"checkpoint.json", "contract.md", "verifier.py", "predecessor.py", "prompt.md"}
V2_FILES = {"baseline.py", "retention.py", "records.py", "audit.py"}
METADATA_FIELDS = {"schema_version", "kind", "created_at", "contract_id", "acceptance_verdict", "provenance"}


class CheckpointError(RuntimeError):
    pass


def _read_regular(path, limit):
    if path.is_symlink():
        raise CheckpointError("Checkpoint symlinks are unsupported")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    descriptor = os.open(str(path), flags)
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise CheckpointError("Checkpoint artifacts must be regular files")
        chunks = []
        remaining = limit + 1
        while remaining:
            block = os.read(descriptor, min(65536, remaining))
            if not block:
                break
            chunks.append(block)
            remaining -= len(block)
        raw = b"".join(chunks)
        if len(raw) > limit:
            raise CheckpointError("Checkpoint artifact exceeds the inspection limit")
        return raw
    finally:
        os.close(descriptor)


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise CheckpointError("Duplicate checkpoint JSON field")
        result[key] = value
    return result


def inspect_checkpoint(path, *, expected_manifest_sha256=None):
    """Return file consistency only; optionally require exact manifest bytes."""
    if expected_manifest_sha256 is not None and (
            not isinstance(expected_manifest_sha256, str)
            or re.fullmatch(r"[0-9a-f]{64}", expected_manifest_sha256) is None):
        raise CheckpointError("Expected manifest digest must be 64 lowercase hexadecimal characters")
    try:
        directory = Path(path)
        if directory.is_symlink() or not directory.is_dir():
            raise CheckpointError("A regular checkpoint directory is required")
        manifest_raw = _read_regular(directory / "manifest.json", MANIFEST_BYTES)
        manifest_sha256 = hashlib.sha256(manifest_raw).hexdigest()
        if expected_manifest_sha256 is not None and manifest_sha256 != expected_manifest_sha256:
            raise CheckpointError("Checkpoint manifest does not match the expected digest")
        manifest = json.loads(manifest_raw, object_pairs_hook=_object)
        metadata_raw = _read_regular(directory / "checkpoint.json", METADATA_BYTES)
        metadata = json.loads(metadata_raw, object_pairs_hook=_object)
        if not isinstance(manifest, dict) or not isinstance(metadata, dict) or set(metadata) != METADATA_FIELDS:
            raise CheckpointError("Unsupported checkpoint metadata or manifest")
        kind = metadata["kind"]
        contract = metadata["contract_id"]
        if type(metadata["schema_version"]) is not int or metadata["schema_version"] != 1 \
                or kind not in ("pending-generation-checkpoint", "unverified-rebuild-checkpoint") \
                or contract not in ("001", "002") or metadata["acceptance_verdict"] is not None \
                or not isinstance(metadata["provenance"], dict) \
                or not isinstance(metadata["created_at"], str) or len(metadata["created_at"]) > 64:
            raise CheckpointError("Unsupported checkpoint metadata")
        if datetime.fromisoformat(metadata["created_at"]).utcoffset() != timedelta(0):
            raise CheckpointError("Checkpoint capture time must include UTC")
        expected = BASE_FILES | (V2_FILES if contract == "002" else set())
        if kind == "unverified-rebuild-checkpoint":
            expected = expected | {"server.py"}
        allowed = expected | {"manifest.json"}
        if set(manifest) != expected:
            raise CheckpointError("Checkpoint artifact set is incomplete or unexpected")
        entries = set()
        with os.scandir(directory) as iterator:
            for entry in iterator:
                if entry.name not in allowed or entry.name in entries:
                    raise CheckpointError("Checkpoint artifact set is incomplete or unexpected")
                entries.add(entry.name)
        if entries != allowed:
            raise CheckpointError("Checkpoint artifact set is incomplete or unexpected")
        total = 0
        for name in sorted(expected):
            digest = manifest[name]
            if not isinstance(digest, str) or re.fullmatch(r"[0-9a-f]{64}", digest) is None:
                raise CheckpointError("Invalid checkpoint digest")
            raw = metadata_raw if name == "checkpoint.json" else _read_regular(directory / name, MAX_FILE_BYTES)
            total += len(raw)
            if total > MAX_TOTAL_BYTES:
                raise CheckpointError("Checkpoint exceeds the total inspection limit")
            if hashlib.sha256(raw).hexdigest() != digest:
                raise CheckpointError("Checkpoint artifact digest mismatch")
        return {"kind": "local-checkpoint-inspection", "status": "consistent", "checkpoint_kind": kind,
                "contract_id": contract, "artifact_count": len(expected), "manifest_sha256": manifest_sha256,
                "candidate_sha256": manifest.get("server.py"), "acceptance_verdict": None}
    except (OSError, ValueError, TypeError, RecursionError):
        raise CheckpointError("Checkpoint unavailable or malformed") from None
