"""Hand calibration data model and per-frame apply helpers."""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Dict, List, Tuple

from .hand_calibration_constants import (
    CURRENT_SDK_POSITION_SIGNAL_VERSION,
    CURRENT_SIGNAL_VERSION,
    _PINCH_REF_NOMINAL,
    _TS_OPP_GAIN_BY_SIDE,
    _TS_OPP_REST_BY_SIDE,
    _URDF_METACARPAL_UPPER,
)
from .hand_calibration_pinch import default_pinch_scale

Quat = Tuple[float, float, float, float]
_FINGER_ZERO_MAX_RAD = 0.5
_FINGER_MIN_SPAN_RAD = 0.2


def _clamp_to_upper(value: float, upper: float) -> float:
    if value > upper:
        return float(upper)
    return float(value)


def _finger_curl_calibration_values(calibration, joint_name: str):
    if not calibration._has_rest:
        return None, None
    return (
        calibration.finger_zero_rad.get(joint_name),
        calibration.finger_full_rad.get(joint_name),
    )


def _full_calibrated_finger_curl(raw: float, zero_jn, full_jn,
                                 upper: float):
    if zero_jn is None or zero_jn > _FINGER_ZERO_MAX_RAD:
        return None
    if full_jn is None:
        return None
    span = full_jn - zero_jn
    if span < _FINGER_MIN_SPAN_RAD:
        return None
    progress = max(0.0, raw - zero_jn) / span
    return _clamp_to_upper(progress * upper, upper)


def _finger_fallback_zero(zero_jn) -> float:
    if zero_jn is not None and zero_jn <= _FINGER_ZERO_MAX_RAD:
        return zero_jn
    from .revo2_urdf import _CURL_DEADZONE
    return _CURL_DEADZONE


