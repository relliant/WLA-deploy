"""Strict persistence for natural skeleton-task calibration artifacts."""
from __future__ import annotations

import hashlib
import json
import os
import stat
import tempfile
from dataclasses import dataclass

from .glove_landmarks import landmarks_from_sdk_positions
from .skeleton_task_capture import (
    SKELETON_TASK_CAPTURE_PHASES,
    capture_manifest_sha256,
    load_capture_run,
)
from .skeleton_task_retarget import (
    SkeletonTaskCalibration,
    TaskEvidenceAnchor,
    fit_skeleton_task_calibration,
    skeleton_task_features_from_landmarks,
    validate_skeleton_task_calibration,
)
from .skeleton_task_targets import (
    SKELETON_TASK_TARGET_SCHEMA,
    SkeletonTaskTargetSet,
    require_physical_skeleton_task_targets,
    validate_skeleton_task_target_binding,
)


SKELETON_TASK_CALIBRATION_SCHEMA = "revo2.skeleton_task_calibration.v1"
SKELETON_TASK_CALIBRATION_VERSION = 1


def _sha256(value: str, label: str) -> str:
    if type(value) is not str or len(value) != 64:
        raise ValueError(f"{label} must contain 64 hexadecimal characters")
    try:
        int(value, 16)
    except ValueError as exc:
        raise ValueError(f"{label} must be hexadecimal") from exc
    return value.lower()


def _require_exact_fields(document: dict, expected, label: str) -> None:
    if type(document) is not dict:
        raise ValueError(f"{label} must be an object")
    expected_set = set(expected)
    actual_set = set(document)
    missing = sorted(expected_set - actual_set)
    unknown = sorted(actual_set - expected_set)
    if missing:
        raise ValueError(f"{label} is missing field(s): {', '.join(missing)}")
    if unknown:
        raise ValueError(f"{label} has unknown field(s): {', '.join(unknown)}")


def _canonical_manifest_json(value, label: str) -> str:
    if type(value) is str:
        try:
            document = json.loads(value)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{label} is not valid JSON") from exc
    elif type(value) is dict:
        document = value
    else:
        raise ValueError(f"{label} must be a JSON object or canonical JSON string")
    if type(document) is not dict:
        raise ValueError(f"{label} root must be an object")
    if document.get("schema") != SKELETON_TASK_TARGET_SCHEMA:
        raise ValueError(f"{label} has unsupported target schema")
    return json.dumps(
        document, ensure_ascii=True, allow_nan=False,
        sort_keys=True, separators=(",", ":"),
    )


@dataclass(frozen=True)
class SkeletonTaskCalibrationArtifact:
    calibration: SkeletonTaskCalibration
    feature_source: str
    raw_capture_sha256: str
    urdf_sha256: str
    target_manifest_json: str

    def __post_init__(self) -> None:
        if not isinstance(self.calibration, SkeletonTaskCalibration):
            raise TypeError("calibration must be SkeletonTaskCalibration")
        if self.feature_source != "sdk-position":
            raise ValueError("skeleton task calibration requires sdk-position")
        validate_skeleton_task_calibration(self.calibration)
        object.__setattr__(
            self, "raw_capture_sha256",
            _sha256(self.raw_capture_sha256, "raw_capture_sha256"))
        object.__setattr__(
            self, "urdf_sha256", _sha256(self.urdf_sha256, "urdf_sha256"))
        object.__setattr__(
            self, "target_manifest_json",
            _canonical_manifest_json(
                self.target_manifest_json, "target_manifest_json"))

    @property
    def target_manifest_document(self) -> dict:
        return json.loads(self.target_manifest_json)


def _anchor_to_dict(anchor: TaskEvidenceAnchor) -> dict:
    return {
        "phase": anchor.phase,
        "role": anchor.role,
        "center": list(anchor.center),
        "mad": list(anchor.mad),
        "support_radius": anchor.support_radius,
        "curl_support_radius": anchor.curl_support_radius,
        "target_raw": None if anchor.target_raw is None else list(anchor.target_raw),
        "sample_count": anchor.sample_count,
    }


