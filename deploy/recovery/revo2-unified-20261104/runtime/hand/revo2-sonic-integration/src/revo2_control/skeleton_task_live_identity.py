"""Pure-stdlib identity for the opt-in live skeleton-task retarget path.

The Virdyn SDK on the Orin must finish ``Initial()`` before importing NumPy,
the landmark/FK stack, or the URDF-backed target modules.  This module performs
the small amount of owner-only bundle/capture inspection needed to write a
truthful startup identity without importing any of those runtime dependencies.

The heavy, post-``Initial()`` loader builds the same identity from the exact
bundle snapshot it verified.  Equality between the two identities is therefore
the fail-closed boundary for any file replacement during SDK startup.
"""
from __future__ import annotations

import hashlib
import json
import os
import stat
from typing import Any, Mapping, Sequence


SKELETON_TASK_LIVE_IDENTITY_SCHEMA = "revo2.skeleton_task_live_retarget.v1"
SKELETON_TASK_SLEW_SCHEMA = "revo2.skeleton_task_slew.v1"
SKELETON_TASK_MAX_DELTA_RAW = (25, 50, 40, 40, 40, 40)
SKELETON_LIVE_POLICY_STRICT = "strict"
SKELETON_LIVE_POLICY_PHYSICAL_EXISTING_MAP = "physical-existing-map"
SKELETON_LIVE_POLICY_PHYSICAL_RELAXED = "physical-relaxed"
SKELETON_LIVE_POLICY_SIM_CONTINUOUS = "sim-continuous"
SKELETON_LIVE_POLICIES = (
    SKELETON_LIVE_POLICY_STRICT,
    SKELETON_LIVE_POLICY_PHYSICAL_EXISTING_MAP,
    SKELETON_LIVE_POLICY_PHYSICAL_RELAXED,
    SKELETON_LIVE_POLICY_SIM_CONTINUOUS,
)
SKELETON_LIVE_POLICY_CONFIG_SCHEMA = "revo2.skeleton_live_policy.v1"

_BUNDLE_SCHEMA = "revo2.skeleton_task_calibration_bundle.v1"
_BUNDLE_VERSION = 1
_CAPTURE_SCHEMA = "revo2.skeleton_task_capture.v1"
_CAPTURE_VERSION = 1
_CAPTURE_PHASES = (
    "open",
    "fist",
    "thumb_index",
    "thumb_middle",
    "thumb_ring",
    "thumb_pinky",
    "thumb_palm",
)
_BUNDLE_FIELDS = (
    "schema",
    "version",
    "use_mode",
    "physical_use_approved",
    "raw_capture_sha256",
    "files",
)
_BUNDLE_FILE_FIELDS = (
    "file",
    "sha256",
    "urdf_sha256",
    "target_manifest_id",
)
_BUNDLE_FILENAMES = {"left": "left.json", "right": "right.json"}
_BUNDLE_ENTRIES = frozenset({"bundle.json", "left.json", "right.json"})
_CAPTURE_ENTRIES = frozenset({
    "manifest.json",
    *(f"{index:02d}-{phase}.json" for index, phase in enumerate(_CAPTURE_PHASES)),
})
_CAPTURE_MANIFEST_FIELDS = (
    "schema",
    "version",
    "artifact_type",
    "feature_source",
    "phase_order",
    "total_pair_count",
    "phases",
)


def validate_skeleton_live_policy(value: Any) -> str:
    """Return one explicit live policy name or fail before SDK startup."""
    if type(value) is not str or value not in SKELETON_LIVE_POLICIES:
        raise ValueError(
            "skeleton_live_policy must be one of {}".format(
                ", ".join(SKELETON_LIVE_POLICIES)
            )
        )
    return value


