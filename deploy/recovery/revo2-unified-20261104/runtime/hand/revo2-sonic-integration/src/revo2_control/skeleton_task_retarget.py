"""Natural-task retargeting from a 20-node glove skeleton to Revo2 6-DoF.

The human thumb cannot be calibrated reliably as artificial ``V`` and ``B``
axes.  This module instead uses natural task evidence: open, fist, four
thumb-to-fingertip contacts, and thumb-to-palm.  Thumb output is interpolated on
a bounded rank-2 task manifold.  Contact overrides are local, mutually
exclusive supports with fist as an explicit negative class.

This module is pure: no SDK, GUI, serial, ROS, ZMQ, or physical-hand access.
"""
from __future__ import annotations

import math
import statistics
from dataclasses import dataclass
from typing import Mapping, Optional, Sequence, Tuple

import numpy as np

from .glove_landmarks import GloveLandmarks
from .skeleton_task_command import SKELETON_TASK_MODEL_COMMAND_MAX


FINGERS = ("index", "middle", "ring", "pinky")
THUMB_ANCHOR_PHASES = (
    "open",
    "thumb_index",
    "thumb_middle",
    "thumb_ring",
    "thumb_pinky",
    "thumb_palm",
)
REQUIRED_PHASES = (
    "open",
    "fist",
    "thumb_index",
    "thumb_middle",
    "thumb_ring",
    "thumb_pinky",
    "thumb_palm",
)
# Backwards-compatible local name for natural-task-v1 model-space coverage.
# Hardware consumers must use skeleton_task_command's explicit conversion.
COMMAND_MAX = SKELETON_TASK_MODEL_COMMAND_MAX

_TASK_DIMENSION = 13
_THUMB_SLICE = slice(0, 4)
_CURL_SLICE = slice(4, 8)
_DISTANCE_SLICE = slice(8, 12)
_PALM_INDEX = 12

_MIN_WINDOW_SAMPLES = 30
_MIN_FINGER_CURL_SPAN = 0.05
_MIN_THUMB_FEATURE_RANGE = 0.01
_FEATURE_SCALE_FLOOR = 1e-6
_SIGNAL_TO_NOISE = 6.0
_MAX_WINDOW_MAD = 0.04
_MAX_SCALE_RELATIVE_MAD = 0.03
_MAX_SCALE_RELATIVE_DEVIATION = 0.15
_MAX_PHASE_SUPPORT_RADIUS = 0.20
_SUPPORT_RADIUS_EPSILON = 0.01
_SUPPORT_SEPARATION_MARGIN = 0.05
_MIN_ANCHOR_SEPARATION = 0.08
# A full diagonal of the four normalized feature spans accommodates natural
# thumb motion beyond the narrow paths recorded during task calibration.
# This floor is used only by the explicitly relaxed diagnostic policy.
_RELAXED_THUMB_SUPPORT_RADIUS = 2.0
_MIN_CONTACT_DROP = 0.03
_MIN_CONTACT_MARGIN = 0.015
_THUMB_XYZ_ABS_LIMIT = 3.0
_MIN_ORTHOGONAL_RADIUS = 0.05
# Gross corruption bounds only; each runtime radius is still derived exactly
# from the verified capture evidence plus _SUPPORT_RADIUS_EPSILON.
_MAX_ORTHOGONAL_RADIUS = 1.0
_MIN_LOCAL_TUBE_RADIUS = 0.05
_MAX_LOCAL_TUBE_RADIUS = 0.5
_CONTACT_ACTIVE_CURL_TOLERANCE = 0.35
_CONTACT_DEBOUNCE_FRAMES = 3
_EXACT_ANCHOR_EPS = 1e-12


class SkeletonTaskCalibrationError(ValueError):
    """Natural task evidence is incomplete, unstable, or non-identifiable."""


class SkeletonTaskOutOfDomainError(RuntimeError):
    """A live feature is outside the calibrated thumb task support."""


def _finite_tuple(values, size: int, label: str) -> tuple:
    out = tuple(float(value) for value in values)
    if len(out) != size:
        raise ValueError(f"{label} must contain {size} values")
    if not all(math.isfinite(value) for value in out):
        raise ValueError(f"{label} values must be finite")
    return out


def _built_in_int_tuple(values, size: int, label: str) -> tuple:
    out = tuple(values)
    if len(out) != size or not all(type(value) is int for value in out):
        raise ValueError(f"{label} must contain {size} built-in integers")
    return out


@dataclass(frozen=True)
class SkeletonTaskFeatures:
    """Scale-free canonical geometry for one glove side.

    The 13-D task vector is ``thumb4 + curls4 + tip_distances4 + palm1``.
    Thumb4 is palm-frame wrist-to-thumb-tip ``(up,lateral,normal)`` divided by
    hand scale plus thumb-chain contraction.
    """

    side: str
    thumb: Tuple[float, float, float, float]
    finger_curl: Tuple[float, float, float, float]
    contact_distances: Tuple[float, float, float, float]
    thumb_palm_distance: float
    hand_scale_m: float

    def __post_init__(self) -> None:
        if self.side not in ("right", "left"):
            raise ValueError(f"invalid feature side {self.side!r}")
        thumb = _finite_tuple(self.thumb, 4, "thumb")
        if not 0.0 <= thumb[3] <= 1.0:
            raise ValueError("thumb contraction must be in [0, 1]")
        object.__setattr__(self, "thumb", thumb)
        curls = _finite_tuple(self.finger_curl, 4, "finger_curl")
        if not all(0.0 <= value <= 1.0 for value in curls):
            raise ValueError("finger_curl values must be in [0, 1]")
        object.__setattr__(self, "finger_curl", curls)
        distances = _finite_tuple(
            self.contact_distances, 4, "contact_distances")
        if not all(value >= 0.0 for value in distances):
            raise ValueError("contact_distances values must be nonnegative")
        object.__setattr__(self, "contact_distances", distances)
        palm = float(self.thumb_palm_distance)
        if not math.isfinite(palm) or palm < 0.0:
            raise ValueError("thumb_palm_distance must be finite and nonnegative")
        object.__setattr__(self, "thumb_palm_distance", palm)
        scale = float(self.hand_scale_m)
        if not math.isfinite(scale) or scale <= 0.0:
            raise ValueError("hand_scale_m must be finite and positive")
        object.__setattr__(self, "hand_scale_m", scale)

    @property
    def task_vector(self) -> Tuple[float, ...]:
        return (
            self.thumb + self.finger_curl + self.contact_distances
            + (self.thumb_palm_distance,)
        )