def _calibration_to_dict(calibration: SkeletonTaskCalibration) -> dict:
    return {
        "side": calibration.side,
        "anchors": [_anchor_to_dict(anchor) for anchor in calibration.anchors],
        "task_feature_scale": list(calibration.task_feature_scale),
        "thumb_feature_scale": list(calibration.thumb_feature_scale),
        "finger_open": list(calibration.finger_open),
        "finger_fist": list(calibration.finger_fist),
        "finger_open_mad": list(calibration.finger_open_mad),
        "finger_fist_mad": list(calibration.finger_fist_mad),
        "contact_reference": list(calibration.contact_reference),
        "contact_reference_mad": list(calibration.contact_reference_mad),
        "contact_target_raw": list(calibration.contact_target_raw),
        "thumb_manifold_center": list(calibration.thumb_manifold_center),
        "thumb_manifold_basis": [
            list(row) for row in calibration.thumb_manifold_basis],
        "thumb_evidence_orthogonal_max": (
            calibration.thumb_evidence_orthogonal_max),
        "thumb_manifold_orthogonal_radius": (
            calibration.thumb_manifold_orthogonal_radius),
        "thumb_support_edges": [
            list(edge) for edge in calibration.thumb_support_edges],
        "thumb_evidence_tube_max": calibration.thumb_evidence_tube_max,
        "thumb_support_tube_radius": calibration.thumb_support_tube_radius,
    }


def _artifact_to_dict(artifact: SkeletonTaskCalibrationArtifact) -> dict:
    return {
        "schema": SKELETON_TASK_CALIBRATION_SCHEMA,
        "version": SKELETON_TASK_CALIBRATION_VERSION,
        "feature_source": artifact.feature_source,
        "raw_capture_sha256": artifact.raw_capture_sha256,
        "urdf_sha256": artifact.urdf_sha256,
        "target_manifest": artifact.target_manifest_document,
        "calibration": _calibration_to_dict(artifact.calibration),
    }


def _anchor_from_dict(document: dict) -> TaskEvidenceAnchor:
    _require_exact_fields(document, (
        "phase", "role", "center", "mad", "support_radius",
        "curl_support_radius", "target_raw", "sample_count",
    ), "anchor")
    target = document["target_raw"]
    return TaskEvidenceAnchor(
        phase=document["phase"],
        role=document["role"],
        center=tuple(document["center"]),
        mad=tuple(document["mad"]),
        support_radius=document["support_radius"],
        curl_support_radius=document["curl_support_radius"],
        target_raw=None if target is None else tuple(target),
        sample_count=document["sample_count"],
    )


_CALIBRATION_FIELDS = (
    "side", "anchors", "task_feature_scale", "thumb_feature_scale",
    "finger_open", "finger_fist", "finger_open_mad", "finger_fist_mad",
    "contact_reference", "contact_reference_mad", "contact_target_raw",
    "thumb_manifold_center", "thumb_manifold_basis",
    "thumb_evidence_orthogonal_max",
    "thumb_manifold_orthogonal_radius", "thumb_support_edges",
    "thumb_evidence_tube_max",
    "thumb_support_tube_radius",
)


def _calibration_from_dict(document: dict) -> SkeletonTaskCalibration:
    _require_exact_fields(document, _CALIBRATION_FIELDS, "calibration")
    return SkeletonTaskCalibration(
        side=document["side"],
        anchors=tuple(_anchor_from_dict(item) for item in document["anchors"]),
        task_feature_scale=tuple(document["task_feature_scale"]),
        thumb_feature_scale=tuple(document["thumb_feature_scale"]),
        finger_open=tuple(document["finger_open"]),
        finger_fist=tuple(document["finger_fist"]),
        finger_open_mad=tuple(document["finger_open_mad"]),
        finger_fist_mad=tuple(document["finger_fist_mad"]),
        contact_reference=tuple(document["contact_reference"]),
        contact_reference_mad=tuple(document["contact_reference_mad"]),
        contact_target_raw=tuple(document["contact_target_raw"]),
        thumb_manifold_center=tuple(document["thumb_manifold_center"]),
        thumb_manifold_basis=tuple(
            tuple(row) for row in document["thumb_manifold_basis"]),
        thumb_evidence_orthogonal_max=(
            document["thumb_evidence_orthogonal_max"]),
        thumb_manifold_orthogonal_radius=(
            document["thumb_manifold_orthogonal_radius"]),
        thumb_support_edges=tuple(
            tuple(edge) for edge in document["thumb_support_edges"]),
        thumb_evidence_tube_max=document["thumb_evidence_tube_max"],
        thumb_support_tube_radius=document["thumb_support_tube_radius"],
    )


