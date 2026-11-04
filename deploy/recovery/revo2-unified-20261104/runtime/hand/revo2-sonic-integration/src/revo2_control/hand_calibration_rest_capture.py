"""REST-pose calibration capture helper."""
from __future__ import annotations

from .hand_calibration_constants import (
    CURRENT_SDK_POSITION_SIGNAL_VERSION,
    CURRENT_SIGNAL_VERSION,
    NUM_NODES,
    _FINGER_NODE_BASES,
    _THUMB_NODE_BASE,
)
from .hand_calibration_model import HandCalibration
from .hand_calibration_thumb import (
    _canonical_palm_basis_from_frame,
    _thumb_rel_rotvec_from_quats,
    _thumb_tip_vec_from_frame,
)
from .hand_calibration_thumb_core import _read_rel_bone_angle


def _rest_quats_from_frame(frame):
    return [
        tuple(float(c) for c in frame.quaternions[i])
        for i in range(NUM_NODES)
    ]


def _reset_thumb_rest_state(cal: HandCalibration, quats) -> None:
    cal.signal_version = CURRENT_SIGNAL_VERSION
    cal.rest_quats = quats
    cal.thumb_rel_zero_vec = _thumb_rel_rotvec_from_quats(quats)
    cal.thumb_opp_axis = None
    cal.thumb_opp_full_vec = None
    cal.thumb_flex_full_vec = None
    cal.thumb_bend_full_vec = None
    cal.thumb_flex_axis = None
    cal.thumb_flex_full_rad = 0.0
    cal.thumb_tip_full_opp_vec = None
    cal.thumb_tip_full_bend_vec = None
    cal.thumb_tip_full_bend_az_rad = 0.0
    cal.thumb_task_flex_axis = None
    cal.thumb_task_flex_full_span = 0.0


def _capture_task_space_rest(cal: HandCalibration, frame) -> None:
    # 1. Capture palm basis FIRST so the task-space opposition azimuth is
    #    measured against the SAME canonical landmark geometry the live solve
    #    will use. v7 marks the source explicitly; unmarked old JSON basis
    #    values are treated as legacy studio_bone_fk geometry.
    cal.palm_basis = _canonical_palm_basis_from_frame(frame, side=cal.side)
    # 2. Thumb opposition zero = the TASK-SPACE azimuth of the wrist->thumb-
    #    tip vector in the palm plane at this rest pose. Sourced from
    #    thumb_task_space instead of the old swing-twist twist.
    from .thumb_task_space import thumb_opposition_azimuth
    cal.rest_az_rad = thumb_opposition_azimuth(frame, cal.side, cal.palm_basis)
    cal.thumb_tip_rest_vec = _thumb_tip_vec_from_frame(cal, frame)


def _capture_long_finger_zero_angles(cal: HandCalibration, frame) -> None:
    cal.finger_zero_rad = {}
    for finger, base in _FINGER_NODE_BASES.items():
        prox_jn = f"{cal.side}_{finger}_proximal_joint"
        dist_jn = f"{cal.side}_{finger}_distal_joint"
        cal.finger_zero_rad[prox_jn] = _read_rel_bone_angle(
            frame, base, base + 1)
        cal.finger_zero_rad[dist_jn] = _read_rel_bone_angle(
            frame, base + 1, base + 2)


def _capture_sdk_position_rest(cal: HandCalibration, frame) -> None:
    cal.sdk_position_signal_version = CURRENT_SDK_POSITION_SIGNAL_VERSION
    cal.sdk_position_finger_zero_rad = {}
    cal.sdk_position_finger_full_rad = {}
    cal.sdk_position_rest_az_rad = 0.0
    cal.sdk_position_full_opp_az_rad = 0.0
    cal._has_sdk_position_rest = False
    cal._has_sdk_position_full_opposition = False
    try:
        from .revo2_sdk_position import (
            sdk_position_raw_curls,
            sdk_position_thumb_opposition_azimuth,
        )
        cal.sdk_position_finger_zero_rad = sdk_position_raw_curls(
            frame, cal.side)
        cal.sdk_position_rest_az_rad = sdk_position_thumb_opposition_azimuth(
            frame, cal.side)
        cal._has_sdk_position_rest = True
    except ValueError:
        pass


def _capture_thumb_zero_angles(cal: HandCalibration, frame) -> None:
    # 3. Thumb flexion zero = signed relative-rotation vector for proximal
    #    bone 1->2. V/B later define which vector direction is opposition
    #    and which remaining direction is flexion.
    tb = _THUMB_NODE_BASE
    # v5 thumb flex raw is measured as a signed delta from this rest vector,
    # so the calibrated scalar zero is exactly 0 even when the glove's rest
    # relative quaternion is not identity.
    cal.finger_zero_rad[f"{cal.side}_thumb_proximal_joint"] = 0.0
    cal.finger_zero_rad[f"{cal.side}_thumb_distal_joint"] = \
        _read_rel_bone_angle(frame, tb + 1, tb + 2)


def _invalidate_downstream_captures(cal: HandCalibration) -> None:
    cal._has_rest = True
    # Capturing rest invalidates EVERY downstream capture (each one's per-joint
    # gain was fitted against the old rest's reading). The user must re-press
    # V, B and G to re-establish them.
    cal._has_full_opposition = False
    cal.gain = 0.0
    cal._has_full_fist = False
    cal._has_thumb_bend = False
    cal.finger_full_rad = {}


def capture_rest(cal: HandCalibration, frame) -> None:
    """Record the user's REST pose into ``cal`` (in place).

    Stores: 20 wxyz rest_quats, the opposition azimuth here (= rest_az_rad),
    and the per-long-finger-joint raw _rel_bone_angle (= finger_zero_rad,
    used as the per-joint deadzone by apply_finger_curl).
    """
    quats = _rest_quats_from_frame(frame)
    _reset_thumb_rest_state(cal, quats)
    _capture_task_space_rest(cal, frame)
    _capture_long_finger_zero_angles(cal, frame)
    _capture_sdk_position_rest(cal, frame)
    _capture_thumb_zero_angles(cal, frame)
    _invalidate_downstream_captures(cal)
