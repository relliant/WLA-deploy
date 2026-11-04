"""Fail-closed quality contract for the Virdyn mHand Pro glove skeleton."""
from __future__ import annotations

import math
from collections.abc import Sequence

from .virdyn import HN, NODES_HAND


SS_NONE = 0
SS_WELL = 1
SS_BAD_MAG = 4
SENSOR_STATE_NAMES = {
    0: "SS_NONE",
    1: "SS_Well",
    2: "SS_NoData",
    3: "SS_UnReady",
    4: "SS_BadMag",
}

# The vendor header defines SS_NONE as "no sensor configured at this node".
# Real mHand Pro streams from both gloves and every repository fixture agree on
# this exact eight-sensor layout; the remaining skeleton nodes are solved by
# the vendor and must retain SS_NONE rather than pretending to be sensors.
MHAND_PRO_SENSOR_NODE_NAMES = (
    "Hand",
    "ThumbFinger1",
    "ThumbFinger2",
    "IndexFinger1",
    "IndexFinger2",
    "MiddleFinger2",
    "RingFinger2",
    "PinkyFinger2",
)
MHAND_PRO_SENSOR_NODE_INDICES = tuple(
    HN[name] for name in MHAND_PRO_SENSOR_NODE_NAMES
)
_SENSOR_NODE_SET = frozenset(MHAND_PRO_SENSOR_NODE_INDICES)
MHAND_PRO_EXPECTED_SENSOR_STATES = tuple(
    SS_WELL if index in _SENSOR_NODE_SET else SS_NONE
    for index in range(NODES_HAND)
)

# Measured on preserved ``thumb_20260706T051341Z.jsonl`` (SHA256 starts
# ``ad2958c9``, 901 full GloveMocapData updates per side): the largest raw
# adjacent quaternion step was 66.30 degrees and the largest translation-only
# wrist-relative node step was 29.29 mm.  The wrist-local gates below replayed
# all 900 transitions per side.  These generous limits reject discontinuous
# skeleton corruption without treating normal fast motion as a fault;
# SS_BadMag never bypasses the numeric gates.
MHAND_PRO_MAX_ADJACENT_QUATERNION_DEGREES = 90.0
MHAND_PRO_MAX_ADJACENT_WRIST_RELATIVE_POSITION_M = 0.05
MHAND_PRO_MAX_QUATERNION_NORM_ERROR = 1e-3
MHAND_PRO_MIN_HAND_SCALE_M = 0.02
MHAND_PRO_MIN_PALM_AXIS_SCALE_FRACTION = 0.01


def _fixed_finite_rows(
        value: Sequence[Sequence[float]], rows: int, columns: int,
        label: str) -> tuple[tuple[float, ...], ...]:
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        raise ValueError(
            f"{label} must contain {rows} rows of {columns} finite values")
    if len(value) != rows:
        raise ValueError(f"{label} must contain {rows} rows, got {len(value)}")
    normalized = []
    for row_index, row in enumerate(value):
        if (isinstance(row, (str, bytes))
                or not isinstance(row, Sequence)
                or len(row) != columns):
            raise ValueError(
                f"{label}[{row_index}] must contain {columns} finite values")
        values = []
        for component in row:
            if isinstance(component, bool):
                raise ValueError(f"{label} must contain finite numbers")
            try:
                number = float(component)
            except (TypeError, ValueError, OverflowError) as exc:
                raise ValueError(f"{label} must contain finite numbers") from exc
            if not math.isfinite(number):
                raise ValueError(f"{label} must contain finite numbers")
            values.append(number)
        normalized.append(tuple(values))
    return tuple(normalized)


def validate_mhand_pro_sensor_states(
        value: Sequence[int], label: str = "sensor_states", *,
        allow_badmag: bool = False) -> tuple[int, ...]:
    """Return a valid mHand Pro state layout or raise ``ValueError``.

    ``SS_BadMag`` is only accepted at configured sensor nodes when the caller
    opts in.  Capture/live callers must additionally apply the quaternion and
    adjacent-frame continuity gates below; NoData, UnReady, unknown values and
    structural-node profile drift always remain hard failures.
    """
    if type(allow_badmag) is not bool:
        raise ValueError("allow_badmag must be a built-in bool")
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        raise ValueError(f"{label} must contain {NODES_HAND} sensor states")
    if len(value) != NODES_HAND:
        raise ValueError(
            f"{label} must contain {NODES_HAND} sensor states, got {len(value)}")
    states = tuple(value)
    if not all(type(state) is int for state in states):
        raise ValueError(f"{label} must contain built-in integer sensor states")
    for index, (actual, expected) in enumerate(
            zip(states, MHAND_PRO_EXPECTED_SENSOR_STATES)):
        accepted = (
            actual == expected
            or (allow_badmag and expected == SS_WELL and actual == SS_BAD_MAG)
        )
        if not accepted:
            node_name = next(
                name for name, node_index in HN.items() if node_index == index)
            actual_name = SENSOR_STATE_NAMES.get(actual, "UNKNOWN")
            expected_name = SENSOR_STATE_NAMES[expected]
            raise ValueError(
                f"{label}[{index}] {node_name} must be "
                f"{expected_name} ({expected}), got {actual_name} ({actual})")
    return states


