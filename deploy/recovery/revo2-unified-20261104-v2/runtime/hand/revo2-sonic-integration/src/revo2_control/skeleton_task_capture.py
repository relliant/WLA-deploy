"""Fail-closed raw capture core for dual-glove natural-task calibration.

This module deliberately does not start the Virdyn SDK and has no CLI.  Its
input is :class:`glove_stream.DualGloveFramePair`, which is the proof that the
left and right snapshots came from one SDK callback.  It validates complete raw
frames, writes one atomic artifact per natural-task phase, and derives a stable
manifest hash for binding a later calibration fit to its exact evidence.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import math
import os
import secrets
import stat
from collections.abc import Iterable, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from .glove_landmarks import landmarks_from_sdk_positions
from .glove_stream import DualGloveFramePair
from .virdyn import HN, NODES_HAND
from .virdyn_frame_counter import (
    validate_virdyn_frame_index,
    validate_virdyn_dual_pair_gap,
    virdyn_frame_index_forward_delta,
)
from .virdyn_sensor_quality import (
    validate_mhand_pro_frame_continuity,
    validate_mhand_pro_quaternion_quality,
    validate_mhand_pro_sdk_landmarks,
    validate_mhand_pro_sensor_states,
)


SKELETON_TASK_CAPTURE_SCHEMA = "revo2.skeleton_task_capture.v1"
SKELETON_TASK_CAPTURE_VERSION = 1
SKELETON_TASK_CAPTURE_DIAGNOSTIC_SCHEMA = (
    "revo2.skeleton_task_capture_diagnostic.v1"
)
SKELETON_TASK_CAPTURE_PHASES = (
    "open",
    "fist",
    "thumb_index",
    "thumb_middle",
    "thumb_ring",
    "thumb_pinky",
    "thumb_palm",
)

MIN_PHASE_PAIR_COUNT = 30
MIN_PHASE_RECV_SPAN_NS = 800_000_000

_FEATURE_SOURCE = "sdk-position"
_PHASE_ARTIFACT = "phase"
_MANIFEST_ARTIFACT = "manifest"
_DIAGNOSTIC_ARTIFACT = "diagnostic"
_FAILED_DIAGNOSTIC_FILENAME = "failed-diagnostic.json"
_HAND_NODE_NAMES = tuple(
    name for name, _index in sorted(HN.items(), key=lambda item: item[1])
)
_SENSOR_STATE_NAMES = {
    0: "SS_NONE",
    1: "SS_Well",
    2: "SS_NoData",
    3: "SS_UnReady",
    4: "SS_BadMag",
}

_FRAME_FIELDS = (
    "side",
    "frame_index",
    "power",
    "frequency",
    "positions",
    "quaternions",
    "sensor_states",
    "is_update",
)
_PAIR_FIELDS = (
    "pair_sequence",
    "callback_index",
    "recv_monotonic_ns",
    "left",
    "right",
)
_PHASE_FIELDS = (
    "schema",
    "version",
    "artifact_type",
    "feature_source",
    "phase",
    "pair_count",
    "recv_span_ns",
    "pairs",
)
_MANIFEST_FIELDS = (
    "schema",
    "version",
    "artifact_type",
    "feature_source",
    "phase_order",
    "total_pair_count",
    "phases",
)
_MANIFEST_PHASE_FIELDS = (
    "phase",
    "file",
    "sha256",
    "pair_count",
    "recv_span_ns",
    "first_pair_sequence",
    "last_pair_sequence",
    "first_callback_index",
    "last_callback_index",
    "first_recv_monotonic_ns",
    "last_recv_monotonic_ns",
    "left_first_frame_index",
    "left_last_frame_index",
    "right_first_frame_index",
    "right_last_frame_index",
)

class SkeletonTaskCaptureError(ValueError):
    """Raw capture evidence is incomplete, stale, or geometrically invalid."""


def _exact_fields(document: Mapping[str, Any], expected, label: str) -> None:
    actual = set(document)
    wanted = set(expected)
    missing = sorted(wanted - actual)
    if missing:
        raise SkeletonTaskCaptureError(
            f"{label} is missing field(s): {', '.join(missing)}")
    unknown = sorted(actual - wanted)
    if unknown:
        raise SkeletonTaskCaptureError(
            f"{label} has unknown field(s): {', '.join(unknown)}")


def _nonnegative_int(value: Any, label: str) -> int:
    if type(value) is not int or value < 0:
        raise SkeletonTaskCaptureError(
            f"{label} must be a non-negative built-in int")
    return value


def _positive_int(value: Any, label: str) -> int:
    if type(value) is not int or value <= 0:
        raise SkeletonTaskCaptureError(
            f"{label} must be a positive built-in int")
    return value


def _finite_number(value: Any, label: str) -> float:
    if isinstance(value, bool):
        raise SkeletonTaskCaptureError(f"{label} values must be finite numbers")
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise SkeletonTaskCaptureError(
            f"{label} values must be finite numbers") from exc
    if not math.isfinite(number):
        raise SkeletonTaskCaptureError(f"{label} values must be finite numbers")
    return number


def _fixed_rows(value: Any, rows: int, columns: int, label: str) -> list[list[float]]:
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        raise SkeletonTaskCaptureError(
            f"{label} must contain {rows} rows of {columns} finite values")
    if len(value) != rows:
        raise SkeletonTaskCaptureError(
            f"{label} must contain {rows} rows, got {len(value)}")
    normalized = []
    for row_index, row in enumerate(value):
        if (isinstance(row, (str, bytes))
                or not isinstance(row, Sequence)
                or len(row) != columns):
            raise SkeletonTaskCaptureError(
                f"{label}[{row_index}] must contain {columns} finite values")
        normalized.append([
            _finite_number(component, label) for component in row
        ])
    return normalized


def _sensor_states(value: Any, label: str) -> list[int]:
    try:
        return list(validate_mhand_pro_sensor_states(
            value, label, allow_badmag=True))
    except ValueError as exc:
        raise SkeletonTaskCaptureError(str(exc)) from exc


def _diagnostic_sensor_states(value: Any, label: str) -> list[int]:
    """Copy raw SDK states without requiring the canonical sensor layout."""
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        raise SkeletonTaskCaptureError(
            f"{label} must contain {NODES_HAND} raw sensor states")
    if len(value) != NODES_HAND:
        raise SkeletonTaskCaptureError(
            f"{label} must contain {NODES_HAND} raw sensor states, got "
            f"{len(value)}")
    states = list(value)
    if not all(type(state) is int for state in states):
        raise SkeletonTaskCaptureError(
            f"{label} must contain built-in integer raw sensor states")
    return states


def _validate_sdk_geometry(
    positions: Sequence[Sequence[float]],
    sensor_states: Sequence[int],
    side: str,
    label: str,
) -> None:
    """Reject SDK geometry for which the landmark helper would use a fallback.

    ``landmarks_from_sdk_positions`` is authoritative for node/tip/scale
    construction, but its visualization-friendly palm basis has safe fallback
    axes.  Calibration evidence must instead fail closed when either raw palm
    direction is unobservable.
    """
    try:
        landmarks = landmarks_from_sdk_positions(
            positions, side=side, sensor_states=sensor_states)
    except (TypeError, ValueError) as exc:
        raise SkeletonTaskCaptureError(
            f"{label} has invalid sdk-position geometry: {exc}") from exc

    try:
        validate_mhand_pro_sdk_landmarks(positions, landmarks, label)
    except ValueError as exc:
        raise SkeletonTaskCaptureError(str(exc)) from exc


def _get_public(value: Any, field: str, label: str) -> Any:
    try:
        if isinstance(value, Mapping):
            return value[field]
        return getattr(value, field)
    except (KeyError, AttributeError) as exc:
        raise SkeletonTaskCaptureError(
            f"{label} is missing public field {field!r}") from exc


def _normalize_frame(
    frame: Any,
    *,
    expected_side: str,
    pair_recv_monotonic_ns: int,
    label: str,
) -> dict:
    if isinstance(frame, Mapping):
        _exact_fields(frame, _FRAME_FIELDS, label)

    side = _get_public(frame, "side", label)
    if side != expected_side:
        raise SkeletonTaskCaptureError(
            f"{label} side must be {expected_side!r}, got {side!r}")
    is_update = _get_public(frame, "is_update", label)
    if is_update is not True:
        raise SkeletonTaskCaptureError(
            f"{label}: both glove sides must be genuine updates")

    # Loaded phase records intentionally store the receiver timestamp once at
    # pair level. Live GloveFrame inputs must prove the same timestamp on both
    # sides before that redundancy is removed from the durable representation.
    if not isinstance(frame, Mapping):
        frame_recv = _nonnegative_int(
            _get_public(frame, "recv_monotonic_ns", label),
            f"{label} recv_monotonic_ns",
        )
        if frame_recv != pair_recv_monotonic_ns:
            raise SkeletonTaskCaptureError(
                f"{label} does not share its pair recv_monotonic_ns")

    try:
        frame_index = validate_virdyn_frame_index(
            _get_public(frame, "frame_index", label),
            f"{label} frame_index",
        )
    except ValueError as exc:
        raise SkeletonTaskCaptureError(str(exc)) from exc
    power = _finite_number(_get_public(frame, "power", label), f"{label} power")
    frequency = _positive_int(
        _get_public(frame, "frequency", label), f"{label} frequency")
    positions = _fixed_rows(
        _get_public(frame, "positions", label), NODES_HAND, 3,
        f"{label} positions")
    quaternions = _fixed_rows(
        _get_public(frame, "quaternions", label), NODES_HAND, 4,
        f"{label} quaternions")
    try:
        validate_mhand_pro_quaternion_quality(
            quaternions, f"{label} quaternions")
    except ValueError as exc:
        raise SkeletonTaskCaptureError(str(exc)) from exc
    states = _sensor_states(
        _get_public(frame, "sensor_states", label),
        f"{label} sensor_states")
    _validate_sdk_geometry(positions, states, expected_side, label)
    return {
        "side": expected_side,
        "frame_index": frame_index,
        "power": power,
        "frequency": frequency,
        "positions": positions,
        "quaternions": quaternions,
        "sensor_states": states,
        "is_update": True,
    }


def _normalize_pair_like(pair: Any, label: str) -> dict:
    if isinstance(pair, Mapping):
        _exact_fields(pair, _PAIR_FIELDS, label)
    pair_sequence = _nonnegative_int(
        _get_public(pair, "pair_sequence", label),
        f"{label} pair_sequence")
    callback_index = _nonnegative_int(
        _get_public(pair, "callback_index", label),
        f"{label} callback_index")
    recv_monotonic_ns = _nonnegative_int(
        _get_public(pair, "recv_monotonic_ns", label),
        f"{label} recv_monotonic_ns")
    left = _normalize_frame(
        _get_public(pair, "left", label),
        expected_side="left",
        pair_recv_monotonic_ns=recv_monotonic_ns,
        label=f"{label} left",
    )
    right = _normalize_frame(
        _get_public(pair, "right", label),
        expected_side="right",
        pair_recv_monotonic_ns=recv_monotonic_ns,
        label=f"{label} right",
    )
    return {
        "pair_sequence": pair_sequence,
        "callback_index": callback_index,
        "recv_monotonic_ns": recv_monotonic_ns,
        "left": left,
        "right": right,
    }


def _validate_pair_sequence(rows: Sequence[dict], phase: str) -> int:
    if len(rows) < MIN_PHASE_PAIR_COUNT:
        raise SkeletonTaskCaptureError(
            f"{phase} requires at least {MIN_PHASE_PAIR_COUNT} dual glove pairs")
    for index, (previous, current) in enumerate(zip(rows, rows[1:]), start=1):
        expected_pair_sequence = previous["pair_sequence"] + 1
        if current["pair_sequence"] != expected_pair_sequence:
            raise SkeletonTaskCaptureError(
                f"{phase} pair_sequence must be strictly consecutive (+1); "
                f"pair {index} has {current['pair_sequence']} after "
                f"{previous['pair_sequence']}")
        try:
            validate_virdyn_dual_pair_gap(
                previous["callback_index"],
                current["callback_index"],
                previous["recv_monotonic_ns"],
                current["recv_monotonic_ns"],
            )
        except ValueError as exc:
            raise SkeletonTaskCaptureError(
                f"{phase} pair {index} has an unsafe pair gap: {exc}") from exc
        for name, old, new in (
                ("left frame_index", previous["left"]["frame_index"],
                 current["left"]["frame_index"]),
                ("right frame_index", previous["right"]["frame_index"],
                 current["right"]["frame_index"])):
            try:
                virdyn_frame_index_forward_delta(old, new)
            except ValueError as exc:
                raise SkeletonTaskCaptureError(
                    f"{phase} {name} must advance modulo 256; pair {index} "
                    f"has {new} after {old}: {exc}") from exc
        for side in ("left", "right"):
            try:
                validate_mhand_pro_frame_continuity(
                    previous[side]["positions"],
                    previous[side]["quaternions"],
                    current[side]["positions"],
                    current[side]["quaternions"],
                    f"{phase} pair {index} {side}",
                )
            except ValueError as exc:
                raise SkeletonTaskCaptureError(str(exc)) from exc
    span = rows[-1]["recv_monotonic_ns"] - rows[0]["recv_monotonic_ns"]
    if span < MIN_PHASE_RECV_SPAN_NS:
        raise SkeletonTaskCaptureError(
            f"{phase} receive window must span at least 0.8 s; got "
            f"{span / 1_000_000_000:.6f} s")
    return span


def _phase_document(phase: str, rows: Sequence[dict]) -> dict:
    span = _validate_pair_sequence(rows, phase)
    return {
        "schema": SKELETON_TASK_CAPTURE_SCHEMA,
        "version": SKELETON_TASK_CAPTURE_VERSION,
        "artifact_type": _PHASE_ARTIFACT,
        "feature_source": _FEATURE_SOURCE,
        "phase": phase,
        "pair_count": len(rows),
        "recv_span_ns": span,
        "pairs": list(rows),
    }


def build_phase_capture(
    phase: str,
    pairs: Iterable[DualGloveFramePair],
) -> dict:
    """Validate and normalize one natural-task phase without writing it."""
    if phase not in SKELETON_TASK_CAPTURE_PHASES:
        raise SkeletonTaskCaptureError(f"unknown natural-task phase {phase!r}")
    if isinstance(pairs, (str, bytes)):
        raise TypeError("pairs must be an iterable of DualGloveFramePair")
    try:
        pair_values = tuple(pairs)
    except TypeError as exc:
        raise TypeError("pairs must be an iterable of DualGloveFramePair") from exc
    if len(pair_values) < MIN_PHASE_PAIR_COUNT:
        raise SkeletonTaskCaptureError(
            f"{phase} requires at least {MIN_PHASE_PAIR_COUNT} dual glove pairs")
    rows = []
    for index, pair in enumerate(pair_values):
        if not isinstance(pair, DualGloveFramePair):
            raise TypeError(
                f"{phase} pair {index} must be DualGloveFramePair")
        rows.append(_normalize_pair_like(pair, f"{phase} pair {index}"))
    return _phase_document(phase, rows)


def _diagnostic_frame(frame: Any, *, expected_side: str, label: str) -> dict:
    """Copy only raw quality evidence needed to diagnose a rejected phase."""
    side = _get_public(frame, "side", label)
    if side not in ("left", "right"):
        raise SkeletonTaskCaptureError(
            f"{label} side must be 'left' or 'right', got {side!r}")
    frame_index = _nonnegative_int(
        _get_public(frame, "frame_index", label), f"{label} frame_index")
    is_update = _get_public(frame, "is_update", label)
    if type(is_update) is not bool:
        raise SkeletonTaskCaptureError(
            f"{label} is_update must be a built-in bool")
    sensor_states = _diagnostic_sensor_states(
        _get_public(frame, "sensor_states", label),
        f"{label} sensor_states",
    )
    return {
        "reported_side": side,
        "expected_side": expected_side,
        "frame_index": frame_index,
        "is_update": is_update,
        "sensor_states": sensor_states,
    }


def _diagnostic_pair(pair: Any, label: str) -> dict:
    if not isinstance(pair, DualGloveFramePair):
        raise TypeError(f"{label} must be DualGloveFramePair")
    return {
        "pair_sequence": _nonnegative_int(
            _get_public(pair, "pair_sequence", label),
            f"{label} pair_sequence",
        ),
        "callback_index": _nonnegative_int(
            _get_public(pair, "callback_index", label),
            f"{label} callback_index",
        ),
        "recv_monotonic_ns": _nonnegative_int(
            _get_public(pair, "recv_monotonic_ns", label),
            f"{label} recv_monotonic_ns",
        ),
        "left": _diagnostic_frame(
            _get_public(pair, "left", label),
            expected_side="left",
            label=f"{label} left",
        ),
        "right": _diagnostic_frame(
            _get_public(pair, "right", label),
            expected_side="right",
            label=f"{label} right",
        ),
    }


def _sensor_state_distribution(rows: Sequence[dict], side: str) -> list[dict]:
    distributions = []
    for node_index in range(NODES_HAND):
        counts: dict[int, int] = {}
        for row in rows:
            state = row[side]["sensor_states"][node_index]
            counts[state] = counts.get(state, 0) + 1
        distributions.append({
            "node_index": node_index,
            "node_name": _HAND_NODE_NAMES[node_index],
            "counts": [
                {
                    "state": state,
                    "state_name": _SENSOR_STATE_NAMES.get(state, "UNKNOWN"),
                    "count": count,
                }
                for state, count in sorted(counts.items())
            ],
        })
    return distributions


def build_phase_capture_diagnostic(
    phase: str,
    pairs: Iterable[DualGloveFramePair],
    validation_error: BaseException,
) -> dict:
    """Build non-training evidence for one already-collected rejected phase.

    Unlike a phase artifact, this intentionally accepts non-Well sensor values
    and does not assert a loss-free sequence.  It never contains geometry or a
    manifest identity and therefore cannot be consumed by the offline fitter.
    """
    if phase not in SKELETON_TASK_CAPTURE_PHASES:
        raise SkeletonTaskCaptureError(f"unknown natural-task phase {phase!r}")
    if not isinstance(validation_error, BaseException):
        raise TypeError("validation_error must be an exception")
    if isinstance(pairs, (str, bytes)):
        raise TypeError("pairs must be an iterable of DualGloveFramePair")
    try:
        pair_values = tuple(pairs)
    except TypeError as exc:
        raise TypeError(
            "pairs must be an iterable of DualGloveFramePair") from exc
    if not pair_values:
        raise SkeletonTaskCaptureError(
            "cannot build a failed-phase diagnostic without collected pairs")
    rows = [
        _diagnostic_pair(pair, f"{phase} diagnostic pair {index}")
        for index, pair in enumerate(pair_values)
    ]
    return {
        "schema": SKELETON_TASK_CAPTURE_DIAGNOSTIC_SCHEMA,
        "version": SKELETON_TASK_CAPTURE_VERSION,
        "artifact_type": _DIAGNOSTIC_ARTIFACT,
        "feature_source": _FEATURE_SOURCE,
        "phase": phase,
        "validation_error": {
            "type": type(validation_error).__name__,
            "message": str(validation_error),
        },
        "pair_count": len(rows),
        "sensor_state_distribution": {
            "left": _sensor_state_distribution(rows, "left"),
            "right": _sensor_state_distribution(rows, "right"),
        },
        "pairs": rows,
    }


def validate_phase_capture(document: Any, *, expected_phase: str | None = None) -> dict:
    """Strictly validate a decoded phase artifact and return canonical data."""
    if not isinstance(document, Mapping):
        raise SkeletonTaskCaptureError("phase capture root must be an object")
    _exact_fields(document, _PHASE_FIELDS, "phase capture")
    if document["schema"] != SKELETON_TASK_CAPTURE_SCHEMA:
        raise SkeletonTaskCaptureError(
            f"unsupported capture schema {document['schema']!r}")
    if (type(document["version"]) is not int
            or document["version"] != SKELETON_TASK_CAPTURE_VERSION):
        raise SkeletonTaskCaptureError(
            f"unsupported capture version {document['version']!r}")
    if document["artifact_type"] != _PHASE_ARTIFACT:
        raise SkeletonTaskCaptureError("capture artifact_type must be 'phase'")
    if document["feature_source"] != _FEATURE_SOURCE:
        raise SkeletonTaskCaptureError("capture feature_source must be sdk-position")
    phase = document["phase"]
    if phase not in SKELETON_TASK_CAPTURE_PHASES:
        raise SkeletonTaskCaptureError(f"unknown natural-task phase {phase!r}")
    if expected_phase is not None and phase != expected_phase:
        raise SkeletonTaskCaptureError(
            f"expected phase {expected_phase}, got {phase}")
    pairs = document["pairs"]
    if type(pairs) is not list:
        raise SkeletonTaskCaptureError("phase capture pairs must be a list")
    rows = [
        _normalize_pair_like(pair, f"{phase} pair {index}")
        for index, pair in enumerate(pairs)
    ]
    canonical = _phase_document(phase, rows)
    if type(document["pair_count"]) is not int:
        raise SkeletonTaskCaptureError("pair_count must be a built-in int")
    if document["pair_count"] != canonical["pair_count"]:
        raise SkeletonTaskCaptureError("pair_count does not match pairs")
    if type(document["recv_span_ns"]) is not int:
        raise SkeletonTaskCaptureError("recv_span_ns must be a built-in int")
    if document["recv_span_ns"] != canonical["recv_span_ns"]:
        raise SkeletonTaskCaptureError(
            "recv_span_ns does not match pair receive timestamps")
    return canonical


def _canonical_json_bytes(document: Any) -> bytes:
    try:
        encoded = json.dumps(
            document,
            ensure_ascii=True,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        )
    except (TypeError, ValueError) as exc:
        raise SkeletonTaskCaptureError(
            f"capture document is not canonical JSON: {exc}") from exc
    return encoded.encode("utf-8") + b"\n"


_DIRECTORY_OPEN_FLAGS = (
    os.O_RDONLY
    | getattr(os, "O_CLOEXEC", 0)
    | getattr(os, "O_DIRECTORY", 0)
    | getattr(os, "O_NOFOLLOW", 0)
)
_REGULAR_OPEN_FLAGS = (
    os.O_RDONLY
    | getattr(os, "O_CLOEXEC", 0)
    | getattr(os, "O_NOFOLLOW", 0)
    | getattr(os, "O_NONBLOCK", 0)
)


def _absolute_run_path(run_dir: os.PathLike[str] | str) -> Path:
    try:
        supplied = os.fspath(run_dir)
    except TypeError as exc:
        raise TypeError("capture run path must be path-like") from exc
    if isinstance(supplied, bytes):
        supplied = os.fsdecode(supplied)
    return Path(os.path.abspath(supplied))


def _open_directory_without_symlinks(path: Path, *, create: bool) -> int:
    """Walk an absolute path with openat/O_NOFOLLOW and return its bound fd.

    Checking only the leaf with ``Path.is_symlink`` still follows a symlink in
    any ancestor and leaves a check/open race.  Keeping each parent fd open
    while opening the next component makes the final directory independent of
    later path-name replacement.
    """
    absolute = _absolute_run_path(path)
    descriptor = os.open(absolute.anchor, _DIRECTORY_OPEN_FLAGS)
    try:
        components = absolute.parts[1:]
        for component in components:
            created_here = False
            try:
                child = os.open(
                    component, _DIRECTORY_OPEN_FLAGS, dir_fd=descriptor)
            except FileNotFoundError:
                if not create:
                    raise SkeletonTaskCaptureError(
                        "capture run directory is missing or has a missing "
                        f"ancestor: {component!r}")
                try:
                    os.mkdir(component, mode=0o700, dir_fd=descriptor)
                    created_here = True
                except FileExistsError:
                    # A concurrent creator won the race.  The O_NOFOLLOW open
                    # below is still authoritative and rejects a symlink.
                    pass
                try:
                    child = os.open(
                        component, _DIRECTORY_OPEN_FLAGS, dir_fd=descriptor)
                except OSError as exc:
                    raise SkeletonTaskCaptureError(
                        "capture run path component changed while creating: "
                        f"{component!r}") from exc
            except OSError as exc:
                raise SkeletonTaskCaptureError(
                    "capture run path contains a symlink or non-directory "
                    f"component: {component!r}") from exc
            if created_here:
                # Only mutate directories created by this call.  An existing
                # leaf with the wrong mode is rejected unchanged below.
                os.fchmod(child, 0o700)
                os.fsync(child)
                os.fsync(descriptor)
            os.close(descriptor)
            descriptor = child
        metadata = os.fstat(descriptor)
        if not stat.S_ISDIR(metadata.st_mode):
            raise SkeletonTaskCaptureError(
                "capture run descriptor does not reference a directory")
        mode = stat.S_IMODE(metadata.st_mode)
        if mode != 0o700:
            raise SkeletonTaskCaptureError(
                f"capture run directory mode must be 0700, got {mode:04o}")
        return descriptor
    except BaseException:
        os.close(descriptor)
        raise


def _duplicate_bound_directory(directory_fd: int) -> int:
    if type(directory_fd) is not int or directory_fd < 0:
        raise ValueError("directory_fd must be an open directory descriptor")
    descriptor = -1
    try:
        # Open ``.`` relative to the caller-owned descriptor rather than
        # duplicating it.  This creates an independent open-file description
        # for this operation's flock while remaining bound to the same inode.
        descriptor = os.open(
            ".", _DIRECTORY_OPEN_FLAGS, dir_fd=directory_fd)
        metadata = os.fstat(descriptor)
    except OSError as exc:
        if descriptor >= 0:
            os.close(descriptor)
        raise SkeletonTaskCaptureError(
            "capture run directory descriptor is not open") from exc
    if not stat.S_ISDIR(metadata.st_mode):
        os.close(descriptor)
        raise SkeletonTaskCaptureError(
            "capture run directory descriptor must reference a directory")
    mode = stat.S_IMODE(metadata.st_mode)
    if mode != 0o700:
        os.close(descriptor)
        raise SkeletonTaskCaptureError(
            f"capture run directory mode must be 0700, got {mode:04o}")
    return descriptor


@contextmanager
def _bound_run_directory(
    run_dir: os.PathLike[str] | str,
    *,
    directory_fd: int | None,
    create: bool,
):
    """Yield one locked directory inode; never reopen it mid-operation.

    Every capture-run API uses the same advisory directory lock.  This makes
    phase replacement and manifest publication one serialized transaction:
    one caller cannot finalize between another caller's entry check and
    atomic phase publish.  Metadata and exact-entry checks remain authoritative
    against writers that do not participate in this API-level lock.
    """
    path = _absolute_run_path(run_dir)
    descriptor = (
        _open_directory_without_symlinks(path, create=create)
        if directory_fd is None
        else _duplicate_bound_directory(directory_fd)
    )
    locked = False
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX)
            locked = True
        except OSError as exc:
            raise SkeletonTaskCaptureError(
                "cannot lock capture run directory") from exc
        yield path, descriptor
        mode = stat.S_IMODE(os.fstat(descriptor).st_mode)
        if mode != 0o700:
            raise SkeletonTaskCaptureError(
                "capture run directory mode changed while operating")
    finally:
        if locked:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_UN)
            except OSError:
                # The operation has already failed closed.  This is an
                # independent open-file description, so closing it below also
                # releases the advisory lock.
                pass
        os.close(descriptor)


def _phase_path(run_dir: Path, phase: str) -> Path:
    return run_dir / _phase_filename(phase)


def _phase_filename(phase: str) -> str:
    return f"{SKELETON_TASK_CAPTURE_PHASES.index(phase):02d}-{phase}.json"


def _failed_diagnostic_path(run_dir: Path) -> Path:
    return run_dir / _FAILED_DIAGNOSTIC_FILENAME


_PHASE_FILENAMES = frozenset(
    _phase_filename(phase) for phase in SKELETON_TASK_CAPTURE_PHASES)
_KNOWN_CAPTURE_ENTRIES = frozenset({
    *_PHASE_FILENAMES,
    "manifest.json",
    _FAILED_DIAGNOSTIC_FILENAME,
})


def _capture_entries(directory_fd: int) -> set[str]:
    try:
        entries = set(os.listdir(directory_fd))
    except OSError as exc:
        raise SkeletonTaskCaptureError(
            "cannot enumerate bound capture run directory") from exc
    unknown = sorted(entries - _KNOWN_CAPTURE_ENTRIES)
    if unknown:
        raise SkeletonTaskCaptureError(
            "capture run contains unexpected entry/renamed diagnostic: "
            + ", ".join(unknown))
    return entries


def _require_exact_entries(
    directory_fd: int,
    expected: set[str] | frozenset[str],
    label: str,
) -> set[str]:
    entries = _capture_entries(directory_fd)
    wanted = set(expected)
    if entries != wanted:
        missing = sorted(wanted - entries)
        extra = sorted(entries - wanted)
        details = []
        if missing:
            details.append("missing: " + ", ".join(missing))
        if extra:
            details.append("unexpected: " + ", ".join(extra))
        raise SkeletonTaskCaptureError(
            f"{label} entries are not exact (" + "; ".join(details) + ")")
    return entries


def _reject_failed_run(entries: set[str]) -> None:
    if _FAILED_DIAGNOSTIC_FILENAME in entries:
        raise SkeletonTaskCaptureError(
            "capture run contains failed-diagnostic.json and must never be "
            "resumed or finalized")


def _new_temporary_name(target_name: str) -> str:
    return f".{target_name}.{os.getpid()}.{secrets.token_hex(12)}.tmp"


def _write_temporary_json(
    directory_fd: int,
    target_name: str,
    document: Any,
) -> str:
    payload = _canonical_json_bytes(document)
    temporary_name = _new_temporary_name(target_name)
    descriptor = os.open(
        temporary_name,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_NOFOLLOW", 0),
        0o600,
        dir_fd=directory_fd,
    )
    descriptor_open = True
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "wb") as stream:
            descriptor_open = False
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        return temporary_name
    except BaseException:
        try:
            os.unlink(temporary_name, dir_fd=directory_fd)
        except FileNotFoundError:
            pass
        raise
    finally:
        if descriptor_open:
            os.close(descriptor)


def _atomic_write_json_at(
    directory_fd: int,
    target_name: str,
    document: Any,
) -> None:
    temporary_name = _write_temporary_json(
        directory_fd, target_name, document)
    try:
        os.replace(
            temporary_name,
            target_name,
            src_dir_fd=directory_fd,
            dst_dir_fd=directory_fd,
        )
        os.fsync(directory_fd)
    finally:
        try:
            os.unlink(temporary_name, dir_fd=directory_fd)
        except FileNotFoundError:
            pass


def _atomic_create_json_at(
    directory_fd: int,
    target_name: str,
    document: Any,
) -> None:
    """Publish one owner-only file atomically without replacing evidence."""
    temporary_name = _write_temporary_json(
        directory_fd, target_name, document)
    temporary_present = True
    try:
        # A hard link is an atomic no-replace publish on the same filesystem.
        # It fails with FileExistsError rather than overwriting prior evidence.
        os.link(
            temporary_name,
            target_name,
            src_dir_fd=directory_fd,
            dst_dir_fd=directory_fd,
            follow_symlinks=False,
        )
        # Persist target publication and temporary-name removal in this order.
        # Fsyncing before unlink would allow a power loss immediately after a
        # successful return to resurrect the temporary directory entry, which
        # the exact-entry capture contract must then reject.
        os.unlink(temporary_name, dir_fd=directory_fd)
        temporary_present = False
        os.fsync(directory_fd)
    finally:
        if temporary_present:
            try:
                os.unlink(temporary_name, dir_fd=directory_fd)
            except FileNotFoundError:
                temporary_present = False
            else:
                temporary_present = False
                # A failure path must not leave a successfully removed temp
                # name only in volatile directory state.
                os.fsync(directory_fd)


def _read_owner_only_regular_file_at(
    directory_fd: int,
    filename: str,
    *,
    label: str,
) -> bytes:
    try:
        path_metadata = os.stat(
            filename, dir_fd=directory_fd, follow_symlinks=False)
    except OSError as exc:
        raise SkeletonTaskCaptureError(f"{label} is missing") from exc
    if stat.S_ISLNK(path_metadata.st_mode):
        raise SkeletonTaskCaptureError(f"{label} must not be a symlink")
    if not stat.S_ISREG(path_metadata.st_mode):
        raise SkeletonTaskCaptureError(f"{label} must be a regular file")
    try:
        descriptor = os.open(
            filename, _REGULAR_OPEN_FLAGS, dir_fd=directory_fd)
    except OSError as exc:
        raise SkeletonTaskCaptureError(
            f"{label} changed while opening") from exc
    try:
        opened_metadata = os.fstat(descriptor)
        if (not stat.S_ISREG(opened_metadata.st_mode)
                or (opened_metadata.st_dev, opened_metadata.st_ino) != (
                    path_metadata.st_dev, path_metadata.st_ino)):
            raise SkeletonTaskCaptureError(
                f"{label} changed while opening")
        mode = stat.S_IMODE(opened_metadata.st_mode)
        if mode != 0o600:
            raise SkeletonTaskCaptureError(
                f"{label} mode must be 0600, got {mode:04o}")
        with os.fdopen(descriptor, "rb") as stream:
            descriptor = -1
            raw = stream.read()
            final_metadata = os.fstat(stream.fileno())
            stable_fields = (
                "st_dev", "st_ino", "st_size", "st_mtime_ns", "st_ctime_ns")
            if (any(getattr(final_metadata, field) != getattr(
                    opened_metadata, field) for field in stable_fields)
                    or len(raw) != opened_metadata.st_size):
                raise SkeletonTaskCaptureError(
                    f"{label} changed while reading")
            return raw
    finally:
        if descriptor >= 0:
            os.close(descriptor)


def save_phase_capture_diagnostic(
    run_dir: os.PathLike[str] | str,
    phase: str,
    pairs: Iterable[DualGloveFramePair],
    validation_error: BaseException,
    *,
    directory_fd: int | None = None,
) -> Path:
    """Permanently mark a run failed and save quality-only raw evidence."""
    document = build_phase_capture_diagnostic(
        phase, pairs, validation_error)
    with _bound_run_directory(
            run_dir, directory_fd=directory_fd, create=True) as (
                directory, bound_fd):
        entries = _capture_entries(bound_fd)
        _reject_failed_run(entries)
        if "manifest.json" in entries:
            raise SkeletonTaskCaptureError(
                "cannot attach a failed-phase diagnostic to a finalized run")
        _present_phase_prefix(entries)
        target = _failed_diagnostic_path(directory)
        try:
            _atomic_create_json_at(
                bound_fd, _FAILED_DIAGNOSTIC_FILENAME, document)
        except FileExistsError as exc:
            raise SkeletonTaskCaptureError(
                "failed diagnostic already exists; capture run cannot be reused") \
                from exc
        _require_exact_entries(
            bound_fd,
            entries | {_FAILED_DIAGNOSTIC_FILENAME},
            "failed capture run",
        )
        return target


def load_phase_capture(
    path: os.PathLike[str] | str,
    *,
    expected_phase: str | None = None,
) -> dict:
    """Load one owner-only canonical phase file without trusting its contents."""
    phase_path = Path(os.path.abspath(os.fspath(path)))
    parent_fd = _open_directory_without_symlinks(
        phase_path.parent, create=False)
    try:
        return _load_phase_capture_at(
            parent_fd, phase_path.name, expected_phase=expected_phase)
    finally:
        os.close(parent_fd)


def _load_phase_capture_at(
    directory_fd: int,
    filename: str,
    *,
    expected_phase: str | None,
) -> dict:
    raw = _read_owner_only_regular_file_at(
        directory_fd, filename, label=f"phase capture {filename}")
    try:
        document = json.loads(raw.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise SkeletonTaskCaptureError(
            f"cannot read valid phase capture {filename}: {exc}") from exc
    canonical = validate_phase_capture(
        document, expected_phase=expected_phase)
    if raw != _canonical_json_bytes(canonical):
        raise SkeletonTaskCaptureError(
            f"phase capture {filename} is not canonical or was altered")
    return canonical


def _present_phase_prefix(entries: set[str]) -> list[str]:
    present = []
    saw_gap = False
    for phase in SKELETON_TASK_CAPTURE_PHASES:
        exists = _phase_filename(phase) in entries
        if exists and saw_gap:
            raise SkeletonTaskCaptureError(
                "capture phase files are not a contiguous canonical prefix")
        if exists:
            present.append(phase)
        else:
            saw_gap = True
    return present


def _enforce_across_phase_order(previous: dict, current: dict) -> None:
    old = previous["pairs"][-1]
    new = current["pairs"][0]
    comparisons = (
        ("pair_sequence", old["pair_sequence"], new["pair_sequence"]),
        ("callback_index", old["callback_index"], new["callback_index"]),
        ("recv_monotonic_ns", old["recv_monotonic_ns"],
         new["recv_monotonic_ns"]),
    )
    for name, previous_value, current_value in comparisons:
        if current_value <= previous_value:
            raise SkeletonTaskCaptureError(
                f"across phases {name} must be strictly increasing and unique; "
                f"got {current_value} after {previous_value}")
    # Raw vendor frame_index is only an 8-bit counter.  The operator-controlled
    # gap between phases can span more than one half-range or full wrap, so raw
    # values cannot prove cross-phase order.  The unbounded reader-owned fields
    # above are the authoritative ordering evidence.


def save_phase_capture(
    run_dir: os.PathLike[str] | str,
    phase: str,
    pairs: Iterable[DualGloveFramePair],
    *,
    replace_existing: bool = False,
    directory_fd: int | None = None,
) -> Path:
    """Validate and atomically save the next phase in canonical order.

    Recapture is deliberately limited to the newest phase, so replacing one
    phase can never invalidate already-recorded later evidence.
    """
    with _bound_run_directory(
            run_dir, directory_fd=directory_fd, create=True) as (
                directory, bound_fd):
        entries = _capture_entries(bound_fd)
        _reject_failed_run(entries)
        document = build_phase_capture(phase, pairs)
        completed = _present_phase_prefix(entries)
        if "manifest.json" in entries:
            raise SkeletonTaskCaptureError(
                "finalized capture run cannot be modified or recaptured")
        phase_index = SKELETON_TASK_CAPTURE_PHASES.index(phase)
        if replace_existing:
            if not completed or phase != completed[-1]:
                raise SkeletonTaskCaptureError(
                    "only the newest completed phase may be replaced")
        else:
            if phase_index != len(completed):
                expected = (
                    SKELETON_TASK_CAPTURE_PHASES[len(completed)]
                    if len(completed) < len(SKELETON_TASK_CAPTURE_PHASES)
                    else "<capture complete>"
                )
                raise SkeletonTaskCaptureError(
                    f"expected phase {expected}, got {phase}")

        if phase_index > 0:
            previous_phase = SKELETON_TASK_CAPTURE_PHASES[phase_index - 1]
            previous = _load_phase_capture_at(
                bound_fd,
                _phase_filename(previous_phase),
                expected_phase=previous_phase,
            )
            _enforce_across_phase_order(previous, document)

        target = _phase_path(directory, phase)
        try:
            if replace_existing:
                _atomic_write_json_at(bound_fd, target.name, document)
            else:
                _atomic_create_json_at(bound_fd, target.name, document)
        except FileExistsError as exc:
            raise SkeletonTaskCaptureError(
                f"capture phase {phase} already exists and was not replaced") \
                from exc
        _require_exact_entries(
            bound_fd, entries | {target.name}, "capture phase save")
        return target


def _build_capture_manifest_from_documents(
    directory: Path,
    documents: Sequence[dict],
) -> dict:
    """Build one manifest from one already-validated in-memory snapshot."""
    if (len(documents) != len(SKELETON_TASK_CAPTURE_PHASES)
            or tuple(document.get("phase") for document in documents)
            != SKELETON_TASK_CAPTURE_PHASES):
        raise SkeletonTaskCaptureError(
            "capture documents are not the complete canonical phase sequence")
    phase_entries = []
    total_pairs = 0
    previous = None
    for phase, document in zip(SKELETON_TASK_CAPTURE_PHASES, documents):
        path = _phase_path(directory, phase)
        if previous is not None:
            _enforce_across_phase_order(previous, document)
        previous = document
        first = document["pairs"][0]
        last = document["pairs"][-1]
        phase_entries.append({
            "phase": phase,
            "file": path.name,
            "sha256": hashlib.sha256(
                _canonical_json_bytes(document)).hexdigest(),
            "pair_count": document["pair_count"],
            "recv_span_ns": document["recv_span_ns"],
            "first_pair_sequence": first["pair_sequence"],
            "last_pair_sequence": last["pair_sequence"],
            "first_callback_index": first["callback_index"],
            "last_callback_index": last["callback_index"],
            "first_recv_monotonic_ns": first["recv_monotonic_ns"],
            "last_recv_monotonic_ns": last["recv_monotonic_ns"],
            "left_first_frame_index": first["left"]["frame_index"],
            "left_last_frame_index": last["left"]["frame_index"],
            "right_first_frame_index": first["right"]["frame_index"],
            "right_last_frame_index": last["right"]["frame_index"],
        })
        total_pairs += document["pair_count"]
    return {
        "schema": SKELETON_TASK_CAPTURE_SCHEMA,
        "version": SKELETON_TASK_CAPTURE_VERSION,
        "artifact_type": _MANIFEST_ARTIFACT,
        "feature_source": _FEATURE_SOURCE,
        "phase_order": list(SKELETON_TASK_CAPTURE_PHASES),
        "total_pair_count": total_pairs,
        "phases": phase_entries,
    }


def _build_capture_manifest_at(
    directory: Path,
    directory_fd: int,
) -> dict:
    entries = _capture_entries(directory_fd)
    _reject_failed_run(entries)
    completed = _present_phase_prefix(entries)
    if tuple(completed) != SKELETON_TASK_CAPTURE_PHASES:
        missing = SKELETON_TASK_CAPTURE_PHASES[len(completed)]
        raise SkeletonTaskCaptureError(
            f"cannot finalize capture before phase {missing}")
    expected_entries = set(_PHASE_FILENAMES)
    if "manifest.json" in entries:
        expected_entries.add("manifest.json")
    _require_exact_entries(
        directory_fd, expected_entries, "capture manifest input")
    documents = tuple(
        _load_phase_capture_at(
            directory_fd,
            _phase_filename(phase),
            expected_phase=phase,
        )
        for phase in SKELETON_TASK_CAPTURE_PHASES
    )
    if _capture_entries(directory_fd) != entries:
        raise SkeletonTaskCaptureError(
            "capture run directory entries changed while building manifest")
    return _build_capture_manifest_from_documents(directory, documents)


def build_capture_manifest(
    run_dir: os.PathLike[str] | str,
    *,
    directory_fd: int | None = None,
) -> dict:
    """Build a deterministic manifest after reading every phase exactly once."""
    with _bound_run_directory(
            run_dir, directory_fd=directory_fd, create=False) as (
                directory, bound_fd):
        return _build_capture_manifest_at(directory, bound_fd)


def capture_manifest_sha256(manifest: Mapping[str, Any]) -> str:
    """Return the stable raw-capture identity consumed by calibration IO."""
    if not isinstance(manifest, Mapping):
        raise TypeError("manifest must be a mapping")
    if manifest.get("schema") != SKELETON_TASK_CAPTURE_SCHEMA:
        raise SkeletonTaskCaptureError("manifest has unsupported capture schema")
    if manifest.get("artifact_type") != _MANIFEST_ARTIFACT:
        raise SkeletonTaskCaptureError("manifest artifact_type must be 'manifest'")
    return hashlib.sha256(_canonical_json_bytes(manifest)).hexdigest()


def write_capture_manifest(
    run_dir: os.PathLike[str] | str,
    *,
    directory_fd: int | None = None,
) -> tuple[Path, str]:
    """Atomically publish ``manifest.json`` and return its stable SHA-256."""
    with _bound_run_directory(
            run_dir, directory_fd=directory_fd, create=False) as (
                directory, bound_fd):
        entries = _capture_entries(bound_fd)
        if "manifest.json" in entries:
            raise SkeletonTaskCaptureError(
                "capture run is already finalized; manifest will not be "
                "overwritten")
        manifest = _build_capture_manifest_at(directory, bound_fd)
        digest = capture_manifest_sha256(manifest)
        target = directory / "manifest.json"
        try:
            _atomic_create_json_at(bound_fd, target.name, manifest)
        except FileExistsError as exc:
            raise SkeletonTaskCaptureError(
                "capture manifest appeared concurrently and will not be "
                "overwritten") from exc
        _require_exact_entries(
            bound_fd,
            set(_PHASE_FILENAMES) | {"manifest.json"},
            "finalized capture run",
        )
        return target, digest


def _validate_manifest_shape(document: Any) -> None:
    if not isinstance(document, Mapping):
        raise SkeletonTaskCaptureError("capture manifest root must be an object")
    _exact_fields(document, _MANIFEST_FIELDS, "capture manifest")
    if document["schema"] != SKELETON_TASK_CAPTURE_SCHEMA:
        raise SkeletonTaskCaptureError("manifest has unsupported capture schema")
    if (type(document["version"]) is not int
            or document["version"] != SKELETON_TASK_CAPTURE_VERSION):
        raise SkeletonTaskCaptureError(
            f"unsupported manifest version {document['version']!r}")
    if document["artifact_type"] != _MANIFEST_ARTIFACT:
        raise SkeletonTaskCaptureError("manifest artifact_type must be 'manifest'")
    if document["feature_source"] != _FEATURE_SOURCE:
        raise SkeletonTaskCaptureError("manifest feature_source must be sdk-position")
    if document["phase_order"] != list(SKELETON_TASK_CAPTURE_PHASES):
        raise SkeletonTaskCaptureError("manifest phase_order is not canonical")
    if type(document["total_pair_count"]) is not int:
        raise SkeletonTaskCaptureError(
            "manifest total_pair_count must be a built-in int")
    phase_entries = document["phases"]
    if type(phase_entries) is not list or len(phase_entries) != len(
            SKELETON_TASK_CAPTURE_PHASES):
        raise SkeletonTaskCaptureError(
            "manifest must contain all seven phase entries")
    for index, (phase, entry) in enumerate(zip(
            SKELETON_TASK_CAPTURE_PHASES, phase_entries)):
        if not isinstance(entry, Mapping):
            raise SkeletonTaskCaptureError(
                f"manifest phase entry {index} must be an object")
        _exact_fields(entry, _MANIFEST_PHASE_FIELDS,
                      f"manifest phase entry {index}")
        if entry["phase"] != phase:
            raise SkeletonTaskCaptureError(
                f"manifest phase entry {index} must be {phase}")


def load_capture_run(
    run_dir: os.PathLike[str] | str,
    *,
    directory_fd: int | None = None,
) -> tuple[dict, tuple[dict, ...]]:
    """Load a finalized run and re-prove every manifest/phase relationship.

    Both the manifest and phase files must be exact canonical bytes.  The
    manifest is then rebuilt from the seven validated phase documents and
    compared byte-for-byte, which verifies every stored per-phase SHA-256 and
    sequence summary before offline fitting receives any evidence.
    """
    with _bound_run_directory(
            run_dir, directory_fd=directory_fd, create=False) as (
                directory, bound_fd):
        expected_entries = set(_PHASE_FILENAMES) | {"manifest.json"}
        _require_exact_entries(
            bound_fd, expected_entries, "finalized capture run")
        raw_manifest = _read_owner_only_regular_file_at(
            bound_fd, "manifest.json", label="capture manifest")
        try:
            stored_manifest = json.loads(raw_manifest.decode("utf-8"))
        except (UnicodeError, json.JSONDecodeError) as exc:
            raise SkeletonTaskCaptureError(
                f"cannot read valid capture manifest: {exc}") from exc
        _validate_manifest_shape(stored_manifest)

        # Read each phase exactly once from the same bound directory inode.  The
        # same in-memory documents both rebuild the manifest and feed the fitter.
        phase_documents = tuple(
            _load_phase_capture_at(
                bound_fd,
                _phase_filename(phase),
                expected_phase=phase,
            )
            for phase in SKELETON_TASK_CAPTURE_PHASES
        )
        _require_exact_entries(
            bound_fd, expected_entries, "finalized capture run")
        rebuilt_manifest = _build_capture_manifest_from_documents(
            directory, phase_documents)
        canonical_rebuilt = _canonical_json_bytes(rebuilt_manifest)
        if raw_manifest != canonical_rebuilt:
            raise SkeletonTaskCaptureError(
                "stored manifest does not exactly match validated phase files")
        return rebuilt_manifest, phase_documents