@dataclass(frozen=True)
class TaskEvidenceAnchor:
    phase: str
    role: str
    center: Tuple[float, ...]
    mad: Tuple[float, ...]
    support_radius: float
    curl_support_radius: float
    target_raw: Optional[Tuple[int, int]]
    sample_count: int

    def __post_init__(self) -> None:
        if self.phase not in REQUIRED_PHASES:
            raise ValueError(f"unknown task phase {self.phase!r}")
        expected_role = (
            "negative" if self.phase == "fist"
            else "contact" if self.phase.startswith("thumb_")
            and self.phase != "thumb_palm"
            else "palm" if self.phase == "thumb_palm"
            else "open"
        )
        if self.role != expected_role:
            raise ValueError(
                f"{self.phase} role must be {expected_role!r}")
        center = _finite_tuple(self.center, _TASK_DIMENSION, "anchor center")
        mad = _finite_tuple(self.mad, _TASK_DIMENSION, "anchor mad")
        if not all(value >= 0.0 for value in mad):
            raise ValueError("anchor mad values must be nonnegative")
        object.__setattr__(self, "center", center)
        object.__setattr__(self, "mad", mad)
        for name in ("support_radius", "curl_support_radius"):
            value = float(getattr(self, name))
            if not math.isfinite(value) or not 0.0 < value <= _MAX_PHASE_SUPPORT_RADIUS:
                raise ValueError(
                    f"{name} must be in (0, {_MAX_PHASE_SUPPORT_RADIUS}]")
            object.__setattr__(self, name, value)
        if self.phase == "fist":
            if self.target_raw is not None:
                raise ValueError("fist negative anchor must not have target_raw")
        else:
            target = _built_in_int_tuple(
                self.target_raw, 2, "anchor target_raw")
            if (not 0 <= target[0] <= COMMAND_MAX[0]
                    or not 0 <= target[1] <= COMMAND_MAX[1]):
                raise ValueError("anchor target_raw is outside Revo2 bounds")
            object.__setattr__(self, "target_raw", target)
        if type(self.sample_count) is not int or self.sample_count < _MIN_WINDOW_SAMPLES:
            raise ValueError(
                f"sample_count must be >= {_MIN_WINDOW_SAMPLES}")


# Backwards-compatible name for the uncommitted v1 prototype and IO imports.
ThumbTaskAnchor = TaskEvidenceAnchor


@dataclass(frozen=True)
class SkeletonTaskCalibration:
    side: str
    anchors: Tuple[TaskEvidenceAnchor, ...]
    task_feature_scale: Tuple[float, ...]
    thumb_feature_scale: Tuple[float, float, float, float]
    finger_open: Tuple[float, float, float, float]
    finger_fist: Tuple[float, float, float, float]
    finger_open_mad: Tuple[float, float, float, float]
    finger_fist_mad: Tuple[float, float, float, float]
    contact_reference: Tuple[float, float, float, float]
    contact_reference_mad: Tuple[float, float, float, float]
    contact_target_raw: Tuple[int, int, int, int]
    thumb_manifold_center: Tuple[float, float, float, float]
    thumb_manifold_basis: Tuple[Tuple[float, float, float, float], ...]
    thumb_evidence_orthogonal_max: float
    thumb_manifold_orthogonal_radius: float
    thumb_support_edges: Tuple[Tuple[int, int], ...]
    thumb_evidence_tube_max: float
    thumb_support_tube_radius: float

    def __post_init__(self) -> None:
        if self.side not in ("right", "left"):
            raise ValueError(f"invalid calibration side {self.side!r}")
        anchors = tuple(self.anchors)
        if tuple(anchor.phase for anchor in anchors) != REQUIRED_PHASES:
            raise ValueError("anchors must follow canonical natural-task order")
        object.__setattr__(self, "anchors", anchors)
        task_scale = _finite_tuple(
            self.task_feature_scale, _TASK_DIMENSION, "task_feature_scale")
        thumb_scale = _finite_tuple(
            self.thumb_feature_scale, 4, "thumb_feature_scale")
        if not all(value > 0.0 for value in task_scale + thumb_scale):
            raise ValueError("feature scales must be positive")
        object.__setattr__(self, "task_feature_scale", task_scale)
        object.__setattr__(self, "thumb_feature_scale", thumb_scale)
        for name in (
            "finger_open", "finger_fist", "finger_open_mad",
            "finger_fist_mad", "contact_reference",
            "contact_reference_mad",
        ):
            values = _finite_tuple(getattr(self, name), 4, name)
            if name in ("finger_open", "finger_fist") and not all(
                    0.0 <= value <= 1.0 for value in values):
                raise ValueError(f"{name} must be in [0, 1]")
            if (name.endswith("mad") or name == "contact_reference") and not all(
                    value >= 0.0 for value in values):
                raise ValueError(f"{name} values must be nonnegative")
            object.__setattr__(self, name, values)
        contact_targets = _built_in_int_tuple(
            self.contact_target_raw, 4, "contact_target_raw")
        if not all(0 <= value <= 1000 for value in contact_targets):
            raise ValueError("contact_target_raw values must be in [0, 1000]")
        object.__setattr__(self, "contact_target_raw", contact_targets)
        center = _finite_tuple(
            self.thumb_manifold_center, 4, "thumb_manifold_center")
        basis = tuple(
            _finite_tuple(row, 4, "thumb_manifold_basis row")
            for row in self.thumb_manifold_basis
        )
        if len(basis) != 2:
            raise ValueError("thumb_manifold_basis must contain exactly two rows")
        object.__setattr__(self, "thumb_manifold_center", center)
        object.__setattr__(self, "thumb_manifold_basis", basis)
        orthogonal = float(self.thumb_manifold_orthogonal_radius)
        tube = float(self.thumb_support_tube_radius)
        evidence_orthogonal = float(self.thumb_evidence_orthogonal_max)
        evidence_tube = float(self.thumb_evidence_tube_max)
        if (not math.isfinite(evidence_orthogonal)
                or not 0.0 <= evidence_orthogonal <= _MAX_ORTHOGONAL_RADIUS):
            raise ValueError("thumb evidence orthogonal maximum is unsafe")
        if (not math.isfinite(evidence_tube)
                or not 0.0 <= evidence_tube <= _MAX_LOCAL_TUBE_RADIUS):
            raise ValueError("thumb evidence tube maximum is unsafe")
        if not _MIN_ORTHOGONAL_RADIUS <= orthogonal <= _MAX_ORTHOGONAL_RADIUS:
            raise ValueError("thumb manifold orthogonal radius is unsafe")
        if not _MIN_LOCAL_TUBE_RADIUS <= tube <= _MAX_LOCAL_TUBE_RADIUS:
            raise ValueError("thumb support tube radius is unsafe")
        object.__setattr__(
            self, "thumb_manifold_orthogonal_radius", orthogonal)
        object.__setattr__(
            self, "thumb_evidence_orthogonal_max", evidence_orthogonal)
        object.__setattr__(self, "thumb_evidence_tube_max", evidence_tube)
        object.__setattr__(self, "thumb_support_tube_radius", tube)
        edges = tuple(tuple(edge) for edge in self.thumb_support_edges)
        expected_edges = tuple((0, index) for index in range(1, 6))
        if edges != expected_edges:
            raise ValueError("thumb support must be the canonical open-star graph")
        object.__setattr__(self, "thumb_support_edges", edges)

    def anchor(self, phase: str) -> TaskEvidenceAnchor:
        if phase not in REQUIRED_PHASES:
            raise ValueError(f"unknown phase {phase!r}")
        return self.anchors[REQUIRED_PHASES.index(phase)]

    @property
    def thumb_anchors(self) -> Tuple[TaskEvidenceAnchor, ...]:
        return tuple(self.anchor(phase) for phase in THUMB_ANCHOR_PHASES)