def mhand_pro_badmag_node_indices(
        value: Sequence[int], label: str = "sensor_states") -> tuple[int, ...]:
    """Validate the opt-in profile and return configured BadMag node indices."""
    states = validate_mhand_pro_sensor_states(
        value, label, allow_badmag=True)
    return tuple(
        index for index in MHAND_PRO_SENSOR_NODE_INDICES
        if states[index] == SS_BAD_MAG
    )


def validate_mhand_pro_quaternion_quality(
        quaternions: Sequence[Sequence[float]],
        label: str = "quaternions",
) -> tuple[tuple[float, ...], ...]:
    """Require twenty finite, non-degenerate, near-unit SDK quaternions."""
    rows = _fixed_finite_rows(quaternions, NODES_HAND, 4, label)
    for index, quaternion in enumerate(rows):
        norm = math.sqrt(sum(component * component for component in quaternion))
        if abs(norm - 1.0) > MHAND_PRO_MAX_QUATERNION_NORM_ERROR:
            raise ValueError(
                f"{label}[{index}] norm {norm:.6f} is outside "
                f"1+/-{MHAND_PRO_MAX_QUATERNION_NORM_ERROR:g}")
    return rows


def _dot(a, b) -> float:
    return sum(left * right for left, right in zip(a, b))


def _cross(a, b):
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def _norm(value) -> float:
    return math.sqrt(_dot(value, value))


def _normalized_quaternion(value):
    norm = _norm(value)
    return tuple(component / norm for component in value)


def _quaternion_multiply(left, right):
    lw, lx, ly, lz = left
    rw, rx, ry, rz = right
    return (
        lw * rw - lx * rx - ly * ry - lz * rz,
        lw * rx + lx * rw + ly * rz - lz * ry,
        lw * ry - lx * rz + ly * rw + lz * rx,
        lw * rz + lx * ry - ly * rx + lz * rw,
    )


def _inverse_rotate_vector(quaternion, vector):
    w, x, y, z = _normalized_quaternion(quaternion)
    axis = (-x, -y, -z)
    twice_cross = tuple(2.0 * value for value in _cross(axis, vector))
    second_cross = _cross(axis, twice_cross)
    return tuple(
        vector[index] + w * twice_cross[index] + second_cross[index]
        for index in range(3)
    )


def _wrist_local_positions(positions, quaternions):
    wrist_position = positions[HN["Hand"]]
    wrist_quaternion = quaternions[HN["Hand"]]
    return tuple(
        _inverse_rotate_vector(
            wrist_quaternion,
            tuple(point[axis] - wrist_position[axis] for axis in range(3)),
        )
        for point in positions
    )


def _wrist_local_quaternions(quaternions):
    wrist = _normalized_quaternion(quaternions[HN["Hand"]])
    inverse_wrist = (wrist[0], -wrist[1], -wrist[2], -wrist[3])
    return tuple(
        _normalized_quaternion(_quaternion_multiply(
            inverse_wrist, _normalized_quaternion(quaternion)))
        for quaternion in quaternions
    )


