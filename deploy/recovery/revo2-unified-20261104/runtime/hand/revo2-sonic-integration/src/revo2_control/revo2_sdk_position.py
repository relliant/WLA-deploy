"""SDK position[20][3] to Revo2 joint-angle and command mapping."""
from __future__ import annotations

import math
from typing import Dict, List, Tuple

import numpy as np

from .hand_calibration_constants import _MIN_THUMB_OPP_SWING_RAD
from .revo2_joint_mapping import (
    _default_limits,
    _side_finger_slot_joints,
    _side_thumb_flex_joints,
    _side_thumb_opp_joint,
    revo2_positions_from_angles,
)
from .glove_node_indices import (
    _GLOVE_FINGER_BASE,
    _GLOVE_HAND,
    _GLOVE_THUMB_BASE,
)

_SDK_POSITION_CURL_DEADZONE = 0.10
_SDK_POSITION_CURL_GAIN = 0.65
_SDK_POSITION_THUMB_CURL_GAIN = 0.95
_SDK_POSITION_OPP_REST_BY_SIDE = {"right": -0.78, "left": -0.78}
_SDK_POSITION_OPP_GAIN_BY_SIDE = {"right": 1.05, "left": 1.05}
_SDK_POSITION_MIN_OPP_SWING_RAD = 0.05


def _sdk_position_nodes(frame) -> np.ndarray:
    positions = getattr(frame, "positions", None)
    if positions is None:
        positions = getattr(frame, "position", None)
    if positions is None:
        raise ValueError("SDK position source requires position[20][3]")
    try:
        n = len(positions)
    except TypeError as exc:
        raise ValueError("SDK position source requires position[20][3]") from exc
    if n != 20:
        raise ValueError(
            f"SDK position source requires position[20][3], got {n} entries")
    arr = np.asarray(positions, dtype=float)
    if arr.shape != (20, 3):
        raise ValueError(
            f"SDK position source requires position[20][3], got {arr.shape}")
    return arr


def _unit_vec(v: np.ndarray) -> np.ndarray:
    n = float(np.linalg.norm(v))
    if n < 1e-12 or not math.isfinite(n):
        return np.array([0.0, 0.0, 1.0], dtype=float)
    return np.asarray(v, dtype=float) / n


def _angle_between(a: np.ndarray, b: np.ndarray) -> float:
    na = float(np.linalg.norm(a))
    nb = float(np.linalg.norm(b))
    if na < 1e-12 or nb < 1e-12:
        return 0.0
    c = float(np.dot(a, b) / (na * nb))
    return float(math.acos(max(-1.0, min(1.0, c))))


def _sdk_position_palm_axes(nodes: np.ndarray, side: str) -> Tuple[np.ndarray, np.ndarray]:
    if side not in ("left", "right"):
        raise ValueError(f"side must be 'left' or 'right', got {side!r}")
    wrist = nodes[_GLOVE_HAND]
    knuckles = nodes[[
        _GLOVE_FINGER_BASE["index"],
        _GLOVE_FINGER_BASE["middle"],
        _GLOVE_FINGER_BASE["ring"],
        _GLOVE_FINGER_BASE["pinky"],
    ]]
    up = _unit_vec(knuckles.mean(axis=0) - wrist)
    lateral = nodes[_GLOVE_FINGER_BASE["pinky"]] - nodes[_GLOVE_FINGER_BASE["index"]]
    lateral = lateral - np.dot(lateral, up) * up
    lateral = _unit_vec(lateral)
    # This vector is anatomical index->pinky.  It already mirrors in world
    # coordinates when the physical hand mirrors; flipping it again for the
    # left hand inverted the canonical azimuth and then a negative gain
    # inverted it a second time.  That made identical poses hit opposite
    # ThumbAux endpoints.  Keep this palm-local convention identical by side.
    return up, lateral


def sdk_position_thumb_opposition_azimuth(frame, side: str = "right") -> float:
    """Thumb opposition azimuth from SDK position[20][3]."""
    nodes = _sdk_position_nodes(frame)
    up, lateral = _sdk_position_palm_axes(nodes, side)
    v = nodes[_GLOVE_THUMB_BASE + 2] - nodes[_GLOVE_HAND]
    if float(np.linalg.norm(v)) < 1e-12:
        return 0.0
    return float(math.atan2(float(np.dot(v, lateral)), float(np.dot(v, up))))


