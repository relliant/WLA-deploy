"""Quaternion glove-frame to Revo2 joint-angle and command solve."""
from __future__ import annotations

from typing import Dict, List, Tuple

from .glove_node_indices import _GLOVE_FINGER_BASE, _GLOVE_THUMB_BASE
from .hand_calibration_model import HandCalibration
from .hand_calibration_thumb_task import (
    thumb_flex_raw_from_quats,
    thumb_opposition_progress,
    thumb_task_flex_ratio,
    thumb_task_opposition_ratio,
)
from .revo2_joint_mapping import (
    _default_limits,
    _side_finger_slot_joints,
    _side_thumb_flex_joints,
    _side_thumb_opp_joint,
    revo2_positions_from_angles,
)


# Per-joint curl remap applied to the raw _rel_bone_angle BEFORE clamping into
# the URDF upper limit. Two corrections are baked in:
#
# DEADZONE: a real "straight" hand still reads ~0.10-0.20 rad per segment due
# to natural joint curvature + sensor noise + the glove's strap not lining
# bones up perfectly. With a pure gain this rest noise gets multiplied and
# the rendered hand looks slightly curled when the user's hand is flat. We
# subtract _CURL_DEADZONE first so anything inside the rest band maps to 0.
#
# GAIN: per-segment glove relative rotation saturates around 0.85 rad at a
# real full curl (bone-to-bone articulation limit), well below the URDF
# joint upper limits (1.41 proximal / 1.63 distal). After deadzone the
# usable range is 0.85 - 0.15 = 0.70 rad, and the gain stretches that to
# cover the full URDF range:
#     gained = max(0, raw - _CURL_DEADZONE) * _CURL_GAIN_*
#     proximal: (0.85 - 0.15) * 2.0 = 1.40 rad  (clamps near 1.41 upper -> ~990/1000)
#     distal:   (0.85 - 0.15) * 2.3 = 1.61 rad  (clamps near 1.63 upper -> ~990/1000)
# A "straight" hand with rest noise 0.10 maps to 0; a slight bend 0.20
# becomes (0.05)*2.0=0.10 rad (~70/1000), so light motion is still visible.
# Thumb segments aren't separately gained: the thumb URDF limit (1.03) is
# already close to the glove's saturation reading, so it reaches its own
# limit without help.
_CURL_DEADZONE = 0.15         # rad: rest-pose sensor noise band (~8.6 deg)
_CURL_GAIN_PROXIMAL = 2.00    # (0.85 - 0.15) * 2.0 = 1.40, clamps at 1.41
_CURL_GAIN_DISTAL = 2.30      # (0.85 - 0.15) * 2.3 = 1.61, clamps at 1.63
_SLOT_TO_FINGER = {2: "index", 3: "middle", 4: "ring", 5: "pinky"}


def _glove_quats(frame) -> List[Tuple[float, float, float, float]]:
    """20 per-node wxyz quats from a GloveFrame snapshot (.quaternions) or any
    object exposing the same attribute. We deliberately read the snapshot list
    (not the ctypes .quaternion[i][j]) so this READ-ONLY viz helper never has to
    touch the SDK structs."""
    qs = getattr(frame, "quaternions", None)
    if qs is None:
        raise TypeError(
            "frame must expose .quaternions (a GloveFrame snapshot of 20 wxyz "
            "quats); raw ctypes GloveMocapData is not accepted here")
    return [tuple(q) for q in qs]


def _rel_bone_angle(quats, parent_node: int, child_node: int) -> float:
    """Unsigned rotation angle (rad, [0, pi]) of the relative rotation between
    two ABSOLUTE bone quaternions: angle(conj(norm(parent)) * norm(child)).

    This is the same raw quaternion signal family the glove SDK / mHand Studio
    use to pose a bone: it is the real flexion at that joint regardless of the
    hand's global orientation. Calibration, when supplied, remaps this raw
    signal through the user's C/V/B/G anchors. Straight joint -> ~0; fully
    curled -> ~the URDF limit.
    Imported lazily from revo2_control.quat to keep this module's top-level
    imports free of anything beyond numpy (the read-only guarantee)."""
    from .quat import relative_rotation, rotation_angle
    return rotation_angle(relative_rotation(quats[parent_node], quats[child_node]))


def _clamp(v: float, lo: float, hi: float) -> float:
    return lo if v < lo else (hi if v > hi else v)


def _joint_limit_reader(tree: "JointTree | None", side: str):
    fallback_limits = _default_limits(side)

    def limit(joint_name: str) -> float:
        if tree is not None and joint_name in tree.joints:
            return tree.joints[joint_name].upper
        return fallback_limits[joint_name]

    return limit