def skeleton_live_policy_config(value: Any) -> dict[str, Any]:
    """Return the immutable-by-contract settings selected by one policy name."""
    policy = validate_skeleton_live_policy(value)
    if policy == SKELETON_LIVE_POLICY_SIM_CONTINUOUS:
        return {
            "schema": SKELETON_LIVE_POLICY_CONFIG_SCHEMA,
            "pair_gap_enforced": False,
            "max_age_ms": 500.0,
            "enforce_thumb_support": False,
            "command_output": "requested_raw",
            "duplicate_valid_hold": True,
            "command_endpoint_loopback_only": True,
        }
    if policy == SKELETON_LIVE_POLICY_PHYSICAL_RELAXED:
        return {
            "schema": SKELETON_LIVE_POLICY_CONFIG_SCHEMA,
            "pair_gap_enforced": True,
            "max_age_ms": 500.0,
            "enforce_thumb_support": False,
            # The old fixed per-frame ramp added 0.4--0.5 s of latency and made
            # the hand look position-limited. Emit the latest solved target in
            # the fixed skeleton-task model-command range; field runtime adds no
            # motion profile or second shaper.
            "command_output": "requested_raw",
            "duplicate_valid_hold": True,
            "command_endpoint_loopback_only": False,
        }
    return {
        "schema": SKELETON_LIVE_POLICY_CONFIG_SCHEMA,
        "pair_gap_enforced": True,
        "max_age_ms": 100.0,
        # This explicit profile keeps the strict transport and actuator policy.
        # The existing seven-pose support model becomes per-side telemetry;
        # its interpolation, targets, and all command bounds stay unchanged.
        "enforce_thumb_support": policy != SKELETON_LIVE_POLICY_PHYSICAL_EXISTING_MAP,
        "command_output": "limited_raw",
        "duplicate_valid_hold": False,
        "command_endpoint_loopback_only": False,
    }


def _canonical_json_bytes(document: Any) -> bytes:
    try:
        payload = json.dumps(
            document,
            ensure_ascii=True,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        )
    except (TypeError, ValueError) as exc:
        raise ValueError("identity input is not canonical JSON data") from exc
    return payload.encode("utf-8") + b"\n"


def _require_exact_fields(value: Any, expected: Sequence[str], label: str) -> None:
    if type(value) is not dict:
        raise ValueError(f"{label} must be an object")
    wanted = set(expected)
    actual = set(value)
    missing = sorted(wanted - actual)
    unknown = sorted(actual - wanted)
    if missing:
        raise ValueError(f"{label} is missing field(s): {', '.join(missing)}")
    if unknown:
        raise ValueError(f"{label} has unknown field(s): {', '.join(unknown)}")


def _lower_sha256(value: Any, label: str) -> str:
    if (
        type(value) is not str
        or len(value) != 64
        or any(character not in "0123456789abcdef" for character in value)
    ):
        raise ValueError(
            f"{label} must contain 64 lowercase hexadecimal characters"
        )
    return value


def _absolute_path(value: os.PathLike[str] | str, label: str) -> str:
    try:
        supplied = os.fspath(value)
    except TypeError as exc:
        raise ValueError(f"{label} must be a filesystem path") from exc
    if not isinstance(supplied, str) or not supplied:
        raise ValueError(f"{label} must be a non-empty filesystem path")
    return os.path.abspath(os.path.expanduser(supplied))


def _open_owner_only_directory(path: str, label: str) -> int:
    absolute = os.path.abspath(path)
    flags = (
        os.O_RDONLY
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_DIRECTORY", 0)
        | getattr(os, "O_NOFOLLOW", 0)
    )
    try:
        descriptor = os.open(os.path.sep, flags)
    except OSError as exc:
        raise ValueError("cannot open filesystem root for secure path walk") from exc
    try:
        for component in (
            value for value in absolute.split(os.path.sep) if value
        ):
            try:
                child = os.open(component, flags, dir_fd=descriptor)
            except OSError as exc:
                raise ValueError(
                    f"{label} is missing or has a symlink ancestor"
                ) from exc
            os.close(descriptor)
            descriptor = child
    except Exception:
        os.close(descriptor)
        raise
    opened = os.fstat(descriptor)
    if not stat.S_ISDIR(opened.st_mode):
        os.close(descriptor)
        raise ValueError(f"{label} must be a directory")
    mode = stat.S_IMODE(opened.st_mode)
    if mode != 0o700:
        os.close(descriptor)
        raise ValueError(f"{label} mode must be 0700, got {mode:04o}")
    return descriptor


