"""Thumb task-space solve helpers for hand_calibration."""
from __future__ import annotations

import math
from typing import Tuple

from .hand_calibration_math import (
    project_out as _project_out,
    unit_or_none as _unit_or_none,
    v_dot as _v_dot,
    v_norm as _v_norm,
    v_sub as _v_sub,
    vec3 as _vec3,
)
from .hand_calibration_constants import (
    NUM_NODES,
    _MIN_THUMB_BEND_VEC_RAD,
    _MIN_THUMB_TASK_BEND_SPAN_M,
    _MIN_THUMB_VB_BASIS_SIN,
    _THUMB_NODE_BASE,
    _THUMB_TASK_BEND_AZ_SCORE_M_PER_RAD,
    _THUMB_TASK_FLEX_DEADZONE_RATIO,
)
from .hand_calibration_model import HandCalibration
from .hand_calibration_thumb_core import (
    _read_rel_bone_angle,
    _thumb_delta_vec,
    _thumb_joint,
    _thumb_opposition_span,
    _thumb_rel_rotvec_from_frame,
    _thumb_rel_rotvec_from_quats,
)


def _thumb_tip_vec_from_frame(c: HandCalibration, frame) -> Tuple[float, float, float]:
    from .thumb_task_space import thumb_tip_palm_vector
    return _vec3(thumb_tip_palm_vector(frame, c.side, c.palm_basis))


def _canonical_palm_basis_from_frame(frame, side: str) -> dict:
    from .glove_landmarks import (
        PALM_BASIS_SOURCE_CANONICAL,
        landmarks_from_frame,
    )
    lm = landmarks_from_frame(frame, side=side)
    return {
        "source": PALM_BASIS_SOURCE_CANONICAL,
        "palm_normal": _vec3(lm.palm.normal),
        "up": _vec3(lm.palm.up),
        "lateral": _vec3(lm.palm.lateral),
        "rms_coplanarity_err": float(lm.palm.rms_coplanarity_err),
        "wrist_off_identity_rad": 0.0,
    }


def _frame_from_rest_quats(c: HandCalibration):
    return type("_RestFrame", (), {
        "quaternions": list(c.rest_quats),
        "sensor_states": [1] * NUM_NODES,
        "frame_index": 0,
    })()


def _rehydrate_canonical_rest_from_quats(c: HandCalibration) -> bool:
    if len(c.rest_quats) != NUM_NODES:
        return False
    try:
        frame = _frame_from_rest_quats(c)
        c.palm_basis = _canonical_palm_basis_from_frame(frame, c.side)
        from .thumb_task_space import thumb_opposition_azimuth
        c.rest_az_rad = thumb_opposition_azimuth(
            frame, c.side, c.palm_basis)
        c.thumb_tip_rest_vec = _thumb_tip_vec_from_frame(c, frame)
        if c.thumb_rel_zero_vec is None:
            c.thumb_rel_zero_vec = _thumb_rel_rotvec_from_quats(c.rest_quats)
        return True
    except Exception:
        return False


def _thumb_opp_fraction_from_az(c: HandCalibration, az_rad: float) -> float:
    if not (c._has_rest and c._has_full_opposition):
        return 0.0
    span = _thumb_opposition_span(c)
    if abs(span) < 1e-9 or not math.isfinite(span):
        return 0.0
    frac = (float(az_rad) - c.rest_az_rad) / span
    if frac < 0.0:
        return 0.0
    if frac > 1.0:
        return 1.0
    return float(frac)


def _thumb_opp_fraction_from_frame(c: HandCalibration, frame) -> float:
    from .thumb_task_space import thumb_opposition_azimuth
    return _thumb_opp_fraction_from_az(
        c, thumb_opposition_azimuth(frame, c.side, c.palm_basis))


def _thumb_vb_coefficients(c: HandCalibration, frame) -> Tuple[float, float] | None:
    """Return (opposition_coeff, bend_coeff) in the calibrated C/V/B rotation
    vector basis for the thumb proximal chain.

    The corrected canonical skeleton keeps the thumb spatial chain physical,
    which means fingertip azimuth/contraction alone can no longer cleanly split
    straight opposition from curl.  V and B are separable in the relative
    rotation-vector space of ThumbFinger -> ThumbFinger1, so solve a 2-vector
    least-squares problem there:

        live_delta ~= opposition * V_delta + bend * B_delta
    """
    if not (c._has_rest and c._has_full_opposition and c._has_thumb_bend):
        return None
    if c.thumb_rel_zero_vec is None:
        return None
    if c.thumb_opp_full_vec is None or c.thumb_bend_full_vec is None:
        return None

    d = _v_sub(_thumb_rel_rotvec_from_frame(frame), c.thumb_rel_zero_vec)
    v = c.thumb_opp_full_vec
    b = c.thumb_bend_full_vec
    vv = _v_dot(v, v)
    vb = _v_dot(v, b)
    bb = _v_dot(b, b)
    vd = _v_dot(v, d)
    bd = _v_dot(b, d)
    det = vv * bb - vb * vb
    if not math.isfinite(det) or det < 1e-8:
        return None
    opp = (vd * bb - bd * vb) / det
    bend = (vv * bd - vb * vd) / det
    return float(opp), float(bend)


