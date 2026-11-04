"""Pinch calibration helpers."""
from __future__ import annotations


def default_pinch_scale() -> float:
    return 0.8


def capture_pinch(calibration, frame) -> None:
    """Record glove thumb-index tip distance at a real pinch."""
    from .pinch_ik import glove_pinch_distances
    d_TI, _d_TM = glove_pinch_distances(frame, calibration.side)
    calibration.pinch_ref_d = float(d_TI)
    calibration._has_pinch = True