def _read_owner_only_file_at(directory_fd: int, filename: str, label: str) -> bytes:
    try:
        path_metadata = os.stat(
            filename, dir_fd=directory_fd, follow_symlinks=False
        )
    except OSError as exc:
        raise ValueError(f"{label} is missing") from exc
    if stat.S_ISLNK(path_metadata.st_mode):
        raise ValueError(f"{label} must not be a symlink")
    if not stat.S_ISREG(path_metadata.st_mode):
        raise ValueError(f"{label} must be a regular file")
    flags = (
        os.O_RDONLY
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
    )
    try:
        descriptor = os.open(filename, flags, dir_fd=directory_fd)
    except OSError as exc:
        raise ValueError(f"{label} changed or is a symlink") from exc
    try:
        opened = os.fstat(descriptor)
        if (
            not stat.S_ISREG(opened.st_mode)
            or (opened.st_dev, opened.st_ino)
            != (path_metadata.st_dev, path_metadata.st_ino)
        ):
            raise ValueError(f"{label} changed while opening")
        mode = stat.S_IMODE(opened.st_mode)
        if mode != 0o600:
            raise ValueError(f"{label} mode must be 0600, got {mode:04o}")
        with os.fdopen(descriptor, "rb") as stream:
            descriptor = -1
            return stream.read()
    finally:
        if descriptor >= 0:
            os.close(descriptor)


def _decode_canonical(raw: bytes, label: str) -> dict:
    try:
        document = json.loads(raw.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"{label} is not valid JSON") from exc
    if raw != _canonical_json_bytes(document):
        raise ValueError(f"{label} bytes are not canonical")
    if type(document) is not dict:
        raise ValueError(f"{label} must be an object")
    return document


def _validate_bundle_document(document: dict) -> dict[str, dict]:
    _require_exact_fields(document, _BUNDLE_FIELDS, "calibration bundle")
    if document["schema"] != _BUNDLE_SCHEMA:
        raise ValueError("calibration bundle has unsupported schema")
    if type(document["version"]) is not int or document["version"] != _BUNDLE_VERSION:
        raise ValueError("calibration bundle has unsupported version")
    if document["use_mode"] != "sim":
        raise ValueError("calibration bundle use_mode must be 'sim'")
    if document["physical_use_approved"] is not False:
        raise ValueError("calibration bundle must explicitly prohibit physical use")
    _lower_sha256(document["raw_capture_sha256"], "bundle raw_capture_sha256")
    files = document["files"]
    _require_exact_fields(files, ("left", "right"), "calibration bundle files")
    for side in ("left", "right"):
        entry = files[side]
        _require_exact_fields(
            entry, _BUNDLE_FILE_FIELDS, f"calibration bundle {side} file"
        )
        if entry["file"] != _BUNDLE_FILENAMES[side]:
            raise ValueError(f"calibration bundle {side} file mapping is not canonical")
        _lower_sha256(entry["sha256"], f"calibration bundle {side} file sha256")
        _lower_sha256(entry["urdf_sha256"], f"calibration bundle {side} URDF sha256")
        if type(entry["target_manifest_id"]) is not str or not entry[
            "target_manifest_id"
        ]:
            raise ValueError(
                f"calibration bundle {side} target_manifest_id must be non-empty"
            )
    return files


