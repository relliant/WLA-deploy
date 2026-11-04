"""Offline bridge from a finalized natural-task capture to dual calibrations.

The Virdyn process is intentionally absent from this module.  A capture must
already have been stopped and finalized before this code is imported: fitting
loads the exact owner-only evidence, derives scale-free skeleton features for
both sides, and binds each result to the capture, side URDF, and code-owned
robot target manifest.
"""
from __future__ import annotations

import ctypes
import errno
import hashlib
import json
import os
import shutil
import stat
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Sequence

from .glove_landmarks import landmarks_from_sdk_positions
from .skeleton_task_calibration_io import (
    SkeletonTaskCalibrationArtifact,
    load_skeleton_task_calibration,
    save_skeleton_task_calibration,
)
from .skeleton_task_capture import (
    SKELETON_TASK_CAPTURE_PHASES,
    capture_manifest_sha256,
    load_capture_run,
)
from .skeleton_task_retarget import (
    SkeletonTaskFeatures,
    fit_skeleton_task_calibration,
    skeleton_task_features_from_landmarks,
)
from .skeleton_task_live_identity import (
    skeleton_task_retarget_identity_from_verified_snapshot,
)
from .skeleton_task_targets import default_skeleton_task_targets


SKELETON_TASK_BUNDLE_SCHEMA = "revo2.skeleton_task_calibration_bundle.v1"
SKELETON_TASK_BUNDLE_VERSION = 1

_BUNDLE_FIELDS = (
    "schema", "version", "use_mode", "physical_use_approved",
    "raw_capture_sha256", "files",
)
_BUNDLE_FILE_FIELDS = (
    "file", "sha256", "urdf_sha256", "target_manifest_id",
)
_BUNDLE_FILENAMES = {
    "left": "left.json",
    "right": "right.json",
}
_BUNDLE_DIRECTORY_ENTRIES = frozenset({
    "bundle.json", *_BUNDLE_FILENAMES.values(),
})
_RENAME_NOREPLACE = 1


@dataclass(frozen=True)
class DualSkeletonTaskCalibrationArtifacts:
    """The two side-specific fits derived from one immutable capture."""

    raw_capture_sha256: str
    left: SkeletonTaskCalibrationArtifact
    right: SkeletonTaskCalibrationArtifact

    def __post_init__(self) -> None:
        if (self.left.calibration.side != "left"
                or self.right.calibration.side != "right"):
            raise ValueError("dual calibration artifacts have swapped sides")
        if (self.left.raw_capture_sha256 != self.raw_capture_sha256
                or self.right.raw_capture_sha256 != self.raw_capture_sha256):
            raise ValueError("dual calibration artifacts do not share the capture")


@dataclass(frozen=True)
class LoadedDualSkeletonTaskCalibrationBundle:
    """Strict bundle result plus identity from the exact verified snapshot."""

    artifacts: DualSkeletonTaskCalibrationArtifacts
    retarget_identity: Mapping

    def __post_init__(self) -> None:
        if not isinstance(self.artifacts, DualSkeletonTaskCalibrationArtifacts):
            raise TypeError("artifacts must be DualSkeletonTaskCalibrationArtifacts")
        if type(self.retarget_identity) is not dict:
            raise TypeError("retarget_identity must be a built-in dict")


def _phase_windows_from_documents(
    phase_documents: Sequence[Mapping],
) -> dict[str, dict[str, tuple[SkeletonTaskFeatures, ...]]]:
    if tuple(document.get("phase") for document in phase_documents) != (
            SKELETON_TASK_CAPTURE_PHASES):
        raise ValueError("capture phases are not in canonical natural-task order")

    mutable = {
        "left": {phase: [] for phase in SKELETON_TASK_CAPTURE_PHASES},
        "right": {phase: [] for phase in SKELETON_TASK_CAPTURE_PHASES},
    }
    for document in phase_documents:
        phase = document["phase"]
        pairs = document.get("pairs")
        if not isinstance(pairs, list):
            raise ValueError(f"capture phase {phase} pairs must be a list")
        for pair in pairs:
            for side in ("left", "right"):
                frame = pair[side]
                if frame.get("side") != side:
                    raise ValueError(
                        f"capture phase {phase} contains a swapped {side} frame")
                landmarks = landmarks_from_sdk_positions(
                    frame["positions"],
                    side=side,
                    sensor_states=frame["sensor_states"],
                )
                feature = skeleton_task_features_from_landmarks(landmarks)
                if feature.side != side:
                    raise ValueError(
                        f"feature conversion returned {feature.side} for {side}")
                mutable[side][phase].append(feature)

    return {
        side: {
            phase: tuple(mutable[side][phase])
            for phase in SKELETON_TASK_CAPTURE_PHASES
        }
        for side in ("left", "right")
    }