def _artifact_from_dict(document: dict) -> SkeletonTaskCalibrationArtifact:
    _require_exact_fields(document, (
        "schema", "version", "feature_source", "raw_capture_sha256",
        "urdf_sha256", "target_manifest", "calibration",
    ), "skeleton task calibration")
    if document["schema"] != SKELETON_TASK_CALIBRATION_SCHEMA:
        raise ValueError(
            f"unsupported skeleton task calibration schema {document['schema']!r}")
    if (type(document["version"]) is not int
            or document["version"] != SKELETON_TASK_CALIBRATION_VERSION):
        raise ValueError(
            f"unsupported skeleton task calibration version {document['version']!r}")
    return SkeletonTaskCalibrationArtifact(
        calibration=_calibration_from_dict(document["calibration"]),
        feature_source=document["feature_source"],
        raw_capture_sha256=document["raw_capture_sha256"],
        urdf_sha256=document["urdf_sha256"],
        target_manifest_json=_canonical_manifest_json(
            document["target_manifest"], "target_manifest"),
    )


def _verify_expected(
    artifact: SkeletonTaskCalibrationArtifact,
    *,
    expected_side: str,
    expected_urdf_sha256: str,
    expected_targets: SkeletonTaskTargetSet,
    expected_capture_sha256: str,
    expected_calibration: SkeletonTaskCalibration,
    use_mode: str,
) -> None:
    if expected_side not in ("left", "right"):
        raise ValueError(f"invalid expected_side {expected_side!r}")
    if not isinstance(expected_targets, SkeletonTaskTargetSet):
        raise TypeError("expected_targets must be SkeletonTaskTargetSet")
    if use_mode not in ("sim", "physical"):
        raise ValueError("use_mode must be 'sim' or 'physical'")
    expected_urdf = _sha256(
        expected_urdf_sha256, "expected_urdf_sha256")
    expected_capture = _sha256(
        expected_capture_sha256, "expected_capture_sha256")
    if expected_targets.side != expected_side:
        raise ValueError("expected target side does not match expected_side")
    if not isinstance(expected_calibration, SkeletonTaskCalibration):
        raise TypeError("expected_calibration must be SkeletonTaskCalibration")
    validate_skeleton_task_calibration(expected_calibration)
    if expected_calibration.side != expected_side:
        raise ValueError("raw capture fit side does not match expected_side")
    if expected_targets.urdf_sha256 != expected_urdf:
        raise ValueError("expected targets do not match the active URDF")
    if artifact.calibration.side != expected_side:
        raise ValueError(
            f"calibration side is {artifact.calibration.side!r}, "
            f"expected {expected_side!r}")
    if artifact.urdf_sha256 != expected_urdf:
        raise ValueError("calibration URDF SHA-256 mismatch")
    if artifact.raw_capture_sha256 != expected_capture:
        raise ValueError("calibration raw capture SHA-256 mismatch")
    if artifact.target_manifest_json != expected_targets.manifest_json:
        raise ValueError("calibration target manifest content mismatch")
    validate_skeleton_task_calibration(artifact.calibration)
    validate_skeleton_task_target_binding(
        artifact.calibration, expected_targets)
    if artifact.calibration != expected_calibration:
        raise ValueError(
            "calibration content does not exactly match the verified raw capture")
    if use_mode == "physical":
        require_physical_skeleton_task_targets(expected_targets)


