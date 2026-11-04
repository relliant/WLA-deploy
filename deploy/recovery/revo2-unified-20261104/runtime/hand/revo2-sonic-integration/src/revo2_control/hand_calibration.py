"""Per-user hand calibration for the glove -> Revo2 mapping.

The glove SDK streams ABSOLUTE per-bone quaternions, but "identity quat" is a
property of the glove rig, not a property of the user's anatomy. Real users
differ in thumb length, CMC rest angle, palm geometry, AND in how they put
the glove on. Without calibration the solve must rely on global constants
(``virdyn._OPP_REST_AZ = -0.836``, ``_OPP_GAIN = 1.20``, ``revo2_urdf.
_CURL_DEADZONE = 0.15``) that were fitted to ONE reference rig, so a real
user's commanded thumb opposition saturates at 30-70% of full and a flat
hand can render with a slight curl.

Standard fix (Manus / OptiTrack / Shadow teleop tutorials all do this):

  1. user holds REST pose (flat hand, fingers spread, thumb adducted) and
     hits a key  -> we record the 20 absolute quats and the current
     opposition azimuth as THIS user's zero.
  2. user holds FULL OPPOSITION pose (thumb root sweeps across the palm with
     little curl; this is NOT a pinch/contact target) and hits a key  -> we
     record the azimuth here; gain = URDF_metacarpal_upper /
     (full_az - rest_az). With the same idea per long-finger joint, we
     record the raw rest-pose rotation per joint so the curl pipeline can
     subtract the user's natural rest curvature instead of a global
     deadzone.
  3. ``save_calibration`` persists the result to
     ``~/.config/revo2/calibration_<side>.json`` so the next session
     auto-loads it; no recalibration unless the user wants to.

This module is the backward-compatible import facade for the data model,
capture helpers, solve helpers, and JSON persistence. NO glove I/O, NO GUI --
the viz wires keys to ``capture_rest`` / ``capture_full_opposition`` and the
per-frame solve takes the HandCalibration as an argument.
"""
from __future__ import annotations

from .hand_calibration_math import (
    v_norm as _v_norm,
    v_sub as _v_sub,
    vec3 as _vec3,
)
from .hand_calibration_constants import (
    CURRENT_SDK_POSITION_SIGNAL_VERSION,
    CURRENT_SIGNAL_VERSION,
    NUM_NODES,
    _FINGER_NODE_BASES,
    _MIN_THUMB_OPP_SWING_RAD,
    _THUMB_NODE_BASE,
    _TS_OPP_GAIN_BY_SIDE,
    _TS_OPP_REST_BY_SIDE,
    _URDF_METACARPAL_UPPER,
)
from .hand_calibration_capture import (
    capture_best_full_opposition,
    capture_best_thumb_bend,
    thumb_bend_capture_diagnostics,
    thumb_opposition_capture_diagnostics,
)
from .hand_calibration_finger_capture import capture_full_fist
from .hand_calibration_model import HandCalibration, Quat
from .hand_calibration_persistence import (
    default_calibration_path,
    load_calibration,
    save_calibration,
)
from .hand_calibration_pinch import capture_pinch
from .hand_calibration_rest_capture import capture_rest
from .hand_calibration_thumb import (
    _canonical_palm_basis_from_frame,
    _fit_thumb_flex_basis,
    _fit_thumb_task_flex_basis,
    _frame_from_rest_quats,
    _hydrate_thumb_zero_from_rest,
    _invalidate_thumb_bend,
    _invalidate_thumb_opposition,
    _rehydrate_canonical_rest_from_quats,
    _set_thumb_opp_axis_from_frame,
    _sanitize_current_signal_calibration,
    _thumb_bend_healthy,
    _thumb_bend_prox_span,
    _thumb_delta_vec,
    _thumb_joint,
    _thumb_opp_fraction_from_az,
    _thumb_opp_fraction_from_frame,
    _thumb_opposition_healthy,
    _thumb_opposition_span,
    _thumb_rel_rotvec_from_frame,
    _thumb_rel_rotvec_from_quats,
    _thumb_task_bend_score,
    _thumb_tip_vec_from_frame,
    _thumb_vb_basis_separation_deg,
    _thumb_vb_coefficients,
    _thumb_vb_required_separation_deg,
    _validate_thumb_bend_span,
    _validate_thumb_bend_vec_span,
    _validate_thumb_opposition_span,
    _validate_thumb_task_bend_span,
    _validate_thumb_vb_basis,
    thumb_flex_raw_from_quats,
    thumb_opposition_progress,
    thumb_task_flex_ratio,
    thumb_task_flex_status,
    thumb_task_opposition_ratio,
)
from .hand_calibration_thumb_capture import (
    capture_full_opposition,
    capture_thumb_bend,
)
from .hand_calibration_thumb_core import _read_rel_bone_angle