def fit_dual_skeleton_task_calibrations(
    capture_run_dir: str | Path,
) -> DualSkeletonTaskCalibrationArtifacts:
    """Fit both sides from a strictly verified finalized capture directory.

    This function performs no SDK or device IO and does not write files.  The
    caller may persist each returned artifact with
    :func:`save_skeleton_task_calibration`, whose dependency gates require the
    same capture digest and code-owned target set again.
    """
    manifest, phase_documents = load_capture_run(capture_run_dir)
    capture_sha256 = capture_manifest_sha256(manifest)
    windows = _phase_windows_from_documents(phase_documents)

    artifacts = {}
    for side in ("left", "right"):
        targets = default_skeleton_task_targets(side)
        calibration = fit_skeleton_task_calibration(
            side=side,
            phase_windows=windows[side],
            thumb_targets_raw=targets.thumb_targets_raw,
            contact_targets_raw=targets.contact_targets_raw,
        )
        artifacts[side] = SkeletonTaskCalibrationArtifact(
            calibration=calibration,
            feature_source="sdk-position",
            raw_capture_sha256=capture_sha256,
            urdf_sha256=targets.urdf_sha256,
            target_manifest_json=targets.manifest_json,
        )

    return DualSkeletonTaskCalibrationArtifacts(
        raw_capture_sha256=capture_sha256,
        left=artifacts["left"],
        right=artifacts["right"],
    )


def _canonical_json_bytes(document: Mapping) -> bytes:
    return (json.dumps(
        document,
        ensure_ascii=True,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ) + "\n").encode("utf-8")


def _require_exact_fields(document, expected, label: str) -> None:
    if type(document) is not dict:
        raise ValueError(f"{label} must be an object")
    wanted = set(expected)
    actual = set(document)
    missing = sorted(wanted - actual)
    unknown = sorted(actual - wanted)
    if missing:
        raise ValueError(f"{label} is missing field(s): {', '.join(missing)}")
    if unknown:
        raise ValueError(f"{label} has unknown field(s): {', '.join(unknown)}")


def _require_lower_sha256(value, label: str) -> str:
    if (type(value) is not str or len(value) != 64
            or any(character not in "0123456789abcdef" for character in value)):
        raise ValueError(
            f"{label} must contain 64 lowercase hexadecimal characters")
    return value


def _open_owner_only_bundle_directory(path: Path) -> int:
    """Open and bind one non-symlink 0700 bundle directory."""
    try:
        path_metadata = os.lstat(path)
    except OSError as exc:
        raise ValueError("calibration bundle directory is missing") from exc
    if stat.S_ISLNK(path_metadata.st_mode):
        raise ValueError("calibration bundle directory must not be a symlink")
    if not stat.S_ISDIR(path_metadata.st_mode):
        raise ValueError("calibration bundle path must be a directory")
    mode = stat.S_IMODE(path_metadata.st_mode)
    if mode != 0o700:
        raise ValueError(
            f"calibration bundle directory mode must be 0700, got {mode:04o}")

    flags = (
        os.O_RDONLY
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_DIRECTORY", 0)
        | getattr(os, "O_NOFOLLOW", 0)
    )
    try:
        descriptor = os.open(path, flags)
    except OSError as exc:
        raise ValueError(
            "calibration bundle directory changed or is a symlink") from exc
    opened_metadata = os.fstat(descriptor)
    if (not stat.S_ISDIR(opened_metadata.st_mode)
            or (opened_metadata.st_dev, opened_metadata.st_ino) != (
                path_metadata.st_dev, path_metadata.st_ino)):
        os.close(descriptor)
        raise ValueError("calibration bundle directory changed while opening")
    return descriptor