def _capture_manifest_sha256(capture_run_dir: str) -> str:
    descriptor = _open_owner_only_directory(
        capture_run_dir, "skeleton-task capture run directory"
    )
    try:
        entries = set(os.listdir(descriptor))
        if entries != _CAPTURE_ENTRIES:
            raise ValueError(
                "finalized skeleton-task capture directory entries are not exact"
            )
        raw = _read_owner_only_file_at(
            descriptor, "manifest.json", "skeleton-task capture manifest"
        )
        document = _decode_canonical(raw, "skeleton-task capture manifest")
        _require_exact_fields(
            document, _CAPTURE_MANIFEST_FIELDS, "skeleton-task capture manifest"
        )
        if document["schema"] != _CAPTURE_SCHEMA:
            raise ValueError("skeleton-task capture manifest has unsupported schema")
        if (
            type(document["version"]) is not int
            or document["version"] != _CAPTURE_VERSION
        ):
            raise ValueError("skeleton-task capture manifest has unsupported version")
        if document["artifact_type"] != "manifest":
            raise ValueError("skeleton-task capture artifact_type must be 'manifest'")
        if document["feature_source"] != "sdk-position":
            raise ValueError("skeleton-task capture feature_source must be sdk-position")
        if document["phase_order"] != list(_CAPTURE_PHASES):
            raise ValueError("skeleton-task capture phase_order is not canonical")
        if type(document["total_pair_count"]) is not int or document[
            "total_pair_count"
        ] <= 0:
            raise ValueError("skeleton-task capture total_pair_count must be positive")
        if type(document["phases"]) is not list or len(document["phases"]) != len(
            _CAPTURE_PHASES
        ):
            raise ValueError("skeleton-task capture must contain all seven phases")
        if set(os.listdir(descriptor)) != _CAPTURE_ENTRIES:
            raise ValueError(
                "finalized skeleton-task capture changed while planning identity"
            )
        if stat.S_IMODE(os.fstat(descriptor).st_mode) != 0o700:
            raise ValueError(
                "finalized skeleton-task capture mode changed while planning identity"
            )
        return hashlib.sha256(raw).hexdigest()
    finally:
        os.close(descriptor)


def skeleton_task_retarget_identity_from_verified_snapshot(
    bundle_document: Mapping[str, Any],
    *,
    bundle_manifest_sha256: str,
    side_file_sha256: Mapping[str, str],
    capture_manifest_sha256: str,
    bundle_dir: os.PathLike[str] | str,
    capture_run_dir: os.PathLike[str] | str,
    skeleton_live_policy: str = SKELETON_LIVE_POLICY_STRICT,
) -> dict[str, Any]:
    """Build the live identity from one already-verified heavy-loader snapshot."""
    live_policy = validate_skeleton_live_policy(skeleton_live_policy)
    live_policy_config = skeleton_live_policy_config(live_policy)
    document = dict(bundle_document)
    files = _validate_bundle_document(document)
    bundle_digest = _lower_sha256(
        bundle_manifest_sha256, "bundle manifest SHA-256"
    )
    capture_digest = _lower_sha256(
        capture_manifest_sha256, "capture manifest SHA-256"
    )
    _require_exact_fields(
        dict(side_file_sha256), ("left", "right"), "verified side file hashes"
    )
    actual_side_hashes = {
        side: _lower_sha256(
            side_file_sha256[side], f"verified {side} calibration SHA-256"
        )
        for side in ("left", "right")
    }
    if capture_digest != document["raw_capture_sha256"]:
        raise ValueError("capture manifest SHA-256 does not match calibration bundle")
    for side in ("left", "right"):
        if actual_side_hashes[side] != files[side]["sha256"]:
            raise ValueError(f"verified {side} calibration SHA-256 mismatch")

    return {
        "schema": SKELETON_TASK_LIVE_IDENTITY_SCHEMA,
        "controller": "SkeletonTaskRetargetController",
        "source": "sdk-position",
        "feature_source": "sdk-position",
        "use_mode": "sim",
        "physical_use_approved": False,
        "skeleton_live_policy": live_policy,
        "skeleton_live_policy_config": live_policy_config,
        "command_output": live_policy_config["command_output"],
        "bundle": {
            "path": _absolute_path(bundle_dir, "bundle_dir"),
            "schema": document["schema"],
            "version": document["version"],
            "manifest_sha256": bundle_digest,
            "raw_capture_sha256": document["raw_capture_sha256"],
            "files": {
                side: {
                    "file": files[side]["file"],
                    "sha256": actual_side_hashes[side],
                    "urdf_sha256": files[side]["urdf_sha256"],
                    "target_manifest_id": files[side]["target_manifest_id"],
                }
                for side in ("left", "right")
            },
        },
        "capture": {
            "path": _absolute_path(capture_run_dir, "capture_run_dir"),
            "manifest_sha256": capture_digest,
        },
        "slew": {
            "schema": SKELETON_TASK_SLEW_SCHEMA,
            "max_delta_raw": list(SKELETON_TASK_MAX_DELTA_RAW),
        },
    }


