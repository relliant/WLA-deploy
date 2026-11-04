"""Fit current-version thumb task-space calibration from saved diagnostic clips.

This is intentionally small and offline: it consumes already-recorded frames
and returns a HandCalibration with current C/V/B thumb anchors. It is used to recover
from old calibration files that migrate with G/N preserved but
without task-space thumb V/B anchors.
"""
from __future__ import annotations

import copy
from typing import Iterable, List

from .hand_calibration_model import HandCalibration
from .hand_calibration_rest_capture import capture_rest
from .hand_calibration_thumb import _hydrate_thumb_zero_from_rest
from .hand_calibration_thumb_capture import (
    capture_full_opposition,
    capture_thumb_bend,
)
from .hand_calibration_thumb_task import (
    _thumb_task_bend_score,
)
from .thumb_task_space import thumb_opposition_azimuth


def _frame_list(frames: Iterable) -> List:
    out = list(frames)
    if not out:
        raise ValueError("diagnostic phase has no frames")
    return out


def _capture_rest_preserving_gn(cal: HandCalibration, rest_frames) -> HandCalibration:
    """Capture current thumb C from diagnostic rest while preserving old G/N data."""
    rest = _frame_list(rest_frames)
    had_full_fist = cal.has_full_fist
    finger_full = {
        k: v for k, v in cal.finger_full_rad.items()
        if "thumb" not in k
    }
    sdk_finger_full = {
        k: v for k, v in cal.sdk_position_finger_full_rad.items()
        if "thumb" not in k
    }
    had_pinch = cal.has_pinch
    pinch_ref_d = cal.pinch_ref_d

    capture_rest(cal, rest[len(rest) // 2])

    if had_full_fist and finger_full:
        cal.finger_full_rad = dict(finger_full)
        cal._has_full_fist = True
    if sdk_finger_full:
        cal.sdk_position_finger_full_rad = dict(sdk_finger_full)
    if had_pinch:
        cal.pinch_ref_d = pinch_ref_d
        cal._has_pinch = True
    return cal


def _ensure_rest(cal: HandCalibration, rest_frames) -> HandCalibration:
    if rest_frames is not None:
        return _capture_rest_preserving_gn(cal, rest_frames)
    if cal.has_rest:
        if cal.thumb_tip_rest_vec is None and cal.rest_quats:
            # Internal migration helper: old v4/v5 JSON can have rest quats but
            # no current-version task-space rest vector.
            if not _hydrate_thumb_zero_from_rest(cal):
                raise ValueError(
                    "base calibration rest cannot be hydrated; pass rest_frames")
        return cal
    if rest_frames is None:
        raise ValueError(
            "base calibration has no rest pose; pass rest_frames to fit C")
    rest = _frame_list(rest_frames)
    capture_rest(cal, rest[len(rest) // 2])
    return cal


def _capture_best_opposition(cal: HandCalibration, frames) -> HandCalibration:
    ranked = sorted(
        _frame_list(frames),
        key=lambda fr: abs(
            thumb_opposition_azimuth(fr, cal.side, cal.palm_basis)
            - cal.rest_az_rad),
        reverse=True,
    )
    last_error = None
    for frame in ranked:
        trial = copy.deepcopy(cal)
        try:
            capture_full_opposition(trial, frame)
        except ValueError as exc:
            last_error = exc
            continue
        return trial
    detail = f": {last_error}" if last_error is not None else ""
    raise ValueError(f"no usable straight_sweep frame for V capture{detail}")


def _capture_best_thumb_bend(cal: HandCalibration, frames) -> HandCalibration:
    best = None
    last_error = None
    for frame in _frame_list(frames):
        trial = copy.deepcopy(cal)
        try:
            capture_thumb_bend(trial, frame)
        except ValueError as exc:
            last_error = exc
            continue
        if best is None or _thumb_task_bend_score(trial) > _thumb_task_bend_score(best):
            best = trial
    if best is not None:
        return best
    detail = f": {last_error}" if last_error is not None else ""
    raise ValueError(f"no usable bend_only frame for B capture{detail}")


def fit_thumb_task_calibration(
    *,
    straight_sweep_frames: Iterable,
    bend_only_frames: Iterable,
    base_calibration: HandCalibration | None = None,
    rest_frames: Iterable | None = None,
    side: str = "right",
) -> HandCalibration:
    """Return a current-version calibration fitted from diagnostic phases.

    If ``rest_frames`` is provided, its midpoint is captured as current C even when
    the base calibration has an old rest pose; long-finger G and pinch N data
    from the base are restored afterward. V is chosen as the
    straight-sweep frame farthest from rest in task-space azimuth; B is chosen
    as the bend-only frame with the largest valid current thumb signal.
    """
    if base_calibration is None:
        cal = HandCalibration(side=side)
    else:
        cal = copy.deepcopy(base_calibration)
        side = cal.side
    cal.side = side
    cal = _ensure_rest(cal, rest_frames)
    cal = _capture_best_opposition(cal, straight_sweep_frames)
    cal = _capture_best_thumb_bend(cal, bend_only_frames)
    return cal