def _recompute_expected_from_capture(
    capture_run_dir,
    *,
    expected_side: str,
    expected_targets: SkeletonTaskTargetSet,
) -> tuple[str, SkeletonTaskCalibration]:
    """Rebuild every derived value from the canonical raw capture evidence."""
    if expected_side not in ("left", "right"):
        raise ValueError(f"invalid expected_side {expected_side!r}")
    if not isinstance(expected_targets, SkeletonTaskTargetSet):
        raise TypeError("expected_targets must be SkeletonTaskTargetSet")
    if expected_targets.side != expected_side:
        raise ValueError("expected target side does not match expected_side")
    manifest, phase_documents = load_capture_run(capture_run_dir)
    capture_sha256 = capture_manifest_sha256(manifest)
    if tuple(document.get("phase") for document in phase_documents) != (
            SKELETON_TASK_CAPTURE_PHASES):
        raise ValueError("raw capture phases are not in canonical order")
    windows = {}
    for document in phase_documents:
        phase = document["phase"]
        features = []
        for pair in document["pairs"]:
            frame = pair[expected_side]
            if frame.get("side") != expected_side:
                raise ValueError("raw capture contains a swapped glove side")
            landmarks = landmarks_from_sdk_positions(
                frame["positions"],
                side=expected_side,
                sensor_states=frame["sensor_states"],
            )
            features.append(skeleton_task_features_from_landmarks(landmarks))
        windows[phase] = tuple(features)
    calibration = fit_skeleton_task_calibration(
        side=expected_side,
        phase_windows=windows,
        thumb_targets_raw=expected_targets.thumb_targets_raw,
        contact_targets_raw=expected_targets.contact_targets_raw,
    )
    return capture_sha256, calibration