@dataclass
class HandCalibration:
    """Per-user calibration for one hand (right or left).

    Fields:
      side             : "right" | "left".
      rest_quats       : the 20 wxyz quats at REST pose (flat hand, thumb
                         naturally adducted). Recorded so future logic can
                         compare runtime quats against this zero.
      rest_az_rad      : opposition azimuth at REST -- the user's zero for
                         the metacarpal joint.
      full_opp_az_rad  : opposition azimuth at FULL OPPOSITION -- the upper
                         bound for the metacarpal joint.
      gain             : URDF_upper / (full_opp_az - rest_az). Set when
                         capture_full_opposition runs.
      finger_zero_rad  : per-joint raw _rel_bone_angle at REST. Subtracted
                         from runtime raw before the curl gain so a user
                         whose flat-hand reads 0.12 rad gets 0 rendered.
                         Keys are "<side>_<finger>_<proximal|distal>_joint".

    Internal flags ``_has_rest`` / ``_has_full_opposition`` track whether
    each capture has run, so the apply path can fall back to the legacy
    global constants when the user hasn't calibrated yet.
    """
    side: str = "right"
    signal_version: int = CURRENT_SIGNAL_VERSION
    rest_quats: List[Quat] = field(default_factory=list)
    # palm_basis: dict captured at C with keys palm_normal / up / lateral
    # (each unit 3-tuple in WRIST-LOCAL studio-remapped frame) plus the
    # rms_coplanarity_err and wrist_off_identity_rad diagnostics. Used as
    # the palm basis at every live frame -- so the task-space opposition
    # azimuth (thumb_task_space.thumb_opposition_azimuth) stays heading-stable
    # under any wrist orientation. None until C is pressed; the solve then
    # falls back to axes derived live from the frame's own geometry.
    palm_basis: dict = field(default_factory=lambda: None)
    rest_az_rad: float = 0.0
    full_opp_az_rad: float = 0.0
    gain: float = 0.0
    finger_zero_rad: Dict[str, float] = field(default_factory=dict)
    # full_fist: per-joint raw _rel_bone_angle at the user's natural fist
    # pose. Used by apply_finger_curl to fit a PER-JOINT gain instead of one
    # global gain shared by all 8 long-finger joints. Without this, three
    # fingers in the same intentional fist render at visibly different
    # angles because their raw readings differ.
    finger_full_rad: Dict[str, float] = field(default_factory=dict)
    # v5 thumb-flex basis. The raw ThumbFinger->ThumbFinger1 relative rotation
    # is represented as a signed rotation vector in the parent frame. REST
    # stores the zero vector, V stores the opposition direction to remove, and
    # B stores the flexion direction/span that remains.
    thumb_rel_zero_vec: Tuple[float, float, float] | None = None
    thumb_opp_axis: Tuple[float, float, float] | None = None
    thumb_opp_full_vec: Tuple[float, float, float] | None = None
    thumb_flex_full_vec: Tuple[float, float, float] | None = None
    thumb_bend_full_vec: Tuple[float, float, float] | None = None
    thumb_flex_axis: Tuple[float, float, float] | None = None
    thumb_flex_full_rad: float = 0.0
    # v6 thumb task-space anchors. These are palm-frame wrist->thumb-tip
    # vectors: C/rest, V/full opposition, and B/full bend. Runtime uses the
    # opposition azimuth to account for metacarpal motion, then maps the
    # remaining B-direction thumb-tip displacement to thumb_proximal.
    thumb_tip_rest_vec: Tuple[float, float, float] | None = None
    thumb_tip_full_opp_vec: Tuple[float, float, float] | None = None
    thumb_tip_full_bend_vec: Tuple[float, float, float] | None = None
    thumb_tip_full_bend_az_rad: float = 0.0
    thumb_task_flex_axis: Tuple[float, float, float] | None = None
    thumb_task_flex_full_span: float = 0.0
    _has_rest: bool = False
    _has_full_opposition: bool = False
    _has_full_fist: bool = False
    _has_thumb_bend: bool = False
    # PINCH scale calibration (N key). Additive + orthogonal to the opposition
    # signal -> NO signal_version bump. pinch_ref_d is the glove thumb-index tip
    # distance captured at a real pinch; used to scale the pinch-IK targets so
    # the user's contact maps to the robot's tips touching. Defaults to
    # uncalibrated (fallback scale) when absent.
    pinch_ref_d: float = 0.0
    _has_pinch: bool = False
    # Optional SDK position[20][3] calibration. These are deliberately separate
    # from the quaternion/FK raw fields above: the units and zero/full readings
    # are geometric node-angle/azimuth signals from the SDK solved skeleton.
    sdk_position_signal_version: int = CURRENT_SDK_POSITION_SIGNAL_VERSION
    sdk_position_rest_az_rad: float = 0.0
    sdk_position_full_opp_az_rad: float = 0.0
    sdk_position_finger_zero_rad: Dict[str, float] = field(default_factory=dict)
    sdk_position_finger_full_rad: Dict[str, float] = field(default_factory=dict)
    _has_sdk_position_rest: bool = False
    _has_sdk_position_full_opposition: bool = False

    @property
    def has_rest(self) -> bool:
        return self._has_rest

    @property
    def has_full_opposition(self) -> bool:
        return self._has_full_opposition

    @property
    def has_full_fist(self) -> bool:
        return self._has_full_fist

    @property
    def has_thumb_bend(self) -> bool:
        return self._has_thumb_bend

    @property
    def has_pinch(self) -> bool:
        return self._has_pinch

    @property
    def has_sdk_position_rest(self) -> bool:
        return self._has_sdk_position_rest

    @property
    def has_sdk_position_full_opposition(self) -> bool:
        return self._has_sdk_position_full_opposition

    def pinch_scale(self) -> float:
        if self._has_pinch and self.pinch_ref_d > 1e-6:
            return default_pinch_scale() * (_PINCH_REF_NOMINAL / self.pinch_ref_d)
        return default_pinch_scale()

    def apply_thumb_opposition(self, raw_az_rad: float) -> float:
        """Convert a runtime palm-plane azimuth to a metacarpal joint angle
        in ``[0, URDF_upper]``.

        Calibrated path: the gain is SIGNED (sign(full_az - rest_az)) so the
        product (raw - rest_az) * gain is always non-negative when the user
        moves toward opposition and non-positive when they extend. We treat
        anything <= 0 as 'no opposition' (clamp to 0).

        Rest-only path (rest C captured, full-opposition V NOT): subtract the
        USER's captured rest azimuth (so a hand at rest maps to 0), then use the
        ABSOLUTE sweep magnitude with a conservative per-side gain. At C-only
        time we do not yet know whether this user's thumb-root sweep increases
        or decreases the task-space azimuth; using signed fallback here can
        freeze ThumbAux at 0 for a perfectly valid opposite-direction sweep.

        Uncalibrated path: canonical task-space fallback
            cmd = (raw - _TS_OPP_REST_BY_SIDE[side]) * _TS_OPP_GAIN_BY_SIDE[side]
        where raw is the task-space opposition azimuth (thumb_task_space).
        The rest is the identity-rig azimuth (~-0.910).  Canonical mirrored
        geometry has the same raw direction on both sides, so the fallback
        gain is positive for both hands; it must not apply handedness twice.
        """
        if self._has_rest and self._has_full_opposition and self.gain != 0.0:
            cmd = (raw_az_rad - self.rest_az_rad) * self.gain
        elif self._has_rest and math.isfinite(self.rest_az_rad):
            # rest-only: honor the captured zero. Direction is unknown until V,
            # so keep the thumb root responsive in either sweep direction.
            gain = _TS_OPP_GAIN_BY_SIDE.get(self.side, 4.23)
            cmd = abs(raw_az_rad - self.rest_az_rad) * abs(gain)
        else:
            rest = _TS_OPP_REST_BY_SIDE.get(self.side, -0.910)
            gain = _TS_OPP_GAIN_BY_SIDE.get(self.side, 4.23)
            cmd = (raw_az_rad - rest) * gain
        if cmd < 0.0:
            cmd = 0.0
        if cmd > _URDF_METACARPAL_UPPER:
            cmd = _URDF_METACARPAL_UPPER
        return float(cmd)

    def apply_finger_curl(self, joint_name: str, raw: float,
                          gain: float, upper: float) -> float:
        """Convert a runtime _rel_bone_angle to a clamped URDF joint angle.

        Three paths, in order of preference:

        1. FULL CALIBRATION (rest C + fist G): per-joint zero AND per-joint
           gain. Each joint reaches its URDF upper at its captured fist
           reading. Solves the 'three fingers in a fist render at different
           angles' bug, which a single global gain can't.

               cmd = (raw - zero[jn]) / (full[jn] - zero[jn]) * upper

        2. REST-ONLY CALIBRATION (rest C only): per-joint zero, GLOBAL gain.
           Better than nothing -- straight hand renders straight -- but the
           full-curl range varies per joint so saturation is uneven.

               cmd = max(0, raw - zero[jn]) * GLOBAL_GAIN

        3. UNCALIBRATED: GLOBAL deadzone AND GLOBAL gain. Legacy default.

               cmd = max(0, raw - GLOBAL_DEADZONE) * GLOBAL_GAIN

        Every path clamps to [0, upper]. Robust against a forged
        has_full_fist with no has_rest (falls through to path 3).
        """
        zero_jn, full_jn = _finger_curl_calibration_values(self, joint_name)
        full_curl = _full_calibrated_finger_curl(
            raw, zero_jn, full_jn, upper)
        if full_curl is not None:
            return full_curl
        zero = _finger_fallback_zero(zero_jn)
        gained = max(0.0, raw - zero) * gain
        return _clamp_to_upper(gained, upper)