def _sdk_position_chain_curl(nodes: np.ndarray, base: int) -> float:
    seg0 = nodes[base + 1] - nodes[base]
    seg1 = nodes[base + 2] - nodes[base + 1]
    seg2 = nodes[base + 3] - nodes[base + 2]
    return _angle_between(seg0, seg1) + _angle_between(seg1, seg2)


def _sdk_position_thumb_curl(nodes: np.ndarray) -> float:
    seg0 = nodes[_GLOVE_THUMB_BASE + 1] - nodes[_GLOVE_THUMB_BASE]
    seg1 = nodes[_GLOVE_THUMB_BASE + 2] - nodes[_GLOVE_THUMB_BASE + 1]
    return _angle_between(seg0, seg1)


def sdk_position_raw_curls(frame, side: str = "right") -> Dict[str, float]:
    """Raw SDK-position curl scalars keyed by Revo2 joint name."""
    nodes = _sdk_position_nodes(frame)
    out: Dict[str, float] = {}
    thumb_raw = _sdk_position_thumb_curl(nodes)
    for jn in _side_thumb_flex_joints(side):
        out[jn] = thumb_raw
    for finger, slot in (("index", 2), ("middle", 3), ("ring", 4), ("pinky", 5)):
        raw = _sdk_position_chain_curl(nodes, _GLOVE_FINGER_BASE[finger])
        prox, dist = _side_finger_slot_joints(side)[slot]
        out[prox] = raw
        out[dist] = raw
    return out


def _sdk_position_has_rest_calibration(calibration) -> bool:
    if calibration is None:
        return False
    if not bool(getattr(calibration, "has_sdk_position_rest", False)):
        return False
    zero_map = getattr(calibration, "sdk_position_finger_zero_rad", {}) or {}
    rest = getattr(calibration, "sdk_position_rest_az_rad", None)
    return bool(zero_map) and rest is not None and math.isfinite(float(rest))


def _sdk_position_has_full_opposition_calibration(calibration) -> bool:
    if calibration is None:
        return False
    if not bool(getattr(calibration, "has_sdk_position_full_opposition", False)):
        return False
    if not _sdk_position_has_rest_calibration(calibration):
        return False
    full = getattr(calibration, "sdk_position_full_opp_az_rad", None)
    rest = getattr(calibration, "sdk_position_rest_az_rad", None)
    if full is None or rest is None:
        return False
    span = float(full) - float(rest)
    return math.isfinite(span) and abs(span) >= _SDK_POSITION_MIN_OPP_SWING_RAD


def sdk_position_rest_calibration_healthy(calibration) -> bool:
    return (
        bool(getattr(calibration, "_has_rest", False))
        and bool(getattr(calibration, "_has_sdk_position_rest", False))
        and bool(getattr(calibration, "sdk_position_finger_zero_rad", {}) or {})
        and math.isfinite(float(
            getattr(calibration, "sdk_position_rest_az_rad", 0.0)))
    )


def sdk_position_full_opposition_calibration_healthy(calibration) -> bool:
    if not (
            bool(getattr(calibration, "_has_full_opposition", False))
            and bool(getattr(
                calibration, "_has_sdk_position_full_opposition", False))):
        return False
    if not sdk_position_rest_calibration_healthy(calibration):
        return False
    full = float(getattr(calibration, "sdk_position_full_opp_az_rad", 0.0))
    rest = float(getattr(calibration, "sdk_position_rest_az_rad", 0.0))
    if not math.isfinite(full):
        return False
    return abs(full - rest) >= _MIN_THUMB_OPP_SWING_RAD


def sanitize_sdk_position_calibration(calibration) -> None:
    if not sdk_position_rest_calibration_healthy(calibration):
        calibration._has_sdk_position_rest = False
        calibration._has_sdk_position_full_opposition = False
    elif not sdk_position_full_opposition_calibration_healthy(calibration):
        calibration._has_sdk_position_full_opposition = False


