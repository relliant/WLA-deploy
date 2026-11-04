"""Thumb calibration capture helpers."""
from __future__ import annotations

import math

from .hand_calibration_constants import (
    _MIN_THUMB_OPP_SWING_RAD,
    _THUMB_NODE_BASE,
    _URDF_METACARPAL_UPPER,
)
from .hand_calibration_math import (
    v_norm as _v_norm,
    v_sub as _v_sub,
    vec3 as _vec3,
)
from .hand_calibration_model import HandCalibration
from .hand_calibration_thumb import (
    _fit_thumb_flex_basis,
    _fit_thumb_task_flex_basis,
    _invalidate_thumb_bend,
    _set_thumb_opp_axis_from_frame,
    _thumb_joint,
    _thumb_rel_rotvec_from_frame,
    _thumb_rel_rotvec_from_quats,
    _thumb_tip_vec_from_frame,
    _validate_thumb_bend_vec_span,
    _validate_thumb_opposition_span,
    _validate_thumb_vb_basis,
)
from .hand_calibration_thumb_core import _read_rel_bone_angle


def _require_thumb_rest(cal: HandCalibration, gesture: str,
                        reason: str) -> None:
    if not cal._has_rest:
        raise ValueError(
            f"capture rest pose (C) before capturing {gesture}: "
            f"{reason}")


def _thumb_opposition_azimuth_at_frame(cal: HandCalibration, frame) -> float:
    from .thumb_task_space import thumb_opposition_azimuth
    return thumb_opposition_azimuth(frame, cal.side, cal.palm_basis)


def _record_thumb_opposition_signal(cal: HandCalibration, frame,
                                    full_az: float) -> None:
    swing = full_az - cal.rest_az_rad
    _validate_thumb_opposition_span(swing)
    # SIGNED gain: the legacy global signal assumes opposition INCREASES the
    # azimuth. Real users may oppose either way (positive or negative swing
    # is anatomy-dependent), so we encode the swing direction in the gain
    # sign. apply_thumb_opposition uses (raw - rest) * gain which gives the
    # right sign on both sides of rest; clamp_negative_to_zero takes care
    # of extension.
    cal.full_opp_az_rad = full_az
    cal.gain = _URDF_METACARPAL_UPPER / swing
    if cal.thumb_rel_zero_vec is None and cal.rest_quats:
        cal.thumb_rel_zero_vec = _thumb_rel_rotvec_from_quats(cal.rest_quats)
    if cal.thumb_rel_zero_vec is not None:
        cal.thumb_opp_full_vec = _v_sub(
            _thumb_rel_rotvec_from_frame(frame), cal.thumb_rel_zero_vec)
    cal.thumb_tip_full_opp_vec = _thumb_tip_vec_from_frame(cal, frame)


def _capture_sdk_position_full_opposition(cal: HandCalibration, frame) -> None:
    cal._has_sdk_position_full_opposition = False
    try:
        from .revo2_sdk_position import sdk_position_thumb_opposition_azimuth
        sdk_full_az = sdk_position_thumb_opposition_azimuth(frame, cal.side)
        if cal._has_sdk_position_rest:
            sdk_swing = sdk_full_az - cal.sdk_position_rest_az_rad
            if math.isfinite(sdk_swing) and abs(sdk_swing) >= _MIN_THUMB_OPP_SWING_RAD:
                cal.sdk_position_full_opp_az_rad = sdk_full_az
                cal._has_sdk_position_full_opposition = True
    except ValueError:
        cal.sdk_position_full_opp_az_rad = 0.0


def _refresh_thumb_opposition_dependencies(cal: HandCalibration, frame) -> None:
    _set_thumb_opp_axis_from_frame(cal, frame)
    cal._has_full_opposition = True
    if cal._has_thumb_bend and cal.thumb_bend_full_vec is not None:
        try:
            _validate_thumb_vb_basis(cal, cal.thumb_bend_full_vec)
        except ValueError:
            _invalidate_thumb_bend(cal)
    if cal._has_thumb_bend and cal.thumb_tip_full_bend_vec is not None:
        try:
            _fit_thumb_task_flex_basis(cal)
        except ValueError:
            # v9's primary B signal is thumb_bend_full_vec. Do not erase a valid
            # B capture just because the older fingertip-contraction fallback is
            # small for this user's thumb.
            cal.thumb_task_flex_axis = None
            cal.thumb_task_flex_full_span = 0.0