def _validate_thumb_vb_basis(c: HandCalibration, bend_vec) -> None:
    if not (c._has_full_opposition and c.thumb_opp_full_vec is not None):
        return
    sep_deg = _thumb_vb_basis_separation_deg(c, bend_vec)
    if sep_deg is None:
        return
    if sep_deg < _thumb_vb_required_separation_deg():
        required_deg = _thumb_vb_required_separation_deg()
        raise ValueError(
            "thumb bend is too similar to the captured V/opposition sweep "
            "({:.1f} deg apart; need >= {:.1f} deg): recapture B as thumb "
            "curl toward the palm, without sweeping across the palm".format(
                sep_deg, required_deg))


def _thumb_vb_required_separation_deg() -> float:
    return math.degrees(math.asin(_MIN_THUMB_VB_BASIS_SIN))


def _thumb_vb_basis_separation_deg(c: HandCalibration, bend_vec) -> float | None:
    if not (c._has_full_opposition and c.thumb_opp_full_vec is not None):
        return None
    v = c.thumb_opp_full_vec
    b = bend_vec
    vn = _v_norm(v)
    bn = _v_norm(b)
    if vn < 1e-9 or bn < 1e-9:
        return None
    cos = _v_dot(v, b) / (vn * bn)
    cos = max(-1.0, min(1.0, cos))
    sin_angle = math.sqrt(max(0.0, 1.0 - cos * cos))
    return math.degrees(math.asin(max(0.0, min(1.0, sin_angle))))


def thumb_opposition_progress(c: HandCalibration, frame) -> float:
    """Clamped live opposition progress from rest to captured full pose."""
    return _thumb_opp_fraction_from_frame(c, frame)


def _clamp_unit(raw: float) -> float:
    if raw < 0.0:
        return 0.0
    if raw > 1.0:
        return 1.0
    return float(raw)


def _thumb_opposition_ratio_from_vb(c: HandCalibration, frame):
    coeffs = _thumb_vb_coefficients(c, frame)
    if coeffs is None:
        return None
    return _clamp_unit(coeffs[0])


def _thumb_task_opposition_fallback_basis(c: HandCalibration):
    if (c.thumb_tip_rest_vec is None or c.thumb_tip_full_opp_vec is None
            or c.thumb_tip_full_bend_vec is None
            or c.thumb_task_flex_full_span < _MIN_THUMB_TASK_BEND_SPAN_M):
        return None
    rest_d = _v_norm(c.thumb_tip_rest_vec)
    if rest_d < 1e-9:
        return None
    v_az = c.full_opp_az_rad - c.rest_az_rad
    v_contraction = rest_d - _v_norm(c.thumb_tip_full_opp_vec)
    b_az = c.thumb_tip_full_bend_az_rad - c.rest_az_rad
    b_contraction = c.thumb_task_flex_full_span
    if not all(math.isfinite(v) for v in (
            v_az, v_contraction, b_az, b_contraction)):
        return None
    det = v_az * b_contraction - b_az * v_contraction
    if abs(det) < 1e-6:
        return None
    return rest_d, b_az, b_contraction, det


def _thumb_task_opposition_live_signal(c: HandCalibration, frame,
                                       rest_d: float):
    from .thumb_task_space import thumb_opposition_azimuth
    live_az = thumb_opposition_azimuth(
        frame, c.side, c.palm_basis) - c.rest_az_rad
    live_vec = _thumb_tip_vec_from_frame(c, frame)
    live_contraction = rest_d - _v_norm(live_vec)
    return live_az, live_contraction