def _distance(a: Sequence[float], b: Sequence[float]) -> float:
    return math.hypot(*(float(x) - float(y) for x, y in zip(a, b)))


def _chain_contraction(points: Sequence[Sequence[float]]) -> float:
    if len(points) < 2:
        raise ValueError("chain contraction requires at least two points")
    path = sum(_distance(parent, child)
               for parent, child in zip(points, points[1:]))
    if not math.isfinite(path) or path <= 1e-12:
        raise ValueError("chain contraction requires nondegenerate geometry")
    return float(max(0.0, min(1.0, 1.0 - _distance(points[0], points[-1]) / path)))


def skeleton_task_features_from_landmarks(
    landmarks: GloveLandmarks,
) -> SkeletonTaskFeatures:
    scale = float(landmarks.hand_scale_m)
    joints = landmarks.joints
    thumb_tip = landmarks.vectors["thumb_tip_from_wrist_palm"]
    thumb = (
        float(thumb_tip[0]) / scale,
        float(thumb_tip[1]) / scale,
        float(thumb_tip[2]) / scale,
        _chain_contraction((
            joints["thumb_mcp"], joints["thumb_pip"],
            joints["thumb_dip"], joints["thumb_tip"],
        )),
    )
    curls = []
    distances = []
    for finger in FINGERS:
        curls.append(_chain_contraction((
            joints[f"{finger}_mcp"], joints[f"{finger}_pip"],
            joints[f"{finger}_dip"], joints[f"{finger}_tip"],
        )))
        distances.append(
            float(landmarks.distances[f"thumb_{finger}_tip_m"]) / scale)
    palm_points = (
        joints["wrist"], joints["index_mcp"], joints["middle_mcp"],
        joints["ring_mcp"], joints["pinky_mcp"],
    )
    palm_center = tuple(
        sum(point[axis] for point in palm_points) / len(palm_points)
        for axis in range(3)
    )
    return SkeletonTaskFeatures(
        side=landmarks.side,
        thumb=thumb,
        finger_curl=tuple(curls),
        contact_distances=tuple(distances),
        thumb_palm_distance=_distance(joints["thumb_tip"], palm_center) / scale,
        hand_scale_m=scale,
    )


def _component_median(rows: Sequence[Sequence[float]]) -> tuple:
    return tuple(float(statistics.median(column)) for column in zip(*rows))


def _component_mad(rows: Sequence[Sequence[float]], center: Sequence[float]) -> tuple:
    return tuple(float(statistics.median(
        abs(float(row[index]) - float(value)) for row in rows
    )) for index, value in enumerate(center))


@dataclass(frozen=True)
class _WindowSummary:
    center: tuple
    mad: tuple
    rows: tuple
    sample_count: int


def _summarize_window(
    side: str,
    phase: str,
    frames: Sequence[SkeletonTaskFeatures],
) -> _WindowSummary:
    values = tuple(frames)
    if len(values) < _MIN_WINDOW_SAMPLES:
        raise SkeletonTaskCalibrationError(
            f"{phase} requires at least {_MIN_WINDOW_SAMPLES} fresh samples")
    if any(row.side != side for row in values):
        raise SkeletonTaskCalibrationError(
            f"{phase} contains a frame from the wrong side")
    rows = tuple(row.task_vector for row in values)
    center = _component_median(rows)
    mad = _component_mad(rows, center)
    scales = tuple(row.hand_scale_m for row in values)
    scale_center = float(statistics.median(scales))
    scale_mad = float(statistics.median(
        abs(value - scale_center) for value in scales))
    scale_deviation = max(abs(value - scale_center) / scale_center for value in scales)
    if (max(mad) > _MAX_WINDOW_MAD
            or scale_mad / scale_center > _MAX_SCALE_RELATIVE_MAD
            or scale_deviation > _MAX_SCALE_RELATIVE_DEVIATION):
        raise SkeletonTaskCalibrationError(
            f"{phase} capture window is not stable enough")
    return _WindowSummary(center, mad, rows, len(rows))


def _validate_thumb_targets(values: Mapping[str, Sequence[int]]) -> dict:
    if set(values) != set(THUMB_ANCHOR_PHASES):
        missing = sorted(set(THUMB_ANCHOR_PHASES) - set(values))
        extra = sorted(set(values) - set(THUMB_ANCHOR_PHASES))
        raise SkeletonTaskCalibrationError(
            f"thumb target phases mismatch; missing={missing}, extra={extra}")
    result = {}
    for phase in THUMB_ANCHOR_PHASES:
        target = _built_in_int_tuple(values[phase], 2, f"{phase} target")
        if (not 0 <= target[0] <= COMMAND_MAX[0]
                or not 0 <= target[1] <= COMMAND_MAX[1]):
            raise SkeletonTaskCalibrationError(
                f"{phase} target is outside Revo2 bounds")
        result[phase] = target
    if result["open"] != (0, 0):
        raise SkeletonTaskCalibrationError("open thumb target must be (0, 0)")
    return result


