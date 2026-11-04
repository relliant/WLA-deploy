"""Long-finger calibration capture helpers."""
from __future__ import annotations

from .hand_calibration_constants import _FINGER_NODE_BASES
from .hand_calibration_model import HandCalibration
from .hand_calibration_thumb_core import _read_rel_bone_angle


def _require_rest_for_full_fist(cal: HandCalibration) -> None:
    if not cal._has_rest:
        raise ValueError(
            "capture rest pose (C) before capturing full fist (G): "
            "each joint's gain is fitted to (G_raw - C_raw)")


def _preserve_thumb_entries(values):
    return {jn: v for jn, v in values.items() if "thumb" in jn}


def _capture_long_finger_full_angles(cal: HandCalibration, frame) -> None:
    cal.finger_full_rad = dict(_preserve_thumb_entries(cal.finger_full_rad))
    for finger, base in _FINGER_NODE_BASES.items():
        prox_jn = f"{cal.side}_{finger}_proximal_joint"
        dist_jn = f"{cal.side}_{finger}_distal_joint"
        cal.finger_full_rad[prox_jn] = _read_rel_bone_angle(frame, base, base + 1)
        cal.finger_full_rad[dist_jn] = _read_rel_bone_angle(
            frame, base + 1, base + 2)


def _capture_sdk_position_full_fist(cal: HandCalibration, frame) -> None:
    try:
        from .revo2_sdk_position import sdk_position_raw_curls
        raw = sdk_position_raw_curls(frame, cal.side)
        cal.sdk_position_finger_full_rad = dict(
            _preserve_thumb_entries(cal.sdk_position_finger_full_rad))
        for finger in _FINGER_NODE_BASES:
            for kind in ("proximal", "distal"):
                jn = f"{cal.side}_{finger}_{kind}_joint"
                cal.sdk_position_finger_full_rad[jn] = raw[jn]
    except ValueError:
        pass


def capture_full_fist(cal: HandCalibration, frame) -> None:
    """Record the user's FULL FIST pose. Must run AFTER ``capture_rest``.

    Reads the raw _rel_bone_angle at EACH of the 8 long-finger joints
    (4 fingers x proximal + distal) at this pose into ``finger_full_rad``.
    apply_finger_curl then uses (raw - zero[jn]) / (full[jn] - zero[jn]) *
    URDF_upper per joint, so a fist saturates EVERY long-finger channel at
    its own captured fist reading -- regardless of per-finger anatomy or
    glove strap differences.
    """
    _require_rest_for_full_fist(cal)
    # G is NOW '4 long fingers only'. The thumb DoFs are owned by B (the
    # capture_thumb_bend helper): the thumb's natural fist pose mixes
    # CMC opposition + CMC flexion + MCP flexion, but G's user-facing
    # instruction is '4 fingers curl, thumb stays out of the way' (so
    # the user doesn't accidentally contaminate the opposition signal).
    # Preserve any pre-existing thumb entries that B may have written.
    _capture_long_finger_full_angles(cal, frame)
    _capture_sdk_position_full_fist(cal, frame)
    cal._has_full_fist = True