def _remap_finger_curl(raw: float, gain: float, joint_name: str, upper: float,
                       calibration=None) -> float:
    if calibration is not None:
        return calibration.apply_finger_curl(joint_name, raw, gain, upper)
    return max(0.0, raw - _CURL_DEADZONE) * gain


def _solve_long_finger_angles(quats, finger_slots, limit,
                              calibration=None) -> Dict[str, float]:
    # Proximal = base->base+1, distal = base+1->base+2. Calibration, when
    # present, supplies per-user rest zeros instead of the global deadzone.
    angles: Dict[str, float] = {}
    for slot, (prox_jn, dist_jn) in finger_slots.items():
        base = _GLOVE_FINGER_BASE[_SLOT_TO_FINGER[slot]]
        prox_upper = limit(prox_jn)
        dist_upper = limit(dist_jn)
        a_prox = _remap_finger_curl(
            _rel_bone_angle(quats, base, base + 1),
            _CURL_GAIN_PROXIMAL, prox_jn, prox_upper,
            calibration=calibration)
        a_dist = _remap_finger_curl(
            _rel_bone_angle(quats, base + 1, base + 2),
            _CURL_GAIN_DISTAL, dist_jn, dist_upper,
            calibration=calibration)
        angles[prox_jn] = _clamp(a_prox, 0.0, prox_upper)
        angles[dist_jn] = _clamp(a_dist, 0.0, dist_upper)
    return angles


def _thumb_palm_basis(calibration):
    if (calibration is not None and calibration.has_rest
            and calibration.palm_basis is not None):
        return calibration.palm_basis
    return None


def _solve_thumb_opposition_angle(frame, thumb_opp: str, limit, side: str,
                                  calibration, palm_basis) -> float:
    # Opposition is task-space thumb-tip azimuth; calibration remaps it through
    # C/V when available, otherwise the per-side fallback keeps ThumbAux live.
    from .thumb_task_space import thumb_opposition_azimuth

    opp_az = thumb_opposition_azimuth(frame, side=side, palm_basis=palm_basis)
    if calibration is not None and calibration.has_rest:
        opp_ratio = thumb_task_opposition_ratio(calibration, frame)
        if opp_ratio is not None:
            mc = opp_ratio * limit(thumb_opp)
        else:
            mc = calibration.apply_thumb_opposition(opp_az)
    else:
        mc = HandCalibration(side=side).apply_thumb_opposition(opp_az)
    return _clamp(mc, 0.0, limit(thumb_opp))


def _solve_thumb_flex_angle(frame, quats, thumb_prox_jn: str, limit,
                            calibration) -> float:
    tb = _GLOVE_THUMB_BASE
    a_tprox = _rel_bone_angle(quats, tb, tb + 1)
    if calibration is not None:
        task_ratio = thumb_task_flex_ratio(calibration, frame)
        if task_ratio is not None:
            px = task_ratio * limit(thumb_prox_jn)
        else:
            a_tprox = thumb_flex_raw_from_quats(calibration, quats, tb)
            opp_progress = thumb_opposition_progress(calibration, frame)
            if calibration.has_full_opposition and (
                    opp_progress > 0.15 or a_tprox < 0.30):
                px = 0.0
            else:
                px = calibration.apply_finger_curl(
                    thumb_prox_jn, a_tprox, _CURL_GAIN_PROXIMAL,
                    limit(thumb_prox_jn))
    else:
        px = max(0.0, a_tprox - _CURL_DEADZONE) * _CURL_GAIN_PROXIMAL
    return _clamp(px, 0.0, limit(thumb_prox_jn))


def _solve_thumb_angles(frame, quats, thumb_flex, thumb_opp, limit, side: str,
                        calibration=None) -> Dict[str, float]:
    # Opposition is task-space thumb-tip azimuth; flexion is the high-SNR
    # thumb chain relative rotation with the calibrated C/V/B split when present.
    # The v9 thumb flexion path uses a relative-rotation vector basis so V
    # captures root opposition, B captures palm curl, and the solve separates
    # ThumbAux from Thumb.
    thumb_prox_jn, thumb_dist_jn = thumb_flex
    palm_basis = _thumb_palm_basis(calibration)
    thumb_flex_angle = _solve_thumb_flex_angle(
        frame, quats, thumb_prox_jn, limit, calibration)
    angles: Dict[str, float] = {
        thumb_opp: _solve_thumb_opposition_angle(
            frame, thumb_opp, limit, side, calibration, palm_basis),
        thumb_prox_jn: thumb_flex_angle,
        thumb_dist_jn: thumb_flex_angle,
    }
    return angles