def _validate_contact_targets(values: Mapping[str, int]) -> tuple:
    if set(values) != set(FINGERS):
        raise SkeletonTaskCalibrationError(
            "contact target fingers must match canonical four fingers")
    out = tuple(values[finger] for finger in FINGERS)
    if not all(
        type(value) is int and 0 <= value <= maximum
        for value, maximum in zip(out, COMMAND_MAX[2:])
    ):
        raise SkeletonTaskCalibrationError(
            "contact targets must be built-in integers within Revo2 bounds")
    return out


def _scales_from_summaries(summaries: Mapping[str, _WindowSummary]) -> tuple:
    scales = []
    for index in range(_TASK_DIMENSION):
        centers = [summaries[phase].center[index] for phase in REQUIRED_PHASES]
        noise = max(summaries[phase].mad[index] for phase in REQUIRED_PHASES)
        scales.append(max(
            max(centers) - min(centers),
            _SIGNAL_TO_NOISE * noise,
            _FEATURE_SCALE_FLOOR,
        ))
    return tuple(float(value) for value in scales)


def _scales_from_anchors(anchors: Sequence[TaskEvidenceAnchor]) -> tuple:
    scales = []
    for index in range(_TASK_DIMENSION):
        centers = [anchor.center[index] for anchor in anchors]
        noise = max(anchor.mad[index] for anchor in anchors)
        scales.append(max(
            max(centers) - min(centers),
            _SIGNAL_TO_NOISE * noise,
            _FEATURE_SCALE_FLOOR,
        ))
    return tuple(float(value) for value in scales)


def _stable_scaled_distance(
    values: Sequence[float],
    center: Sequence[float],
    scale: Sequence[float],
) -> float:
    deltas = []
    for value, reference, width in zip(values, center, scale):
        try:
            delta = (float(value) - float(reference)) / float(width)
        except OverflowError:
            return math.inf
        if not math.isfinite(delta):
            return math.inf
        deltas.append(delta)
    return math.hypot(*deltas)


def _build_anchor(
    phase: str,
    summary: _WindowSummary,
    scale: Sequence[float],
    target_raw: Optional[Tuple[int, int]],
) -> TaskEvidenceAnchor:
    support = max(
        _stable_scaled_distance(row, summary.center, scale)
        for row in summary.rows
    ) + _SUPPORT_RADIUS_EPSILON
    curl_scale = scale[_CURL_SLICE]
    curl_center = summary.center[_CURL_SLICE]
    curl_support = max(
        _stable_scaled_distance(row[_CURL_SLICE], curl_center, curl_scale)
        for row in summary.rows
    ) + _SUPPORT_RADIUS_EPSILON
    if support > _MAX_PHASE_SUPPORT_RADIUS or curl_support > _MAX_PHASE_SUPPORT_RADIUS:
        raise SkeletonTaskCalibrationError(
            f"{phase} local support is too wide; repeat a steadier capture")
    role = (
        "negative" if phase == "fist"
        else "contact" if phase.startswith("thumb_") and phase != "thumb_palm"
        else "palm" if phase == "thumb_palm"
        else "open"
    )
    return TaskEvidenceAnchor(
        phase=phase,
        role=role,
        center=summary.center,
        mad=summary.mad,
        support_radius=max(support, 1e-6),
        curl_support_radius=max(curl_support, 1e-6),
        target_raw=target_raw,
        sample_count=summary.sample_count,
    )


def _validate_local_supports(
    anchors: Sequence[TaskEvidenceAnchor],
    scale: Sequence[float],
) -> None:
    contacts = [anchor for anchor in anchors if anchor.role == "contact"]
    for contact in contacts:
        for other in anchors:
            if other is contact:
                continue
            separation = _stable_scaled_distance(
                contact.center, other.center, scale)
            required = (
                contact.support_radius + other.support_radius
                + _SUPPORT_SEPARATION_MARGIN
            )
            if separation <= required:
                raise SkeletonTaskCalibrationError(
                    f"{contact.phase} local support overlaps {other.phase}")


def _validate_finger_ranges(anchors: Sequence[TaskEvidenceAnchor]) -> None:
    open_anchor = anchors[0]
    fist_anchor = anchors[1]
    for index, finger in enumerate(FINGERS):
        slot = 4 + index
        span = fist_anchor.center[slot] - open_anchor.center[slot]
        noise = max(open_anchor.mad[slot], fist_anchor.mad[slot])
        if span < max(_MIN_FINGER_CURL_SPAN, _SIGNAL_TO_NOISE * noise):
            raise SkeletonTaskCalibrationError(
                f"{finger} open-to-fist skeleton span is too small or noisy")


def _validate_contact_geometry(anchors: Sequence[TaskEvidenceAnchor]) -> None:
    """Require labeled closing motion without trusting SDK tip coincidence.

    The mHand skeleton is useful for relative motion, but its thumb tip does
    not necessarily coincide with the touched fingertip (and the nearest
    rendered fingertip can be a different finger).  Natural-task labels are
    therefore authoritative.  Full 13-D local-support separation below still
    makes every contact phase mutually exclusive.
    """
    by_phase = {anchor.phase: anchor for anchor in anchors}
    open_anchor = by_phase["open"]
    for index, finger in enumerate(FINGERS):
        slot = 8 + index
        intended = by_phase[f"thumb_{finger}"]
        noise = max(
            open_anchor.mad[slot],
            *(by_phase[f"thumb_{name}"].mad[slot] for name in FINGERS),
        )
        if open_anchor.center[slot] - intended.center[slot] < max(
                _MIN_CONTACT_DROP, _SIGNAL_TO_NOISE * noise):
            raise SkeletonTaskCalibrationError(
                f"{finger} contact phase does not close its fingertip distance")
        margin = max(_MIN_CONTACT_MARGIN, _SIGNAL_TO_NOISE * noise)
        for other in FINGERS:
            if other == finger:
                continue
            other_anchor = by_phase[f"thumb_{other}"]
            if other_anchor.center[slot] - intended.center[slot] < margin:
                raise SkeletonTaskCalibrationError(
                    f"{finger} labeled distance is not separated from thumb_{other}")

    palm = by_phase["thumb_palm"]
    palm_noise = max(anchor.mad[_PALM_INDEX] for anchor in anchors)
    palm_margin = max(_MIN_CONTACT_DROP, _SIGNAL_TO_NOISE * palm_noise)
    if open_anchor.center[_PALM_INDEX] - palm.center[_PALM_INDEX] < palm_margin:
        raise SkeletonTaskCalibrationError(
            "thumb_palm phase does not close its palm-center distance")


