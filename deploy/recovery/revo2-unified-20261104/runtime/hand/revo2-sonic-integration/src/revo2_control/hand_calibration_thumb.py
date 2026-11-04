"""Thumb-specific calibration helpers for hand_calibration."""
from __future__ import annotations

import math

from .hand_calibration_math import (
    project_out as _project_out,
    unit_or_none as _unit_or_none,
    v_norm as _v_norm,
    v_sub as _v_sub,
    vec3 as _vec3,
)
from .hand_calibration_constants import (
    _MAX_THUMB_OPP_GAIN_ABS,
    _MIN_THUMB_BEND_PROX_SPAN_RAD,
    _MIN_THUMB_BEND_VEC_RAD,
    _MIN_THUMB_OPP_SWING_RAD,
    _MIN_THUMB_TASK_BEND_SPAN_M,
    _THUMB_NODE_BASE,
    _URDF_METACARPAL_UPPER,
)
from .hand_calibration_model import HandCalibration
from .hand_calibration_thumb_task import (
    _canonical_palm_basis_from_frame,
    _fit_thumb_task_flex_basis,
    _frame_from_rest_quats,
    _read_rel_bone_angle,
    _rehydrate_canonical_rest_from_quats,
    _thumb_delta_vec,
    _thumb_joint,
    _thumb_opp_fraction_from_az,
    _thumb_opp_fraction_from_frame,
    _thumb_opposition_span,
    _thumb_rel_rotvec_from_frame,
    _thumb_rel_rotvec_from_quats,
    _thumb_task_bend_score,
    _thumb_tip_vec_from_frame,
    _thumb_vb_basis_separation_deg,
    _thumb_vb_coefficients,
    _thumb_vb_required_separation_deg,
    _validate_thumb_bend_vec_span,
    _validate_thumb_task_bend_span,
    _validate_thumb_vb_basis,
    thumb_flex_raw_from_quats,
    thumb_opposition_progress,
    thumb_task_flex_ratio,
    thumb_task_flex_status,
    thumb_task_opposition_ratio,
)


def _validate_thumb_opposition_span(swing: float) -> None:
    if not math.isfinite(swing):
        raise ValueError(
            "full opposition span is not finite; recapture C then V")
    if abs(swing) < _MIN_THUMB_OPP_SWING_RAD:
        raise ValueError(
            "full opposition span too small ({:.1f} deg < {:.1f} deg): "
            "recapture C, then press V at your comfortable maximum thumb opposition"
            .format(math.degrees(abs(swing)),
                    math.degrees(_MIN_THUMB_OPP_SWING_RAD)))


def _thumb_opposition_healthy(c: HandCalibration) -> bool:
    if not (c._has_rest and c._has_full_opposition):
        return False
    if c.thumb_tip_rest_vec is None or c.thumb_tip_full_opp_vec is None:
        return False
    if c.thumb_opp_full_vec is None:
        return False
    vals = (c.rest_az_rad, c.full_opp_az_rad, c.gain)
    if not all(math.isfinite(v) for v in vals):
        return False
    swing = _thumb_opposition_span(c)
    if abs(swing) < _MIN_THUMB_OPP_SWING_RAD:
        return False
    if c.gain == 0.0 or abs(c.gain) > _MAX_THUMB_OPP_GAIN_ABS:
        return False
    expected = _URDF_METACARPAL_UPPER / swing
    return math.isclose(c.gain, expected, rel_tol=0.05, abs_tol=0.05)


def _invalidate_thumb_opposition(c: HandCalibration) -> None:
    c._has_full_opposition = False
    c.full_opp_az_rad = 0.0
    c.gain = 0.0
    c.thumb_opp_axis = None
    c.thumb_opp_full_vec = None
    c.thumb_tip_full_opp_vec = None
    c.thumb_task_flex_axis = None
    c.thumb_task_flex_full_span = 0.0
    c._has_sdk_position_full_opposition = False
    c.sdk_position_full_opp_az_rad = 0.0


def _thumb_bend_prox_span(c: HandCalibration) -> float | None:
    jn = _thumb_joint(c.side, "proximal")
    zero = c.finger_zero_rad.get(jn)
    full = c.finger_full_rad.get(jn)
    if zero is None or full is None:
        return None
    return float(full - zero)


def _fit_thumb_flex_basis(c: HandCalibration, full_vec) -> float:
    clean = _project_out(full_vec, c.thumb_opp_axis)
    span = _v_norm(clean)
    _validate_thumb_bend_span(span)
    axis = _unit_or_none(clean)
    if axis is None:
        raise ValueError(
            "thumb bend span too small: recapture C, then press B at a comfortable thumb curl")
    c.thumb_flex_full_vec = _vec3(full_vec)
    c.thumb_flex_axis = axis
    c.thumb_flex_full_rad = float(span)
    return float(span)