def _apply_pinch_preview(angles: Dict[str, float], frame,
                         tree: "JointTree | None", side: str,
                         calibration, limit) -> None:
    try:
        from .pinch_ik import pinch_blend, SOLVED_JOINTS
        names4 = SOLVED_JOINTS(side)
        q_curl4 = [angles[n] for n in names4]
        q_b, wI, wM = pinch_blend(
            frame, tree, side, q_curl4, calibration=calibration)
        angles[names4[0]] = _clamp(
            float(q_b[0]), 0.0, limit(names4[0]))
        angles[names4[1]] = _clamp(
            float(q_b[1]), 0.0, limit(names4[1]))
        angles[f"{side}_thumb_distal_joint"] = angles[names4[1]]
        if wI > 0.0:
            angles[names4[2]] = _clamp(
                float(q_b[2]), 0.0, limit(names4[2]))
            angles[f"{side}_index_distal_joint"] = _clamp(
                angles[names4[2]] * 1.155, 0.0,
                limit(f"{side}_index_distal_joint"))
        if wM > 0.0:
            angles[names4[3]] = _clamp(
                float(q_b[3]), 0.0, limit(names4[3]))
            angles[f"{side}_middle_distal_joint"] = _clamp(
                angles[names4[3]] * 1.155, 0.0,
                limit(f"{side}_middle_distal_joint"))
    except Exception:
        pass  # pinch IK is a preview enhancement; never break the base solve


def _apply_optional_pinch_preview(apply_pinch: bool, angles: Dict[str, float],
                                  frame, tree: "JointTree | None", side: str,
                                  calibration, limit) -> None:
    if apply_pinch:
        _apply_pinch_preview(angles, frame, tree, side, calibration, limit)


def revo2_joint_angles_from_glove(frame,
                                  tree: "JointTree | None" = None,
                                  side: str = "right",
                                  calibration=None,
                                  apply_pinch: bool = True) -> Dict[str, float]:
    """Map one absolute-quaternion glove frame to 11 Revo2 joint angles.

    Finger and thumb solve details live in the private helpers below. Pinch is
    a preview-only overlay; callers that produce real 6-channel drive commands
    must pass ``apply_pinch=False``.
    """
    quats = _glove_quats(frame)
    limit = _joint_limit_reader(tree, side)

    angles = _solve_long_finger_angles(
        quats, _side_finger_slot_joints(side), limit,
        calibration=calibration)
    angles.update(_solve_thumb_angles(
        frame, quats, _side_thumb_flex_joints(side),
        _side_thumb_opp_joint(side), limit, side,
        calibration=calibration))

    _apply_optional_pinch_preview(
        apply_pinch, angles, frame, tree, side, calibration, limit)
    return angles


def glove_frame_to_revo2_positions_cf(frame,
                                      tree: "JointTree | None" = None,
                                      side: str = "right",
                                      calibration=None) -> List[int]:
    """Quaternion glove frame -> 6 Revo2 channel positions (0..1000).

    Chains the calibrated-or-fallback maps: the glove's absolute per-bone quats ->
    11 joint angles (revo2_joint_angles_from_glove) -> 6 channel positions
    (revo2_positions_from_angles). The result is the exact 6-vector
    [Thumb, ThumbAux, Index, Middle, Ring, Pinky] we render AND can send to the
    real hand, so the screen shows what the hand is commanded to do -- with NO
    legacy FlexCalibration bend-sum path. ``frame`` must expose
    ``.quaternions`` (a GloveFrame snapshot or RecordedFrame); ``tree``'s joint
    limits are used if given, else the module's URDF ground-truth limits.

    This is the VIZ/teleop solve. When ``calibration`` is supplied it applies the
    user's C/V/B/G anchors; otherwise it uses the global fallback constants.

    FIREWALL (Issue 2): this is the DRIVE/positions path -- the 6-vector it
    returns can be sent to the REAL hand. The pinch-IK overlay is preview-only
    (spec §6, "不碰真手驱动路径"), so we solve with apply_pinch=False. The GUI
    preview mesh keeps apply_pinch=True (default) so pinch still SHOWS on screen.
    """
    angles = revo2_joint_angles_from_glove(frame, tree, side=side,
                                            calibration=calibration,
                                            apply_pinch=False)
    return revo2_positions_from_angles(angles, tree=tree, side=side)