def _canonical_basis_row(row: np.ndarray) -> tuple:
    values = np.asarray(row, dtype=float)
    pivot = int(np.argmax(np.abs(values)))
    if values[pivot] < 0.0:
        values = -values
    return tuple(float(value) for value in values)


@dataclass(frozen=True)
class _ThumbSupport:
    scale: tuple
    center: tuple
    basis: tuple
    evidence_orthogonal_max: float
    orthogonal_radius: float
    edges: tuple
    evidence_tube_max: float
    tube_radius: float


def _build_thumb_support(
    anchors: Sequence[TaskEvidenceAnchor],
    summaries: Optional[Mapping[str, _WindowSummary]] = None,
) -> _ThumbSupport:
    thumb_anchors = [
        anchors[REQUIRED_PHASES.index(phase)] for phase in THUMB_ANCHOR_PHASES
    ]
    scales = []
    for index in range(4):
        values = [anchor.center[index] for anchor in thumb_anchors]
        noise = max(anchor.mad[index] for anchor in thumb_anchors)
        scales.append(max(
            max(values) - min(values),
            _SIGNAL_TO_NOISE * noise,
            _MIN_THUMB_FEATURE_RANGE,
        ))
    normalized = np.asarray(
        [[anchor.center[index] / scales[index] for index in range(4)]
         for anchor in thumb_anchors],
        dtype=float,
    )
    pairwise = np.linalg.norm(
        normalized[:, None, :] - normalized[None, :, :], axis=2)
    upper = pairwise[np.triu_indices(len(thumb_anchors), k=1)]
    if float(np.min(upper)) < _MIN_ANCHOR_SEPARATION:
        raise SkeletonTaskCalibrationError(
            "thumb task anchors are not sufficiently separated")
    center = normalized.mean(axis=0)
    centered = normalized - center
    _u, singular, basis_rows = np.linalg.svd(centered, full_matrices=False)
    scaled_noise = max(math.hypot(*(
        anchor.mad[index] / scales[index] for index in range(4)
    )) for anchor in thumb_anchors)
    if (len(singular) < 2 or singular[1] <= _SIGNAL_TO_NOISE * scaled_noise):
        raise SkeletonTaskCalibrationError(
            "thumb task workspace has rank below two or noisy PC2")
    basis = np.asarray([
        _canonical_basis_row(basis_rows[0]),
        _canonical_basis_row(basis_rows[1]),
    ], dtype=float)
    edges = tuple((0, index) for index in range(1, 6))
    if summaries is None:
        evidence = normalized
    else:
        evidence = np.asarray([
            [row[index] / scales[index] for index in range(4)]
            for phase in REQUIRED_PHASES
            for row in summaries[phase].rows
        ], dtype=float)
    evidence_centered = evidence - center
    evidence_latent = evidence_centered @ basis.T
    evidence_orthogonal = float(np.max(np.linalg.norm(
        evidence_centered - evidence_latent @ basis, axis=1)))
    anchor_latent = centered @ basis.T
    evidence_tube = max(
        min(_point_segment_distance(
            point, anchor_latent[left], anchor_latent[right])
            for left, right in edges)
        for point in evidence_latent
    )
    anchor_residual = float(np.max(np.linalg.norm(
        centered - centered @ basis.T @ basis, axis=1)))
    orthogonal = max(
        _MIN_ORTHOGONAL_RADIUS,
        anchor_residual + _SIGNAL_TO_NOISE * scaled_noise,
        evidence_orthogonal + _SUPPORT_RADIUS_EPSILON,
    )
    if orthogonal > _MAX_ORTHOGONAL_RADIUS:
        raise SkeletonTaskCalibrationError(
            "thumb evidence requires an unsafe orthogonal support radius")
    tube = max(
        _MIN_LOCAL_TUBE_RADIUS,
        _SIGNAL_TO_NOISE * scaled_noise,
        evidence_tube + _SUPPORT_RADIUS_EPSILON,
    )
    if tube > _MAX_LOCAL_TUBE_RADIUS:
        raise SkeletonTaskCalibrationError(
            "thumb evidence requires an unsafe local tube radius")
    return _ThumbSupport(
        scale=tuple(float(value) for value in scales),
        center=tuple(float(value) for value in center),
        basis=tuple(tuple(float(value) for value in row) for row in basis),
        evidence_orthogonal_max=evidence_orthogonal,
        orthogonal_radius=float(orthogonal),
        edges=edges,
        evidence_tube_max=float(evidence_tube),
        tube_radius=float(tube),
    )


def fit_skeleton_task_calibration(
    *,
    side: str,
    phase_windows: Mapping[str, Sequence[SkeletonTaskFeatures]],
    thumb_targets_raw: Mapping[str, Sequence[int]],
    contact_targets_raw: Mapping[str, int],
) -> SkeletonTaskCalibration:
    if side not in ("right", "left"):
        raise SkeletonTaskCalibrationError(f"invalid side {side!r}")
    missing = [phase for phase in REQUIRED_PHASES if phase not in phase_windows]
    extra = sorted(set(phase_windows) - set(REQUIRED_PHASES))
    if missing or extra:
        raise SkeletonTaskCalibrationError(
            f"natural task phases mismatch; missing={missing}, extra={extra}")
    targets = _validate_thumb_targets(thumb_targets_raw)
    contact_targets = _validate_contact_targets(contact_targets_raw)
    summaries = {
        phase: _summarize_window(side, phase, phase_windows[phase])
        for phase in REQUIRED_PHASES
    }
    task_scale = _scales_from_summaries(summaries)
    anchors = tuple(_build_anchor(
        phase,
        summaries[phase],
        task_scale,
        None if phase == "fist" else targets[phase],
    ) for phase in REQUIRED_PHASES)
    _validate_finger_ranges(anchors)
    thumb_support = _build_thumb_support(anchors, summaries)
    _validate_contact_geometry(anchors)
    _validate_local_supports(anchors, task_scale)
    open_anchor = anchors[0]
    fist_anchor = anchors[1]
    contact_reference = tuple(
        anchors[2 + index].center[8 + index] for index in range(4))
    contact_reference_mad = tuple(
        anchors[2 + index].mad[8 + index] for index in range(4))
    calibration = SkeletonTaskCalibration(
        side=side,
        anchors=anchors,
        task_feature_scale=task_scale,
        thumb_feature_scale=thumb_support.scale,
        finger_open=open_anchor.center[_CURL_SLICE],
        finger_fist=fist_anchor.center[_CURL_SLICE],
        finger_open_mad=open_anchor.mad[_CURL_SLICE],
        finger_fist_mad=fist_anchor.mad[_CURL_SLICE],
        contact_reference=contact_reference,
        contact_reference_mad=contact_reference_mad,
        contact_target_raw=contact_targets,
        thumb_manifold_center=thumb_support.center,
        thumb_manifold_basis=thumb_support.basis,
        thumb_evidence_orthogonal_max=(
            thumb_support.evidence_orthogonal_max),
        thumb_manifold_orthogonal_radius=thumb_support.orthogonal_radius,
        thumb_support_edges=thumb_support.edges,
        thumb_evidence_tube_max=thumb_support.evidence_tube_max,
        thumb_support_tube_radius=thumb_support.tube_radius,
    )
    validate_skeleton_task_calibration(calibration)
    for phase in REQUIRED_PHASES:
        expected_contact = (
            phase.removeprefix("thumb_")
            if phase.startswith("thumb_") and phase != "thumb_palm"
            else None
        )
        for sample_index, feature in enumerate(phase_windows[phase]):
            try:
                candidate = classify_skeleton_task_contact(
                    calibration, feature)
                _apply_validated(
                    calibration, feature, active_contact=candidate)
            except (ValueError, OverflowError,
                    SkeletonTaskOutOfDomainError) as exc:
                raise SkeletonTaskCalibrationError(
                    f"{phase} sample {sample_index} is outside the fitted "
                    "runtime support; repeat that pose") from exc
            if candidate != expected_contact:
                raise SkeletonTaskCalibrationError(
                    f"{phase} sample {sample_index} does not satisfy its "
                    "unique contact/negative evidence contract")
    return calibration