def _atomic_write(path: str, document: dict) -> None:
    parent = os.path.dirname(path)
    os.makedirs(parent, mode=0o700, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(
        prefix=f".{os.path.basename(path)}-", suffix=".tmp", dir=parent)
    descriptor_open = True
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            descriptor_open = False
            json.dump(
                document, stream, ensure_ascii=True, allow_nan=False,
                indent=2, sort_keys=True, separators=(",", ": "))
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        os.chmod(path, 0o600)
        directory_descriptor = os.open(
            parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(directory_descriptor)
        finally:
            os.close(directory_descriptor)
    finally:
        if descriptor_open:
            os.close(descriptor)
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass


def _read_owner_only_regular_file(path, *, directory_fd: int | None = None) -> bytes:
    """Read one stable regular-file snapshot and reject path substitution.

    ``lstat`` supplies the path-policy check while ``O_NOFOLLOW`` and the
    inode comparison bind the bytes to that check.  ``O_NONBLOCK`` prevents a
    hostile regular-file-to-FIFO race from blocking the loader before
    ``fstat`` can reject the replacement.
    """
    supplied = os.fspath(path)
    if directory_fd is None:
        open_path = os.path.abspath(supplied)
    else:
        if type(directory_fd) is not int or directory_fd < 0:
            raise ValueError("directory_fd must be an open directory descriptor")
        try:
            directory_metadata = os.fstat(directory_fd)
        except OSError as exc:
            raise ValueError("directory_fd is not open") from exc
        if not stat.S_ISDIR(directory_metadata.st_mode):
            raise ValueError("directory_fd must reference a directory")
        dirname = os.path.dirname(supplied)
        basename = os.path.basename(supplied)
        empty = b"" if isinstance(supplied, bytes) else ""
        dots = (b".", b"..") if isinstance(supplied, bytes) else (".", "..")
        if (os.path.isabs(supplied) or dirname != empty
                or basename in dots or basename != supplied):
            raise ValueError(
                "directory_fd calibration path must be one fixed basename")
        open_path = supplied
    try:
        if directory_fd is None:
            path_metadata = os.lstat(open_path)
        else:
            path_metadata = os.stat(
                open_path, dir_fd=directory_fd, follow_symlinks=False)
    except OSError as exc:
        raise ValueError(
            "skeleton task calibration file is missing or unreadable") from exc
    if stat.S_ISLNK(path_metadata.st_mode):
        raise ValueError("skeleton task calibration file must not be a symlink")
    if not stat.S_ISREG(path_metadata.st_mode):
        raise ValueError("skeleton task calibration path must be a regular file")

    flags = (
        os.O_RDONLY
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
    )
    try:
        if directory_fd is None:
            descriptor = os.open(open_path, flags)
        else:
            descriptor = os.open(open_path, flags, dir_fd=directory_fd)
    except OSError as exc:
        raise ValueError(
            "skeleton task calibration file changed or is a symlink") from exc
    try:
        opened_metadata = os.fstat(descriptor)
        if (not stat.S_ISREG(opened_metadata.st_mode)
                or (opened_metadata.st_dev, opened_metadata.st_ino) != (
                    path_metadata.st_dev, path_metadata.st_ino)):
            raise ValueError(
                "skeleton task calibration file changed while opening")
        mode = stat.S_IMODE(opened_metadata.st_mode)
        if mode != 0o600:
            raise ValueError(
                "skeleton task calibration file mode must be 0600, "
                f"got {mode:04o}")
        with os.fdopen(descriptor, "rb") as stream:
            descriptor = -1
            return stream.read()
    finally:
        if descriptor >= 0:
            os.close(descriptor)


def save_skeleton_task_calibration(
    artifact: SkeletonTaskCalibrationArtifact,
    path,
    *,
    expected_side: str,
    expected_urdf_sha256: str,
    expected_targets: SkeletonTaskTargetSet,
    expected_capture_run_dir,
    use_mode: str = "sim",
) -> None:
    """Re-fit raw evidence, validate dependencies, and atomically save."""
    if not isinstance(artifact, SkeletonTaskCalibrationArtifact):
        raise TypeError("artifact must be SkeletonTaskCalibrationArtifact")
    expected_capture_sha256, expected_calibration = (
        _recompute_expected_from_capture(
            expected_capture_run_dir,
            expected_side=expected_side,
            expected_targets=expected_targets,
        )
    )
    _verify_expected(
        artifact,
        expected_side=expected_side,
        expected_urdf_sha256=expected_urdf_sha256,
        expected_targets=expected_targets,
        expected_capture_sha256=expected_capture_sha256,
        expected_calibration=expected_calibration,
        use_mode=use_mode,
    )
    _atomic_write(os.path.abspath(os.fspath(path)), _artifact_to_dict(artifact))


def load_skeleton_task_calibration(
    path,
    *,
    expected_side: str,
    expected_urdf_sha256: str,
    expected_targets: SkeletonTaskTargetSet,
    expected_capture_run_dir,
    use_mode: str = "sim",
    expected_file_sha256: str | None = None,
    directory_fd: int | None = None,
) -> SkeletonTaskCalibrationArtifact:
    """Load one owner-only file and re-fit its exact raw-capture evidence.

    ``expected_file_sha256`` binds the single byte snapshot parsed here to an
    enclosing manifest such as the dual-hand bundle.  No second file read is
    used for either hashing or decoding.  An enclosing bundle may pass its
    still-open, already-verified ``directory_fd`` and one fixed basename so a
    path-name replacement cannot detach this file from the verified directory.
    """
    raw = _read_owner_only_regular_file(path, directory_fd=directory_fd)
    if expected_file_sha256 is not None:
        expected_file_sha = _sha256(
            expected_file_sha256, "expected_file_sha256")
        if hashlib.sha256(raw).hexdigest() != expected_file_sha:
            raise ValueError("skeleton task calibration file SHA-256 mismatch")
    try:
        document = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(
            f"skeleton task calibration is not valid JSON: {exc}") from exc
    artifact = _artifact_from_dict(document)
    expected_capture_sha256, expected_calibration = (
        _recompute_expected_from_capture(
            expected_capture_run_dir,
            expected_side=expected_side,
            expected_targets=expected_targets,
        )
    )
    _verify_expected(
        artifact,
        expected_side=expected_side,
        expected_urdf_sha256=expected_urdf_sha256,
        expected_targets=expected_targets,
        expected_capture_sha256=expected_capture_sha256,
        expected_calibration=expected_calibration,
        use_mode=use_mode,
    )
    return artifact