def thumb_task_opposition_ratio(c: HandCalibration, frame) -> float | None:
    """C/V/B-decoupled thumb opposition fraction in ``[0, 1]``.

    A curled thumb can sweep through the same palm-plane azimuth as a straight
    thumb opposition gesture.  Once B is captured, solve opposition from the
    2D task-space signal ``(azimuth_delta, wrist_tip_contraction)`` against the
    user's V and B anchors instead of reading azimuth alone:

        live ~= opposition * V + flexion * B

    This keeps ThumbAux high for a straight sweep while suppressing the
    azimuth component that belongs to the user's captured thumb curl.
    """
    if not (c._has_rest and c._has_full_opposition and c._has_thumb_bend):
        return None

    ratio = _thumb_opposition_ratio_from_vb(c, frame)
    if ratio is not None:
        return ratio

    basis = _thumb_task_opposition_fallback_basis(c)
    if basis is None:
        return None
    rest_d, b_az, b_contraction, det = basis
    live_az, live_contraction = _thumb_task_opposition_live_signal(
        c, frame, rest_d)
    raw = (live_az * b_contraction - b_az * live_contraction) / det
    return _clamp_unit(raw)


def _validate_thumb_task_bend_span(span: float) -> None:
    if not math.isfinite(span):
        raise ValueError(
            "thumb task-space bend span is not finite; recapture C then B")
    if span < _MIN_THUMB_TASK_BEND_SPAN_M:
        raise ValueError(
            "thumb task-space bend span too small ({:.1f} mm < {:.1f} mm): "
            "recapture C, then press B at your comfortable maximum thumb curl"
            .format(max(0.0, span) * 1000.0,
                    _MIN_THUMB_TASK_BEND_SPAN_M * 1000.0))


def _validate_thumb_bend_vec_span(span: float) -> None:
    if not math.isfinite(span):
        raise ValueError(
            "thumb bend rotvec span is not finite; recapture C then B")
    if span < _MIN_THUMB_BEND_VEC_RAD:
        raise ValueError(
            "thumb bend rotvec span too small ({:.1f} deg < {:.1f} deg): "
            "recapture C, then press B at your comfortable maximum thumb curl"
            .format(math.degrees(max(0.0, span)),
                    math.degrees(_MIN_THUMB_BEND_VEC_RAD)))


def _fit_thumb_task_flex_basis(c: HandCalibration) -> float:
    if c.thumb_tip_rest_vec is None or c.thumb_tip_full_bend_vec is None:
        raise ValueError("capture rest pose (C) before capturing thumb bend (B)")
    # v7 flex is the thumb-tip contraction toward the wrist.  In real captures
    # a straight sweep can curve through 3D task space and project onto a fixed
    # bend axis, but it barely shortens wrist->thumb-tip distance.  A true thumb
    # curl shortens that distance substantially.
    rest_d = _v_norm(c.thumb_tip_rest_vec)
    bend_d = _v_norm(c.thumb_tip_full_bend_vec)
    span = rest_d - bend_d
    _validate_thumb_task_bend_span(span)
    bend_delta = _v_sub(c.thumb_tip_full_bend_vec, c.thumb_tip_rest_vec)
    axis = _unit_or_none(bend_delta, eps=1e-9)
    if axis is None:
        raise ValueError(
            "thumb task-space bend span too small: recapture C, then press B at a comfortable thumb curl")
    c.thumb_task_flex_axis = axis
    c.thumb_task_flex_full_span = float(span)
    return float(span)


def _thumb_task_bend_score(c: HandCalibration) -> float:
    """Score a captured B candidate in task space.

    Flex span is the primary B signal.  A small azimuth term prefers the frame
    that best represents the user's curled-thumb endpoint when several frames
    have almost the same contraction; this reduces residual bend leakage into
    ThumbAux in the C/V/B 2D solve.
    """
    if not math.isfinite(c.thumb_task_flex_full_span):
        score = 0.0
    else:
        score = float(c.thumb_task_flex_full_span)
    if c.thumb_bend_full_vec is not None:
        # v9's primary B signal is the relative-rotation-vector basis. Use a
        # small contribution here so buffered B still picks the strongest frame
        # when fingertip contraction is tiny or negative.
        score += 0.001 * _v_norm(c.thumb_bend_full_vec)
    az = abs(c.thumb_tip_full_bend_az_rad - c.rest_az_rad)
    if not math.isfinite(az):
        az = 0.0
    return (
        score
        + _THUMB_TASK_BEND_AZ_SCORE_M_PER_RAD * float(az)
    )


def _thumb_flex_deadzone_ratio(progress: float) -> float:
    if progress <= _THUMB_TASK_FLEX_DEADZONE_RATIO:
        return 0.0
    ratio = (progress - _THUMB_TASK_FLEX_DEADZONE_RATIO) / (
        1.0 - _THUMB_TASK_FLEX_DEADZONE_RATIO)
    return _clamp_unit(ratio)


def _thumb_flex_ratio_from_vb(c: HandCalibration, frame):
    coeffs = _thumb_vb_coefficients(c, frame)
    if coeffs is None:
        return None
    return _thumb_flex_deadzone_ratio(coeffs[1])