def _point_segment_distance(point: np.ndarray, left: np.ndarray,
                            right: np.ndarray) -> float:
    delta = right - left
    denominator = float(np.dot(delta, delta))
    if denominator <= 1e-18:
        return float(np.linalg.norm(point - left))
    amount = float(np.dot(point - left, delta) / denominator)
    amount = max(0.0, min(1.0, amount))
    return float(np.linalg.norm(point - (left + amount * delta)))


def _thumb_latent_and_anchor_distances(
    calibration: SkeletonTaskCalibration,
    feature: SkeletonTaskFeatures,
    *,
    enforce_support: bool = True,
    support_radius_floor: float = 0.0,
) -> Tuple[np.ndarray, Tuple[float, ...]]:
    if any(abs(value) > _THUMB_XYZ_ABS_LIMIT for value in feature.thumb[:3]):
        raise SkeletonTaskOutOfDomainError(
            "thumb xyz exceeds the canonical geometry limit")
    normalized_values = []
    for value, width in zip(feature.thumb, calibration.thumb_feature_scale):
        try:
            normalized = value / width
        except OverflowError as exc:
            raise SkeletonTaskOutOfDomainError(
                "thumb feature cannot be normalized") from exc
        if not math.isfinite(normalized) or abs(normalized) > 1e6:
            raise SkeletonTaskOutOfDomainError(
                "thumb feature cannot be normalized safely")
        normalized_values.append(normalized)
    normalized = np.asarray(normalized_values, dtype=float)
    center = np.asarray(calibration.thumb_manifold_center, dtype=float)
    basis = np.asarray(calibration.thumb_manifold_basis, dtype=float)
    centered = normalized - center
    latent = basis @ centered
    residual = float(np.linalg.norm(centered - basis.T @ latent))
    if enforce_support and residual > max(
            calibration.thumb_manifold_orthogonal_radius, support_radius_floor):
        raise SkeletonTaskOutOfDomainError(
            "thumb feature exceeds the calibrated manifold residual")
    thumb_anchors = calibration.thumb_anchors
    anchor_normalized = np.asarray([
        [anchor.center[index] / calibration.thumb_feature_scale[index]
         for index in range(4)]
        for anchor in thumb_anchors
    ], dtype=float)
    anchor_latent = (anchor_normalized - center) @ basis.T
    edge_distance = min(_point_segment_distance(
        latent, anchor_latent[left], anchor_latent[right]
    ) for left, right in calibration.thumb_support_edges)
    if enforce_support and edge_distance > max(
            calibration.thumb_support_tube_radius, support_radius_floor):
        raise SkeletonTaskOutOfDomainError(
            "thumb feature is outside the calibrated local support tube")
    distances = tuple(float(np.linalg.norm(normalized - row))
                      for row in anchor_normalized)
    return latent, distances


def _thumb_membership(
    calibration: SkeletonTaskCalibration,
    feature: SkeletonTaskFeatures,
    *,
    enforce_support: bool = True,
) -> Tuple[float, ...]:
    _latent, distances = _thumb_latent_and_anchor_distances(
        calibration, feature, enforce_support=enforce_support)
    nearest = min(range(len(distances)), key=distances.__getitem__)
    if distances[nearest] <= _EXACT_ANCHOR_EPS:
        return tuple(1.0 if index == nearest else 0.0
                     for index in range(len(distances)))
    weights = tuple(1.0 / (distance * distance) for distance in distances)
    total = sum(weights)
    return tuple(value / total for value in weights)


def _round_half_up(value: float) -> int:
    return int(math.floor(float(value) + 0.5))


def _thumb_commands(
    calibration: SkeletonTaskCalibration,
    membership: Sequence[float],
) -> Tuple[int, int]:
    anchors = calibration.thumb_anchors
    return (
        min(COMMAND_MAX[0], max(0, _round_half_up(sum(
            weight * anchor.target_raw[0]
            for weight, anchor in zip(membership, anchors)
        )))),
        min(COMMAND_MAX[1], max(0, _round_half_up(sum(
            weight * anchor.target_raw[1]
            for weight, anchor in zip(membership, anchors)
        )))),
    )


def _finger_commands(
    calibration: SkeletonTaskCalibration,
    feature: SkeletonTaskFeatures,
) -> Tuple[int, int, int, int]:
    out = []
    for value, zero, full, maximum in zip(
            feature.finger_curl, calibration.finger_open,
            calibration.finger_fist, COMMAND_MAX[2:]):
        span = full - zero
        if span <= 0.0 or not math.isfinite(span):
            raise ValueError("calibration contains an invalid finger span")
        fraction = max(0.0, min(1.0, (value - zero) / span))
        out.append(min(
            maximum, max(0, _round_half_up(fraction * maximum))))
    return tuple(out)