def planned_skeleton_task_retarget_identity(
    bundle_dir: os.PathLike[str] | str,
    *,
    capture_run_dir: os.PathLike[str] | str,
    skeleton_live_policy: str = SKELETON_LIVE_POLICY_STRICT,
) -> dict[str, Any]:
    """Read a pure-stdlib pre-``Initial()`` commitment to bundle and capture."""
    bundle_path = _absolute_path(bundle_dir, "bundle_dir")
    capture_path = _absolute_path(capture_run_dir, "capture_run_dir")
    descriptor = _open_owner_only_directory(
        bundle_path, "skeleton-task calibration bundle directory"
    )
    try:
        entries = set(os.listdir(descriptor))
        if entries != _BUNDLE_ENTRIES:
            raise ValueError("skeleton-task calibration bundle entries are not exact")
        raw_bundle = _read_owner_only_file_at(
            descriptor, "bundle.json", "skeleton-task bundle manifest"
        )
        document = _decode_canonical(raw_bundle, "skeleton-task bundle manifest")
        files = _validate_bundle_document(document)
        side_hashes = {}
        for side in ("left", "right"):
            raw_side = _read_owner_only_file_at(
                descriptor,
                files[side]["file"],
                f"skeleton-task {side} calibration",
            )
            digest = hashlib.sha256(raw_side).hexdigest()
            if digest != files[side]["sha256"]:
                raise ValueError(f"skeleton-task {side} calibration SHA-256 mismatch")
            side_hashes[side] = digest
        if set(os.listdir(descriptor)) != _BUNDLE_ENTRIES:
            raise ValueError(
                "skeleton-task calibration bundle changed while planning identity"
            )
        if stat.S_IMODE(os.fstat(descriptor).st_mode) != 0o700:
            raise ValueError(
                "skeleton-task calibration bundle mode changed while planning identity"
            )
    finally:
        os.close(descriptor)

    capture_digest = _capture_manifest_sha256(capture_path)
    return skeleton_task_retarget_identity_from_verified_snapshot(
        document,
        bundle_manifest_sha256=hashlib.sha256(raw_bundle).hexdigest(),
        side_file_sha256=side_hashes,
        capture_manifest_sha256=capture_digest,
        bundle_dir=bundle_path,
        capture_run_dir=capture_path,
        skeleton_live_policy=skeleton_live_policy,
    )


__all__ = [
    "SKELETON_TASK_LIVE_IDENTITY_SCHEMA",
    "SKELETON_TASK_SLEW_SCHEMA",
    "SKELETON_TASK_MAX_DELTA_RAW",
    "SKELETON_LIVE_POLICY_STRICT",
    "SKELETON_LIVE_POLICY_PHYSICAL_RELAXED",
    "SKELETON_LIVE_POLICY_SIM_CONTINUOUS",
    "SKELETON_LIVE_POLICIES",
    "SKELETON_LIVE_POLICY_CONFIG_SCHEMA",
    "validate_skeleton_live_policy",
    "skeleton_live_policy_config",
    "planned_skeleton_task_retarget_identity",
    "skeleton_task_retarget_identity_from_verified_snapshot",
]