def capture_full_opposition(cal: HandCalibration, frame) -> None:
    """Record the user's FULL OPPOSITION pose. Must run AFTER ``capture_rest``.

    Stores the azimuth at this pose (= full_opp_az_rad) and fits the gain so
    the metacarpal command saturates the URDF upper limit at this pose:
        gain = URDF_upper / (full_opp_az - rest_az)
    """
    _require_thumb_rest(
        cal, "full opposition (V)",
        "the gain is fitted to (V_azimuth - C_azimuth)")
    full_az = _thumb_opposition_azimuth_at_frame(cal, frame)
    _record_thumb_opposition_signal(cal, frame, full_az)
    _capture_sdk_position_full_opposition(cal, frame)
    _refresh_thumb_opposition_dependencies(cal, frame)


def _record_thumb_bend_tip_state(cal: HandCalibration, frame) -> None:
    from .thumb_task_space import thumb_opposition_azimuth
    cal.thumb_tip_full_bend_vec = _thumb_tip_vec_from_frame(cal, frame)
    cal.thumb_tip_full_bend_az_rad = thumb_opposition_azimuth(
        frame, cal.side, cal.palm_basis)


def _thumb_bend_full_vec(cal: HandCalibration, frame):
    if cal.thumb_rel_zero_vec is None:
        cal.thumb_rel_zero_vec = _thumb_rel_rotvec_from_quats(cal.rest_quats)
    full_vec = _v_sub(
        _thumb_rel_rotvec_from_frame(frame), cal.thumb_rel_zero_vec)
    _validate_thumb_bend_vec_span(_v_norm(full_vec))
    _validate_thumb_vb_basis(cal, full_vec)
    cal.thumb_bend_full_vec = _vec3(full_vec)
    return full_vec


def _fit_thumb_task_bend_basis(cal: HandCalibration) -> None:
    try:
        _fit_thumb_task_flex_basis(cal)
    except ValueError:
        cal.thumb_task_flex_axis = None
        cal.thumb_task_flex_full_span = 0.0


def _fit_thumb_bend_proximal(cal: HandCalibration, frame, full_vec) -> float:
    tb = _THUMB_NODE_BASE
    try:
        return _fit_thumb_flex_basis(cal, full_vec)
    except ValueError:
        # Keep a best-effort scalar for older fallback paths, but do not reject
        # a good B capture just because the older relative-quaternion split is
        # low-SNR for this user's thumb.
        return _read_rel_bone_angle(frame, tb, tb + 1)


def _record_thumb_bend_joint_limits(cal: HandCalibration, frame,
                                    prox: float) -> None:
    tb = _THUMB_NODE_BASE
    dist = _read_rel_bone_angle(frame, tb + 1, tb + 2)
    cal.finger_full_rad[_thumb_joint(cal.side, "proximal")] = prox
    cal.finger_full_rad[_thumb_joint(cal.side, "distal")] = dist


def _capture_sdk_position_thumb_bend(cal: HandCalibration, frame) -> None:
    try:
        from .revo2_sdk_position import sdk_position_raw_curls
        raw = sdk_position_raw_curls(frame, cal.side)
        cal.sdk_position_finger_full_rad[_thumb_joint(cal.side, "proximal")] = raw[
            _thumb_joint(cal.side, "proximal")]
        cal.sdk_position_finger_full_rad[_thumb_joint(cal.side, "distal")] = raw[
            _thumb_joint(cal.side, "distal")]
    except ValueError:
        pass


def capture_thumb_bend(cal: HandCalibration, frame) -> None:
    """Record the user's THUMB BEND pose (thumb curls toward the palm WITHOUT
    swinging across the palm). This isolates the CMC flexion + MCP flexion
    DoF from the opposition DoF, fixing the bug where a single 5-finger
    fist couldn't distinguish "thumb swept across" from "thumb bent down"
    -- they share the URDF slot-0 thumb proximal joint.

    Writes to cal.finger_full_rad:
      <side>_thumb_proximal_joint  =  PURE proximal bone angle (nodes 1->2).
                                      Opposition is now handled in task space
                                      (thumb_task_space), so thumb flexion is
                                      a clean bone-relative angle with no
                                      CMC-swing term.
      <side>_thumb_distal_joint    =  IP segment rel-bone angle (nodes 2->3)

    The 4 long-finger entries (if previously captured by G) are NOT touched
    so the user can capture in any order: C -> B -> G or C -> G -> B both
    work. Requires capture_rest first.
    """
    _require_thumb_rest(
        cal, "thumb bend (B)",
        "the thumb gain is fitted to (B_raw - C_raw)")
    _record_thumb_bend_tip_state(cal, frame)
    full_vec = _thumb_bend_full_vec(cal, frame)
    _fit_thumb_task_bend_basis(cal)
    prox = _fit_thumb_bend_proximal(cal, frame, full_vec)
    _record_thumb_bend_joint_limits(cal, frame, prox)
    _capture_sdk_position_thumb_bend(cal, frame)
    cal._has_thumb_bend = True