def _thumb_flex_ratio_from_distal(c: HandCalibration, frame):
    distal_jn = _thumb_joint(c.side, "distal")
    distal_zero = c.finger_zero_rad.get(distal_jn)
    distal_full = c.finger_full_rad.get(distal_jn)
    if distal_zero is not None and distal_full is not None:
        # With the corrected canonical thumb chain, wrist-tip contraction alone
        # cannot reliably separate straight opposition from true curl.  The IP
        # segment (ThumbFinger1 -> ThumbFinger2) is the high-SNR curl signal on
        # the real captures, and B already calibrates this user's full span.
        span = float(distal_full - distal_zero)
        if math.isfinite(span) and span >= 0.2:
            raw = _read_rel_bone_angle(frame, _THUMB_NODE_BASE + 1,
                                       _THUMB_NODE_BASE + 2)
            progress = (raw - float(distal_zero)) / span
            return _clamp_unit(progress)
    return None


def _thumb_flex_ratio_from_tip_contraction(c: HandCalibration, frame):
    if (c.thumb_tip_rest_vec is None or c.thumb_tip_full_opp_vec is None
            or c.thumb_task_flex_axis is None
            or c.thumb_task_flex_full_span < _MIN_THUMB_TASK_BEND_SPAN_M):
        return None
    live = _thumb_tip_vec_from_frame(c, frame)
    raw = (_v_norm(c.thumb_tip_rest_vec) - _v_norm(live)) / c.thumb_task_flex_full_span
    return _thumb_flex_deadzone_ratio(raw)


def thumb_task_flex_ratio(c: HandCalibration, frame) -> float | None:
    """Thumb flex fraction in [0, 1] under the current calibrated split.

    Preferred v9 path: solve the live ThumbFinger->ThumbFinger1 rotation vector
    in the user's C/V/B basis and return the B coefficient after a deadzone.
    Older task-space contraction and scalar curl signals remain fallbacks when
    calibration is incomplete or a legacy file is being interpreted.
    """
    if not (c._has_rest and c._has_thumb_bend):
        return None
    for solver in (
            _thumb_flex_ratio_from_vb,
            _thumb_flex_ratio_from_distal,
            _thumb_flex_ratio_from_tip_contraction):
        ratio = solver(c, frame)
        if ratio is not None:
            return ratio
    return None


def thumb_task_flex_status(c: HandCalibration | None) -> Tuple[str, str]:
    """Human-readable v6 thumb-flex readiness.

    ``thumb_task_flex_ratio`` intentionally returns only a numeric ratio or
    None so callers can fall back cheaply. The GUI needs the reason too: if the
    user sees fallback while V/B are missing, that is the exact failure mode
    that makes a straight thumb sweep leak into flexion.
    """
    if c is None:
        return "fallback", "missing calibration"
    if not c._has_rest:
        return "fallback", "missing C"
    if (c._has_full_opposition and c._has_thumb_bend
            and c.thumb_opp_full_vec is not None
            and c.thumb_bend_full_vec is not None):
        return "task-space", "C/V/B ready"
    missing = []
    if not c._has_full_opposition or c.thumb_tip_full_opp_vec is None:
        missing.append("V")
    if (not c._has_thumb_bend or c.thumb_tip_full_bend_vec is None
            or c.thumb_task_flex_axis is None
            or c.thumb_task_flex_full_span < _MIN_THUMB_TASK_BEND_SPAN_M):
        missing.append("B")
    if missing:
        return "fallback", "missing " + "/".join(missing)
    return "task-space", "C/V/B ready"


def thumb_flex_raw_from_quats(c: HandCalibration, quats,
                              parent_node: int = _THUMB_NODE_BASE) -> float:
    """v5 thumb flex raw scalar: bend magnitude with opposition removed.

    Falls back to the legacy total relative angle only before C/rest exists. Once
    C is captured, the raw scalar is always measured as a delta from that rest
    pose so pressing C actually clears the thumb flex channel even before B is
    captured.
    """
    if parent_node != _THUMB_NODE_BASE:
        return _read_rel_bone_angle(type("_F", (), {"quaternions": quats})(),
                                    parent_node, parent_node + 1)
    if not (c._has_rest and c.thumb_rel_zero_vec is not None):
        from .quat import relative_rotation, rotation_angle
        return float(rotation_angle(relative_rotation(quats[parent_node], quats[parent_node + 1])))
    delta = _thumb_delta_vec(c, quats)
    delta = _project_out(delta, c.thumb_opp_axis)
    return float(_v_norm(delta))