def _read_owner_only_bundle_file_at(
    directory_descriptor: int,
    filename: str,
) -> bytes:
    """Read one 0600 regular file relative to the already-bound directory."""
    try:
        path_metadata = os.stat(
            filename, dir_fd=directory_descriptor, follow_symlinks=False)
    except OSError as exc:
        raise ValueError(f"bundle file {filename!r} is missing") from exc
    if stat.S_ISLNK(path_metadata.st_mode):
        raise ValueError(f"bundle file {filename!r} must not be a symlink")
    if not stat.S_ISREG(path_metadata.st_mode):
        raise ValueError(f"bundle file {filename!r} must be a regular file")

    flags = (
        os.O_RDONLY
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
    )
    try:
        descriptor = os.open(filename, flags, dir_fd=directory_descriptor)
    except OSError as exc:
        raise ValueError(
            f"bundle file {filename!r} changed or is a symlink") from exc
    try:
        opened_metadata = os.fstat(descriptor)
        if (not stat.S_ISREG(opened_metadata.st_mode)
                or (opened_metadata.st_dev, opened_metadata.st_ino) != (
                    path_metadata.st_dev, path_metadata.st_ino)):
            raise ValueError(
                f"bundle file {filename!r} changed while opening")
        mode = stat.S_IMODE(opened_metadata.st_mode)
        if mode != 0o600:
            raise ValueError(
                f"bundle file {filename!r} mode must be 0600, got {mode:04o}")
        with os.fdopen(descriptor, "rb") as stream:
            descriptor = -1
            return stream.read()
    finally:
        if descriptor >= 0:
            os.close(descriptor)


def _require_bundle_shape(document: dict) -> dict[str, dict]:
    _require_exact_fields(document, _BUNDLE_FIELDS, "calibration bundle")
    if document["schema"] != SKELETON_TASK_BUNDLE_SCHEMA:
        raise ValueError("calibration bundle has unsupported schema")
    if (type(document["version"]) is not int
            or document["version"] != SKELETON_TASK_BUNDLE_VERSION):
        raise ValueError("calibration bundle has unsupported version")
    if document["use_mode"] != "sim":
        raise ValueError("calibration bundle use_mode must be 'sim'")
    if document["physical_use_approved"] is not False:
        raise ValueError(
            "calibration bundle must explicitly prohibit physical use")
    _require_lower_sha256(
        document["raw_capture_sha256"], "bundle raw_capture_sha256")
    files = document["files"]
    _require_exact_fields(files, ("left", "right"), "bundle files")
    for side in ("left", "right"):
        entry = files[side]
        _require_exact_fields(
            entry, _BUNDLE_FILE_FIELDS, f"bundle {side} file entry")
        if entry["file"] != _BUNDLE_FILENAMES[side]:
            raise ValueError(f"bundle {side} file mapping is not canonical")
        _require_lower_sha256(entry["sha256"], f"bundle {side} file SHA-256")
        _require_lower_sha256(
            entry["urdf_sha256"], f"bundle {side} URDF SHA-256")
        targets = default_skeleton_task_targets(side)
        if entry["urdf_sha256"] != targets.urdf_sha256:
            raise ValueError(f"bundle {side} URDF SHA-256 mismatch")
        if entry["target_manifest_id"] != targets.manifest_id:
            raise ValueError(f"bundle {side} target manifest mismatch")
    return files


