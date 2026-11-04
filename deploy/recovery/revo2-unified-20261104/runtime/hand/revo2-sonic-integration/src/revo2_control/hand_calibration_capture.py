"""Buffered calibration capture helpers for :mod:`hand_calibration`."""
from __future__ import annotations

import copy
import math
from typing import Dict, Optional

from .hand_calibration_math import (
    v_norm as _v_norm,
    v_sub as _v_sub,
)
from .hand_calibration_model import HandCalibration
from .hand_calibration_thumb_capture import (
    capture_full_opposition,
    capture_thumb_bend,
)
from .hand_calibration_thumb_core import (
    _thumb_rel_rotvec_from_quats,
    _thumb_rel_rotvec_from_frame,
)
from .hand_calibration_thumb_task import (
    _thumb_task_bend_score,
    _thumb_vb_basis_separation_deg,
    _thumb_vb_required_separation_deg,
)
from .hand_calibration_constants import _MIN_THUMB_OPP_SWING_RAD


def thumb_bend_capture_diagnostics(c: HandCalibration, frames) -> Dict[str, object]:
    """Summarize why buffered B capture did or did not find a usable frame."""
    best_sep = None
    best_motion = None
    candidate_count = 0
    zero = c.thumb_rel_zero_vec
    if zero is None and c.rest_quats:
        zero = _thumb_rel_rotvec_from_quats(c.rest_quats)
    for frame in (fr for fr in frames if fr is not None):
        try:
            live = _thumb_rel_rotvec_from_frame(frame)
        except Exception:
            continue
        candidate_count += 1
        if zero is None:
            full_vec = live
        else:
            full_vec = _v_sub(live, zero)
        motion_deg = math.degrees(_v_norm(full_vec))
        if best_motion is None or motion_deg > best_motion:
            best_motion = motion_deg
        sep = _thumb_vb_basis_separation_deg(c, full_vec)
        if sep is not None and (best_sep is None or sep > best_sep):
            best_sep = sep
    return {
        "candidate_count": candidate_count,
        "best_separation_deg": best_sep,
        "required_separation_deg": _thumb_vb_required_separation_deg(),
        "best_motion_deg": best_motion,
    }


def thumb_opposition_capture_diagnostics(
        c: HandCalibration, frames) -> Dict[str, object]:
    """Summarize buffered V capture swing against the captured C/rest pose."""
    from .thumb_task_space import thumb_opposition_azimuth
    max_swing = None
    candidate_count = 0
    for frame in (fr for fr in frames if fr is not None):
        try:
            az = thumb_opposition_azimuth(frame, c.side, c.palm_basis)
        except Exception:
            continue
        candidate_count += 1
        swing = abs(float(az) - c.rest_az_rad)
        if max_swing is None or swing > max_swing:
            max_swing = swing
    return {
        "candidate_count": candidate_count,
        "max_swing_deg": None if max_swing is None else math.degrees(max_swing),
        "required_swing_deg": math.degrees(_MIN_THUMB_OPP_SWING_RAD),
    }


def capture_best_full_opposition(
        cal: HandCalibration, frames) -> Optional[object]:
    """Capture V from a BUFFER of recent frames, picking the strongest sweep."""
    if not cal._has_rest:
        raise ValueError(
            "capture rest pose (C) before capturing full opposition (V)")
    from .thumb_task_space import thumb_opposition_azimuth
    ranked = sorted(
        (fr for fr in frames if fr is not None),
        key=lambda fr: abs(
            thumb_opposition_azimuth(fr, cal.side, cal.palm_basis)
            - cal.rest_az_rad),
        reverse=True,
    )
    for frame in ranked:
        trial = copy.deepcopy(cal)
        try:
            capture_full_opposition(trial, frame)
        except ValueError:
            continue
        cal.__dict__.update(trial.__dict__)
        return frame
    return None


def capture_best_thumb_bend(cal: HandCalibration, frames) -> Optional[object]:
    """Capture B from a BUFFER, picking the largest valid thumb flex span."""
    if not cal._has_rest:
        raise ValueError(
            "capture rest pose (C) before capturing thumb bend (B)")
    best_trial = None
    best_frame = None
    for frame in (fr for fr in frames if fr is not None):
        trial = copy.deepcopy(cal)
        try:
            capture_thumb_bend(trial, frame)
        except ValueError:
            continue
        if (best_trial is None
                or _thumb_task_bend_score(trial)
                > _thumb_task_bend_score(best_trial)):
            best_trial = trial
            best_frame = frame
    if best_trial is None:
        return None
    cal.__dict__.update(best_trial.__dict__)
    return best_frame