def classify_skeleton_task_contact(
    calibration: SkeletonTaskCalibration,
    feature: SkeletonTaskFeatures,
) -> Optional[str]:
    """Return one unambiguous local contact candidate, otherwise ``None``."""
    vector = feature.task_vector
    fist = calibration.anchor("fist")
    fist_curl_distance = _stable_scaled_distance(
        vector[_CURL_SLICE], fist.center[_CURL_SLICE],
        calibration.task_feature_scale[_CURL_SLICE],
    )
    if fist_curl_distance <= fist.curl_support_radius:
        return None

    candidates = []
    for finger_index, finger in enumerate(FINGERS):
        anchor = calibration.anchor(f"thumb_{finger}")
        distance = _stable_scaled_distance(
            vector, anchor.center, calibration.task_feature_scale)
        if distance > anchor.support_radius:
            continue
        curl_span = (
            calibration.finger_fist[finger_index]
            - calibration.finger_open[finger_index]
        )
        curl_error = abs(
            feature.finger_curl[finger_index]
            - anchor.center[4 + finger_index]
        ) / curl_span
        if curl_error > _CONTACT_ACTIVE_CURL_TOLERANCE:
            continue
        candidates.append((finger, distance, anchor.support_radius))
    if len(candidates) != 1:
        return None
    return candidates[0][0]


def _contact_activation(
    calibration: SkeletonTaskCalibration,
    feature: SkeletonTaskFeatures,
    active_contact: str,
) -> float:
    anchor = calibration.anchor(f"thumb_{active_contact}")
    distance = _stable_scaled_distance(
        feature.task_vector, anchor.center, calibration.task_feature_scale)
    return max(0.0, min(1.0, 1.0 - distance / anchor.support_radius))


def _apply_validated(
    calibration: SkeletonTaskCalibration,
    feature: SkeletonTaskFeatures,
    *,
    active_contact: Optional[str],
    enforce_thumb_support: bool = True,
) -> Tuple[int, int, int, int, int, int]:
    membership = _thumb_membership(
        calibration, feature, enforce_support=enforce_thumb_support)
    thumb = _thumb_commands(calibration, membership)
    fingers = list(_finger_commands(calibration, feature))
    if active_contact is not None:
        if active_contact not in FINGERS:
            raise ValueError(f"invalid active_contact {active_contact!r}")
        index = FINGERS.index(active_contact)
        activation = _contact_activation(
            calibration, feature, active_contact)
        original = fingers[index]
        target = calibration.contact_target_raw[index]
        fingers[index] = min(1000, max(0, _round_half_up(
            (1.0 - activation) * original + activation * target)))
    output = thumb + tuple(fingers)
    if any(value < 0 or value > maximum
           for value, maximum in zip(output, COMMAND_MAX)):
        raise AssertionError("skeleton task mapping exceeded command bounds")
    return output


def validate_skeleton_task_calibration(
    calibration: SkeletonTaskCalibration,
) -> None:
    if not isinstance(calibration, SkeletonTaskCalibration):
        raise TypeError("calibration must be SkeletonTaskCalibration")
    anchors = calibration.anchors
    expected_task_scale = _scales_from_anchors(anchors)
    if any(not math.isclose(actual, expected, rel_tol=1e-12, abs_tol=1e-12)
           for actual, expected in zip(
               calibration.task_feature_scale, expected_task_scale)):
        raise SkeletonTaskCalibrationError(
            "task feature scale does not match anchor evidence")
    _validate_finger_ranges(anchors)
    thumb_support = _build_thumb_support(anchors)
    _validate_contact_geometry(anchors)
    _validate_local_supports(anchors, calibration.task_feature_scale)
    checks = (
        (calibration.thumb_feature_scale, thumb_support.scale),
        (calibration.thumb_manifold_center, thumb_support.center),
    )
    if any(any(not math.isclose(a, b, rel_tol=1e-12, abs_tol=1e-12)
               for a, b in zip(actual, expected))
           for actual, expected in checks):
        raise SkeletonTaskCalibrationError(
            "thumb manifold scale or center does not match anchor evidence")
    actual_basis = np.asarray(calibration.thumb_manifold_basis, dtype=float)
    expected_basis = np.asarray(thumb_support.basis, dtype=float)
    if not np.allclose(actual_basis, expected_basis, rtol=1e-12, atol=1e-12):
        raise SkeletonTaskCalibrationError(
            "thumb manifold basis does not match anchor evidence")
    if (calibration.thumb_evidence_orthogonal_max
            + 1e-12 < thumb_support.evidence_orthogonal_max
            or calibration.thumb_evidence_tube_max
            + 1e-12 < thumb_support.evidence_tube_max):
        raise SkeletonTaskCalibrationError(
            "thumb support evidence does not cover the anchor geometry")
    expected_orthogonal_radius = max(
        thumb_support.orthogonal_radius,
        calibration.thumb_evidence_orthogonal_max
        + _SUPPORT_RADIUS_EPSILON,
    )
    expected_tube_radius = max(
        thumb_support.tube_radius,
        calibration.thumb_evidence_tube_max + _SUPPORT_RADIUS_EPSILON,
    )
    if (not math.isclose(
            calibration.thumb_manifold_orthogonal_radius,
            expected_orthogonal_radius, rel_tol=1e-12, abs_tol=1e-12)
            or calibration.thumb_support_edges != thumb_support.edges
            or not math.isclose(
                calibration.thumb_support_tube_radius,
                expected_tube_radius, rel_tol=1e-12, abs_tol=1e-12)):
        raise SkeletonTaskCalibrationError(
            "thumb manifold support does not match anchor evidence")
    open_anchor = calibration.anchor("open")
    fist_anchor = calibration.anchor("fist")
    expected_vectors = (
        (calibration.finger_open, open_anchor.center[_CURL_SLICE]),
        (calibration.finger_fist, fist_anchor.center[_CURL_SLICE]),
        (calibration.finger_open_mad, open_anchor.mad[_CURL_SLICE]),
        (calibration.finger_fist_mad, fist_anchor.mad[_CURL_SLICE]),
        (calibration.contact_reference, tuple(
            calibration.anchor(f"thumb_{finger}").center[8 + index]
            for index, finger in enumerate(FINGERS))),
        (calibration.contact_reference_mad, tuple(
            calibration.anchor(f"thumb_{finger}").mad[8 + index]
            for index, finger in enumerate(FINGERS))),
    )
    if any(actual != expected for actual, expected in expected_vectors):
        raise SkeletonTaskCalibrationError(
            "derived finger/contact evidence does not match anchors")
    for phase in THUMB_ANCHOR_PHASES:
        anchor = calibration.anchor(phase)
        feature = SkeletonTaskFeatures(
            side=calibration.side,
            thumb=anchor.center[_THUMB_SLICE],
            finger_curl=anchor.center[_CURL_SLICE],
            contact_distances=anchor.center[_DISTANCE_SLICE],
            thumb_palm_distance=anchor.center[_PALM_INDEX],
            hand_scale_m=1.0,
        )
        candidate = classify_skeleton_task_contact(calibration, feature)
        output = _apply_validated(
            calibration, feature, active_contact=candidate)
        if output[:2] != anchor.target_raw:
            raise SkeletonTaskCalibrationError(
                f"{phase} thumb target is not reproduced")
        if anchor.role == "contact":
            finger = phase.removeprefix("thumb_")
            index = FINGERS.index(finger)
            if candidate != finger or output[2 + index] != calibration.contact_target_raw[index]:
                raise SkeletonTaskCalibrationError(
                    f"{phase} three-channel target is not reproduced")


