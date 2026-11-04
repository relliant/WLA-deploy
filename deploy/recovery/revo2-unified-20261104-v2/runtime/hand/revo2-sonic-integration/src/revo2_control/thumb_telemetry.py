"""Pure thumb telemetry helpers for Revo2 HUD diagnostics."""
from __future__ import annotations

from .hand_calibration_model import HandCalibration
from .hand_calibration_thumb_task import (
    thumb_task_flex_ratio,
    thumb_task_flex_status,
    thumb_task_opposition_ratio,
)


def thumb_opp_azimuth_telemetry(frame, side: str = "right", palm_basis=None):
    """Raw task-space opposition azimuth for HUD/debug output."""
    from .thumb_task_space import thumb_opposition_azimuth
    return {"opp_az": float(
        thumb_opposition_azimuth(frame, side=side, palm_basis=palm_basis))}


def thumb_opp_task_telemetry(frame, side: str = "right", calibration=None):
    """Diagnostic dict for the current task-space thumb-opposition path."""
    palm_basis = None
    if (calibration is not None and calibration.has_rest
            and calibration.palm_basis is not None):
        palm_basis = calibration.palm_basis
    opp_az = thumb_opp_azimuth_telemetry(
        frame, side=side, palm_basis=palm_basis)["opp_az"]
    if calibration is not None:
        try:
            opp_ratio = thumb_task_opposition_ratio(calibration, frame)
        except Exception:
            opp_ratio = None
        if opp_ratio is not None:
            cmd = opp_ratio * 1.5707963
        else:
            cmd = calibration.apply_thumb_opposition(opp_az)
        calibrated = bool(calibration.has_rest
                          and calibration.has_full_opposition
                          and calibration.gain != 0.0)
    else:
        cmd = HandCalibration(side=side).apply_thumb_opposition(opp_az)
        calibrated = False
    flex_ratio = None
    flex_source = "fallback"
    flex_reason = "missing calibration"
    if calibration is not None:
        try:
            flex_ratio = thumb_task_flex_ratio(calibration, frame)
            flex_source, flex_reason = thumb_task_flex_status(calibration)
        except Exception:
            flex_ratio = None
            flex_source = "fallback"
            flex_reason = "status error"
        if flex_ratio is not None:
            flex_source = "task-space"
    return {
        "opp_az": float(opp_az),
        "cmd_clamped_rad": float(cmd),
        "source": "calibrated" if calibrated else "fallback",
        "flex_ratio": None if flex_ratio is None else float(flex_ratio),
        "flex_source": flex_source,
        "flex_reason": flex_reason,
    }