def load_dual_skeleton_task_calibration_bundle_with_identity(
    bundle_dir: str | Path,
    *,
    capture_run_dir: str | Path,
) -> LoadedDualSkeletonTaskCalibrationBundle:
    """Strictly load one simulation-only dual calibration bundle.

    The bundle manifest is read exactly once from a bound 0700 directory and
    must be byte-for-byte canonical.  Each 0600 side file is then loaded by
    the raw-refitting side loader with the manifest SHA as its single-read
    content commitment.  Code-owned URDF and target manifests are authoritative.
    """
    directory = Path(os.path.abspath(os.fspath(bundle_dir)))
    directory_descriptor = _open_owner_only_bundle_directory(directory)
    try:
        entries = set(os.listdir(directory_descriptor))
        if entries != _BUNDLE_DIRECTORY_ENTRIES:
            missing = sorted(_BUNDLE_DIRECTORY_ENTRIES - entries)
            unknown = sorted(entries - _BUNDLE_DIRECTORY_ENTRIES)
            details = []
            if missing:
                details.append(f"missing: {', '.join(missing)}")
            if unknown:
                details.append(f"unknown: {', '.join(unknown)}")
            raise ValueError(
                "calibration bundle directory entries are not exact ("
                + "; ".join(details) + ")")
        raw_bundle = _read_owner_only_bundle_file_at(
            directory_descriptor, "bundle.json")
        try:
            document = json.loads(raw_bundle.decode("utf-8"))
        except (UnicodeError, json.JSONDecodeError) as exc:
            raise ValueError("calibration bundle is not valid JSON") from exc
        files = _require_bundle_shape(document)
        try:
            canonical = _canonical_json_bytes(document)
        except (TypeError, ValueError) as exc:
            raise ValueError("calibration bundle is not canonical JSON") from exc
        if raw_bundle != canonical:
            raise ValueError("calibration bundle bytes are not canonical")

        loaded = {}
        for side in ("left", "right"):
            targets = default_skeleton_task_targets(side)
            artifact = load_skeleton_task_calibration(
                files[side]["file"],
                expected_side=side,
                expected_urdf_sha256=targets.urdf_sha256,
                expected_targets=targets,
                expected_capture_run_dir=capture_run_dir,
                use_mode="sim",
                expected_file_sha256=files[side]["sha256"],
                directory_fd=directory_descriptor,
            )
            if artifact.raw_capture_sha256 != document["raw_capture_sha256"]:
                raise ValueError(
                    f"bundle {side} raw capture SHA-256 mismatch")
            if artifact.urdf_sha256 != files[side]["urdf_sha256"]:
                raise ValueError(f"bundle {side} artifact URDF SHA-256 mismatch")
            if targets.manifest_id != files[side]["target_manifest_id"]:
                raise ValueError(
                    f"bundle {side} artifact target manifest mismatch")
            loaded[side] = artifact

        # Recheck the bound inode, not the path name: additions/removals during
        # loading cannot silently turn this into a different directory shape.
        if set(os.listdir(directory_descriptor)) != _BUNDLE_DIRECTORY_ENTRIES:
            raise ValueError(
                "calibration bundle directory entries changed while loading")
        final_mode = stat.S_IMODE(os.fstat(directory_descriptor).st_mode)
        if final_mode != 0o700:
            raise ValueError(
                "calibration bundle directory mode changed while loading")
        artifacts = DualSkeletonTaskCalibrationArtifacts(
            raw_capture_sha256=document["raw_capture_sha256"],
            left=loaded["left"],
            right=loaded["right"],
        )
        identity = skeleton_task_retarget_identity_from_verified_snapshot(
            document,
            bundle_manifest_sha256=hashlib.sha256(raw_bundle).hexdigest(),
            side_file_sha256={
                side: files[side]["sha256"] for side in ("left", "right")
            },
            capture_manifest_sha256=artifacts.raw_capture_sha256,
            bundle_dir=directory,
            capture_run_dir=capture_run_dir,
        )
        return LoadedDualSkeletonTaskCalibrationBundle(
            artifacts=artifacts,
            retarget_identity=identity,
        )
    finally:
        os.close(directory_descriptor)


def load_dual_skeleton_task_calibration_bundle(
    bundle_dir: str | Path,
    *,
    capture_run_dir: str | Path,
) -> DualSkeletonTaskCalibrationArtifacts:
    """Preserve the original artifacts-only API for offline callers."""
    return load_dual_skeleton_task_calibration_bundle_with_identity(
        bundle_dir,
        capture_run_dir=capture_run_dir,
    ).artifacts


def _write_owner_only(path: Path, payload: bytes) -> None:
    descriptor = os.open(
        path, os.O_WRONLY | os.O_CREAT | os.O_EXCL,
        0o600,
    )
    try:
        with os.fdopen(descriptor, "wb") as stream:
            descriptor = -1
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
    finally:
        if descriptor >= 0:
            os.close(descriptor)