def validate_mhand_pro_sdk_landmarks(
        positions: Sequence[Sequence[float]], landmarks,
        label: str = "sdk-position geometry") -> None:
    """Reject geometry for which canonical landmark code used a fallback."""
    nodes = _fixed_finite_rows(positions, NODES_HAND, 3, f"{label} positions")
    try:
        scale = float(landmarks.hand_scale_m)
        axes = (
            tuple(landmarks.palm.up),
            tuple(landmarks.palm.lateral),
            tuple(landmarks.palm.normal),
        )
        coplanarity_error = float(landmarks.palm.rms_coplanarity_err)
    except (AttributeError, TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{label} has malformed canonical landmarks") from exc
    if not math.isfinite(scale) or scale < MHAND_PRO_MIN_HAND_SCALE_M:
        raise ValueError(f"{label} has degenerate hand scale {scale!r}")

    wrist = nodes[HN["Hand"]]
    roots = tuple(
        nodes[HN[name]]
        for name in ("IndexFinger", "MiddleFinger", "RingFinger", "PinkyFinger")
    )
    root_mean = tuple(
        sum(point[axis] for point in roots) / len(roots)
        for axis in range(3)
    )
    palm_up = tuple(root_mean[axis] - wrist[axis] for axis in range(3))
    palm_up_norm = _norm(palm_up)
    raw_lateral = tuple(
        nodes[HN["PinkyFinger"]][axis]
        - nodes[HN["IndexFinger"]][axis]
        for axis in range(3)
    )
    if palm_up_norm > 0.0:
        projection = _dot(raw_lateral, palm_up) / (palm_up_norm ** 2)
        palm_lateral = tuple(
            raw_lateral[axis] - projection * palm_up[axis]
            for axis in range(3)
        )
    else:
        palm_lateral = (0.0, 0.0, 0.0)
    minimum_axis = max(
        1e-6, MHAND_PRO_MIN_PALM_AXIS_SCALE_FRACTION * scale)
    if palm_up_norm < minimum_axis or _norm(palm_lateral) < minimum_axis:
        raise ValueError(f"{label} has degenerate palm basis")
    if (not all(all(math.isfinite(component) for component in axis)
                for axis in axes)
            or not all(abs(_norm(axis) - 1.0) <= 1e-6 for axis in axes)
            or any(abs(_dot(axes[i], axes[j])) > 1e-6
                   for i in range(3) for j in range(i + 1, 3))
            or abs(abs(_dot(_cross(axes[0], axes[1]), axes[2])) - 1.0) > 1e-6
            or not math.isfinite(coplanarity_error)):
        raise ValueError(f"{label} has invalid canonical palm basis")


def validate_mhand_pro_frame_continuity(
        previous_positions: Sequence[Sequence[float]],
        previous_quaternions: Sequence[Sequence[float]],
        positions: Sequence[Sequence[float]],
        quaternions: Sequence[Sequence[float]],
        label: str = "glove frame",
) -> None:
    """Reject impossible adjacent orientation or hand-shape discontinuities."""
    previous_p = _fixed_finite_rows(
        previous_positions, NODES_HAND, 3, f"{label} previous positions")
    current_p = _fixed_finite_rows(
        positions, NODES_HAND, 3, f"{label} positions")
    previous_q = validate_mhand_pro_quaternion_quality(
        previous_quaternions, f"{label} previous quaternions")
    current_q = validate_mhand_pro_quaternion_quality(
        quaternions, f"{label} quaternions")

    previous_local_p = _wrist_local_positions(previous_p, previous_q)
    current_local_p = _wrist_local_positions(current_p, current_q)
    for index, (old_relative, new_relative) in enumerate(
            zip(previous_local_p, current_local_p)):
        distance = math.sqrt(sum(
            (new_relative[axis] - old_relative[axis]) ** 2
            for axis in range(3)
        ))
        if distance > MHAND_PRO_MAX_ADJACENT_WRIST_RELATIVE_POSITION_M:
            raise ValueError(
                f"{label} positions[{index}] wrist-relative step "
                f"{distance:.6f} m exceeds "
                f"{MHAND_PRO_MAX_ADJACENT_WRIST_RELATIVE_POSITION_M:.3f} m")

    previous_local_q = _wrist_local_quaternions(previous_q)
    current_local_q = _wrist_local_quaternions(current_q)
    for index, (old_quaternion, new_quaternion) in enumerate(
            zip(previous_local_q, current_local_q)):
        dot = abs(sum(
            old_component * new_component
            for old_component, new_component in zip(
                old_quaternion, new_quaternion)
        ))
        angle_degrees = math.degrees(
            2.0 * math.acos(max(-1.0, min(1.0, dot))))
        if angle_degrees > MHAND_PRO_MAX_ADJACENT_QUATERNION_DEGREES:
            raise ValueError(
                f"{label} quaternions[{index}] step "
                f"{angle_degrees:.3f} deg exceeds "
                f"{MHAND_PRO_MAX_ADJACENT_QUATERNION_DEGREES:.1f} deg")