def apply_skeleton_task_calibration(
    calibration: SkeletonTaskCalibration,
    feature: SkeletonTaskFeatures,
) -> Tuple[int, int, int, int, int, int]:
    """Stateless offline mapping; live code must use the debounced controller."""
    if feature.side != calibration.side:
        raise ValueError(
            f"feature side is {feature.side!r}, expected {calibration.side!r}")
    validate_skeleton_task_calibration(calibration)
    candidate = classify_skeleton_task_contact(calibration, feature)
    return _apply_validated(
        calibration, feature, active_contact=candidate)


class SkeletonTaskRetargetController:
    """Stateful live mapper with three-frame contact enter and safe switching."""

    def __init__(
        self,
        calibration: SkeletonTaskCalibration,
        *,
        enforce_thumb_support: bool = True,
    ) -> None:
        validate_skeleton_task_calibration(calibration)
        if type(enforce_thumb_support) is not bool:
            raise TypeError("enforce_thumb_support must be a built-in bool")
        self.calibration = calibration
        self.enforce_thumb_support = enforce_thumb_support
        self.active_contact: Optional[str] = None
        self._pending_contact: Optional[str] = None
        self._pending_count = 0
        self._switch_requires_none = False

    def reset(self) -> None:
        self.active_contact = None
        self._pending_contact = None
        self._pending_count = 0
        self._switch_requires_none = False

    def thumb_support_diagnostics(
        self, feature: SkeletonTaskFeatures, *, relaxed: bool = False,
    ) -> dict:
        """Report support without changing mapping, admission or controller state.

        Field natural-motion diagnostics use a wider envelope. The original
        calibration result remains visible, and strict callers keep the exact
        existing check. Neither policy certifies glove or physical pose accuracy.
        """
        if type(relaxed) is not bool:
            raise TypeError("relaxed must be a built-in bool")
        if feature.side != self.calibration.side:
            raise ValueError("controller feature side mismatch")
        try:
            _thumb_latent_and_anchor_distances(self.calibration, feature)
        except SkeletonTaskOutOfDomainError as exc:
            calibrated = {"status": "out_of_domain", "reason": str(exc)}
        else:
            calibrated = {"status": "in_domain", "reason": ""}
        if not relaxed:
            return calibrated
        try:
            _thumb_latent_and_anchor_distances(
                self.calibration, feature,
                support_radius_floor=_RELAXED_THUMB_SUPPORT_RADIUS,
            )
        except SkeletonTaskOutOfDomainError as exc:
            result = {"status": "out_of_domain", "reason": str(exc)}
        else:
            result = {"status": "in_domain", "reason": ""}
        result.update({
            "policy": "natural-motion-relaxed-v1",
            "normalized_radius_floor": _RELAXED_THUMB_SUPPORT_RADIUS,
            "calibrated_support": calibrated,
        })
        return result

    def update(
        self, feature: SkeletonTaskFeatures,
    ) -> Tuple[int, int, int, int, int, int]:
        if feature.side != self.calibration.side:
            self.reset()
            raise ValueError("controller feature side mismatch")
        try:
            candidate = classify_skeleton_task_contact(
                self.calibration, feature)
            # Domain validation is shared with thumb interpolation and therefore
            # occurs before any state is committed.
            _thumb_latent_and_anchor_distances(
                self.calibration,
                feature,
                enforce_support=self.enforce_thumb_support,
            )
        except Exception:
            self.reset()
            raise
        if candidate is None:
            self.active_contact = None
            self._pending_contact = None
            self._pending_count = 0
            self._switch_requires_none = False
        elif self.active_contact == candidate:
            self._pending_contact = None
            self._pending_count = 0
        elif self.active_contact is not None:
            self.active_contact = None
            self._pending_contact = None
            self._pending_count = 0
            self._switch_requires_none = True
        elif self._switch_requires_none:
            # The current frame is the required neutral output between contacts.
            self._switch_requires_none = False
        else:
            if self._pending_contact == candidate:
                self._pending_count += 1
            else:
                self._pending_contact = candidate
                self._pending_count = 1
            if self._pending_count >= _CONTACT_DEBOUNCE_FRAMES:
                self.active_contact = candidate
                self._pending_contact = None
                self._pending_count = 0
        return _apply_validated(
            self.calibration,
            feature,
            active_contact=self.active_contact,
            enforce_thumb_support=self.enforce_thumb_support,
        )


def limit_skeleton_task_command(
    previous: Sequence[int],
    requested: Sequence[int],
    *,
    max_delta: Sequence[int],
) -> Tuple[int, int, int, int, int, int]:
    old = tuple(previous)
    new = tuple(requested)
    delta = tuple(max_delta)
    if len(old) != 6 or len(new) != 6 or len(delta) != 6:
        raise ValueError("previous, requested, and max_delta must contain six values")
    for label, values in (("previous", old), ("requested", new)):
        if (not all(type(value) is int for value in values)
                or any(value < 0 or value > maximum
                       for value, maximum in zip(values, COMMAND_MAX))):
            raise ValueError(f"{label} command is outside Revo2 bounds")
    if not all(type(value) is int and value > 0 for value in delta):
        raise ValueError("max_delta must contain six positive integers")
    return tuple(
        max(0, min(maximum, max(before - step, min(before + step, after))))
        for before, after, step, maximum in zip(old, new, delta, COMMAND_MAX)
    )