def _fsync_directory(path: Path) -> None:
    descriptor = os.open(
        path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _rename_directory_noreplace(source: Path, target: Path) -> None:
    """Atomically publish ``source`` without ever replacing ``target``.

    Directory publication cannot be emulated safely with an existence check
    followed by ``os.rename``: on Linux that sequence will replace an empty
    destination directory created by another process in the gap.  Require the
    kernel's ``renameat2(RENAME_NOREPLACE)`` primitive and fail closed when the
    libc/kernel/filesystem combination cannot provide it.
    """
    if sys.platform != "linux":
        raise OSError(
            errno.ENOSYS,
            "atomic no-replace directory rename requires Linux renameat2",
        )
    if source.parent != target.parent:
        raise ValueError("atomic bundle publish requires one shared parent")
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        renameat2 = libc.renameat2
    except (OSError, AttributeError) as exc:
        raise OSError(
            errno.ENOSYS,
            "atomic no-replace directory rename is unavailable",
        ) from exc
    renameat2.argtypes = (
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_uint,
    )
    renameat2.restype = ctypes.c_int

    parent_descriptor = os.open(
        source.parent,
        os.O_RDONLY
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_DIRECTORY", 0),
    )
    try:
        ctypes.set_errno(0)
        result = renameat2(
            parent_descriptor,
            os.fsencode(source.name),
            parent_descriptor,
            os.fsencode(target.name),
            _RENAME_NOREPLACE,
        )
        error_number = ctypes.get_errno()
    finally:
        os.close(parent_descriptor)
    if result == 0:
        return
    if error_number == errno.EEXIST:
        raise FileExistsError(
            error_number, os.strerror(error_number), os.fspath(target))
    unsupported = {
        errno.ENOSYS,
        errno.EINVAL,
        getattr(errno, "EOPNOTSUPP", errno.ENOTSUP),
        errno.ENOTSUP,
    }
    if error_number in unsupported:
        raise OSError(
            error_number,
            "atomic no-replace directory rename is unsupported",
            os.fspath(target),
        )
    raise OSError(
        error_number,
        os.strerror(error_number),
        os.fspath(target),
    )


def save_dual_skeleton_task_calibration_bundle(
    artifacts: DualSkeletonTaskCalibrationArtifacts,
    *,
    capture_run_dir: str | Path,
    output_dir: str | Path,
) -> Path:
    """Publish a complete sim-only dual artifact directory in one rename.

    Each side is independently re-fitted from ``capture_run_dir`` by the
    calibration IO gate before publication.  The final directory never appears
    with only one side present, and an existing destination is never reused.
    """
    if not isinstance(artifacts, DualSkeletonTaskCalibrationArtifacts):
        raise TypeError("artifacts must be DualSkeletonTaskCalibrationArtifacts")
    output = Path(os.path.abspath(os.fspath(output_dir)))
    parent = output.parent
    parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if output.exists() or output.is_symlink():
        raise FileExistsError(f"calibration output already exists: {output}")

    lock_path = parent / f".{output.name}.publish.lock"
    lock_descriptor = os.open(
        lock_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    staging = None
    try:
        if output.exists() or output.is_symlink():
            raise FileExistsError(
                f"calibration output already exists: {output}")
        staging = Path(tempfile.mkdtemp(
            prefix=f".{output.name}-", suffix=".staging", dir=parent))
        os.chmod(staging, 0o700)
        file_entries = {}
        for side in ("left", "right"):
            artifact = getattr(artifacts, side)
            targets = default_skeleton_task_targets(side)
            path = staging / f"{side}.json"
            save_skeleton_task_calibration(
                artifact,
                path,
                expected_side=side,
                expected_urdf_sha256=targets.urdf_sha256,
                expected_targets=targets,
                expected_capture_run_dir=capture_run_dir,
                use_mode="sim",
            )
            file_entries[side] = {
                "file": path.name,
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                "urdf_sha256": targets.urdf_sha256,
                "target_manifest_id": targets.manifest_id,
            }
        bundle = {
            "schema": SKELETON_TASK_BUNDLE_SCHEMA,
            "version": SKELETON_TASK_BUNDLE_VERSION,
            "use_mode": "sim",
            "physical_use_approved": False,
            "raw_capture_sha256": artifacts.raw_capture_sha256,
            "files": file_entries,
        }
        _write_owner_only(staging / "bundle.json", _canonical_json_bytes(bundle))
        _fsync_directory(staging)
        _rename_directory_noreplace(staging, output)
        staging = None
        _fsync_directory(parent)
        return output
    finally:
        if staging is not None:
            shutil.rmtree(staging, ignore_errors=True)
        os.close(lock_descriptor)
        try:
            os.unlink(lock_path)
        except FileNotFoundError:
            pass
        _fsync_directory(parent)