def _sdk_position_curl_to_angle(calibration, joint_name: str,
                                raw: float, upper: float) -> float:
    zero_map = getattr(calibration, "sdk_position_finger_zero_rad", {}) or {}
    full_map = getattr(calibration, "sdk_position_finger_full_rad", {}) or {}
    has_rest = _sdk_position_has_rest_calibration(calibration)
    zero = zero_map.get(joint_name) if has_rest else None
    full = full_map.get(joint_name) if has_rest else None
    if zero is not None and full is not None:
        span = float(full) - float(zero)
        if span >= 0.20:
            frac = max(0.0, (float(raw) - float(zero)) / span)
            return float(min(upper, frac * upper))
    if zero is None:
        zero = _SDK_POSITION_CURL_DEADZONE
    gain = (_SDK_POSITION_THUMB_CURL_GAIN
            if "_thumb_" in joint_name else _SDK_POSITION_CURL_GAIN)
    gained = max(0.0, float(raw) - float(zero)) * gain
    return float(min(upper, gained))


def _sdk_position_opposition_to_angle(calibration, side: str,
                                      raw_az: float, upper: float) -> float:
    has_rest = _sdk_position_has_rest_calibration(calibration)
    rest = (getattr(calibration, "sdk_position_rest_az_rad", None)
            if has_rest else None)
    full = (getattr(calibration, "sdk_position_full_opp_az_rad", None)
            if _sdk_position_has_full_opposition_calibration(calibration)
            else None)
    if rest is not None and full is not None:
        span = float(full) - float(rest)
        if abs(span) >= _SDK_POSITION_MIN_OPP_SWING_RAD and math.isfinite(span):
            cmd = (float(raw_az) - float(rest)) * (upper / span)
        else:
            cmd = 0.0
    elif rest is not None and math.isfinite(float(rest)):
        gain = _SDK_POSITION_OPP_GAIN_BY_SIDE.get(side, 1.05)
        cmd = abs(float(raw_az) - float(rest)) * abs(gain)
    else:
        rest = _SDK_POSITION_OPP_REST_BY_SIDE.get(side, -0.78)
        gain = _SDK_POSITION_OPP_GAIN_BY_SIDE.get(side, 1.05)
        cmd = (float(raw_az) - rest) * gain
    if cmd < 0.0:
        cmd = 0.0
    if cmd > upper:
        cmd = upper
    return float(cmd)


def revo2_joint_angles_from_sdk_positions(frame,
                                          tree: "JointTree | None" = None,
                                          side: str = "right",
                                          calibration=None,
                                          apply_pinch: bool = True
                                          ) -> Dict[str, float]:
    """Map SDK position[20][3] directly to the 11 Revo2 joint angles."""
    del apply_pinch  # position source has no preview-only pinch overlay yet.
    finger_slots = _side_finger_slot_joints(side)
    thumb_flex = _side_thumb_flex_joints(side)
    thumb_opp = _side_thumb_opp_joint(side)
    fallback_limits = _default_limits(side)
    raw_curls = sdk_position_raw_curls(frame, side)

    def limit(joint_name: str) -> float:
        if tree is not None and joint_name in tree.joints:
            return tree.joints[joint_name].upper
        return fallback_limits[joint_name]

    angles: Dict[str, float] = {}
    cal = calibration
    thumb_raw = raw_curls[thumb_flex[0]]
    for jn in thumb_flex:
        angles[jn] = _sdk_position_curl_to_angle(
            cal, jn, thumb_raw, limit(jn))

    raw_az = sdk_position_thumb_opposition_azimuth(frame, side)
    angles[thumb_opp] = _sdk_position_opposition_to_angle(
        cal, side, raw_az, limit(thumb_opp))

    for slot, (prox, dist) in finger_slots.items():
        raw = raw_curls[prox]
        prox_angle = _sdk_position_curl_to_angle(cal, prox, raw, limit(prox))
        frac = 0.0 if limit(prox) <= 0.0 else prox_angle / limit(prox)
        angles[prox] = prox_angle
        angles[dist] = float(min(limit(dist), max(0.0, frac) * limit(dist)))
    return angles


def glove_frame_to_revo2_positions_from_sdk_positions(
        frame,
        tree: "JointTree | None" = None,
        side: str = "right",
        calibration=None) -> List[int]:
    """SDK position[20][3] -> safe Revo2 6-vector source."""
    angles = revo2_joint_angles_from_sdk_positions(
        frame, tree=tree, side=side, calibration=calibration,
        apply_pinch=False)
    return revo2_positions_from_angles(angles, tree=tree, side=side)