def _set_thumb_opp_axis_from_frame(c: HandCalibration, frame) -> None:
    if c.thumb_rel_zero_vec is None:
        return
    delta = _v_sub(_thumb_rel_rotvec_from_frame(frame), c.thumb_rel_zero_vec)
    axis = _unit_or_none(delta)
    if axis is not None:
        c.thumb_opp_axis = axis
        if c._has_thumb_bend and c.thumb_flex_full_vec is not None:
            try:
                span = _fit_thumb_flex_basis(c, c.thumb_flex_full_vec)
                c.finger_full_rad[_thumb_joint(c.side, "proximal")] = span
            except ValueError:
                # v6 task-space anchors own the real thumb-flex solve. A stale
                # or low-SNR v5 directional basis should not erase a valid B
                # capture, especially when the user captures B before V.
                c.thumb_flex_axis = None
                c.thumb_flex_full_rad = 0.0


def _validate_thumb_bend_span(span: float) -> None:
    if not math.isfinite(span):
        raise ValueError(
            "thumb bend span is not finite; recapture C then B")
    if span < _MIN_THUMB_BEND_PROX_SPAN_RAD:
        raise ValueError(
            "thumb bend span too small ({:.1f} deg < {:.1f} deg): recapture "
            "C, then press B at a comfortable thumb curl without sweeping"
            .format(math.degrees(max(0.0, span)),
                    math.degrees(_MIN_THUMB_BEND_PROX_SPAN_RAD)))


def _thumb_bend_healthy(c: HandCalibration) -> bool:
    if not (c._has_rest and c._has_thumb_bend):
        return False
    for kind in ("proximal", "distal"):
        full = c.finger_full_rad.get(_thumb_joint(c.side, kind))
        if full is None or not math.isfinite(full):
            return False
    if c.thumb_bend_full_vec is None:
        return False
    vec_norm = _v_norm(c.thumb_bend_full_vec)
    if not math.isfinite(vec_norm):
        return False
    try:
        _validate_thumb_vb_basis(c, c.thumb_bend_full_vec)
    except ValueError:
        return False
    if vec_norm >= _MIN_THUMB_BEND_VEC_RAD:
        return True
    if c.thumb_tip_rest_vec is None or c.thumb_tip_full_bend_vec is None:
        return False
    if c.thumb_task_flex_axis is None:
        return False
    if not math.isfinite(c.thumb_task_flex_full_span):
        return False
    if c.thumb_task_flex_full_span < _MIN_THUMB_TASK_BEND_SPAN_M:
        return False
    return True


def _invalidate_thumb_bend(c: HandCalibration) -> None:
    c._has_thumb_bend = False
    c.thumb_flex_full_vec = None
    c.thumb_bend_full_vec = None
    c.thumb_flex_axis = None
    c.thumb_flex_full_rad = 0.0
    c.thumb_tip_full_bend_vec = None
    c.thumb_tip_full_bend_az_rad = 0.0
    c.thumb_task_flex_axis = None
    c.thumb_task_flex_full_span = 0.0
    for jn in (_thumb_joint(c.side, "proximal"),
               _thumb_joint(c.side, "distal")):
        c.finger_full_rad.pop(jn, None)
        c.sdk_position_finger_full_rad.pop(jn, None)


def _sanitize_current_signal_calibration(c: HandCalibration) -> None:
    if c._has_full_opposition and not _thumb_opposition_healthy(c):
        _invalidate_thumb_opposition(c)

    thumb_full_present = any(
        jn in c.finger_full_rad
        for jn in (_thumb_joint(c.side, "proximal"),
                   _thumb_joint(c.side, "distal"))
    )
    if thumb_full_present:
        if not _thumb_bend_healthy(c):
            _invalidate_thumb_bend(c)
    elif c._has_thumb_bend:
        _invalidate_thumb_bend(c)
    from .revo2_sdk_position import sanitize_sdk_position_calibration
    sanitize_sdk_position_calibration(c)


def _hydrate_thumb_zero_from_rest(c: HandCalibration) -> bool:
    if c.thumb_rel_zero_vec is not None:
        ok = True
    else:
        if len(c.rest_quats) <= _THUMB_NODE_BASE + 1:
            return False
        c.thumb_rel_zero_vec = _thumb_rel_rotvec_from_quats(c.rest_quats)
        ok = True
    if c.thumb_tip_rest_vec is None and c.rest_quats:
        try:
            frame = type("_F", (), {"quaternions": c.rest_quats})()
            c.thumb_tip_rest_vec = _thumb_tip_vec_from_frame(c, frame)
        except Exception:
            ok = False
    return ok
