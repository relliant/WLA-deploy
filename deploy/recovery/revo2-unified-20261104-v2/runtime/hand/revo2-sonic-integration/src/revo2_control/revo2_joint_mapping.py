"""Revo2 six-channel command to URDF joint-angle mapping."""
from __future__ import annotations

from typing import Dict, Optional, Sequence, Tuple, List

from .safety import POS_MAX, THUMB_MAX


def _side_finger_slot_joints(side: str) -> Dict[int, Tuple[str, str]]:
    """Revo2 channel slot -> the (proximal, distal) joint pair it drives."""
    return {
        2: (f"{side}_index_proximal_joint", f"{side}_index_distal_joint"),
        3: (f"{side}_middle_proximal_joint", f"{side}_middle_distal_joint"),
        4: (f"{side}_ring_proximal_joint", f"{side}_ring_distal_joint"),
        5: (f"{side}_pinky_proximal_joint", f"{side}_pinky_distal_joint"),
    }


def _side_thumb_flex_joints(side: str) -> Tuple[str, str]:
    return (f"{side}_thumb_proximal_joint", f"{side}_thumb_distal_joint")


def _side_thumb_opp_joint(side: str) -> str:
    return f"{side}_thumb_metacarpal_joint"


def revolute_joint_names(side: str = "right") -> Tuple[str, ...]:
    """The 11 revolute joint names for a side, in a stable order."""
    return (
        _side_thumb_opp_joint(side),
        *_side_thumb_flex_joints(side),
        *[j for pair in _side_finger_slot_joints(side).values() for j in pair],
    )


# Backward-compatible right-hand constants (some other modules import these).
_FINGER_SLOT_JOINTS = _side_finger_slot_joints("right")
_THUMB_FLEX_JOINTS = _side_thumb_flex_joints("right")
_THUMB_OPP_JOINT = _side_thumb_opp_joint("right")
REVOLUTE_JOINT_NAMES = revolute_joint_names("right")


# upper limits (rad) read from the URDF / CTX ground truth; used by the mapping
# when no parsed tree is supplied. Keyed per side.
def _default_limits(side: str = "right") -> Dict[str, float]:
    return {
        _side_thumb_opp_joint(side): 1.57,
        f"{side}_thumb_proximal_joint": 1.03,
        f"{side}_thumb_distal_joint": 1.03,
        f"{side}_index_proximal_joint": 1.41,
        f"{side}_index_distal_joint": 1.63,
        f"{side}_middle_proximal_joint": 1.41,
        f"{side}_middle_distal_joint": 1.63,
        f"{side}_ring_proximal_joint": 1.41,
        f"{side}_ring_distal_joint": 1.63,
        f"{side}_pinky_proximal_joint": 1.41,
        f"{side}_pinky_distal_joint": 1.63,
    }


# Backward-compatible right-hand limits table.
_LIMITS = _default_limits("right")


def _frac(value: float, full_scale: float = POS_MAX) -> float:
    """Clamp a channel command to [0,1] using that channel's full scale."""
    return max(0.0, min(1.0, float(value) / float(full_scale)))


def _resolve_mapping_side(tree, side: Optional[str]) -> str:
    if side is not None:
        return side
    return tree.side if tree is not None else "right"


def _limit_reader(tree, side: str):
    fallback_limits = _default_limits(side)

    def limit(joint_name: str) -> float:
        if tree is not None and joint_name in tree.joints:
            return tree.joints[joint_name].upper
        return fallback_limits[joint_name]

    return limit


def _set_thumb_angles(angles: Dict[str, float], positions6: Sequence[float],
                      thumb_flex: Tuple[str, str], thumb_opp: str,
                      limit) -> None:
    # Thumb flexion (ch0) drives BOTH proximal and distal.
    f_thumb = _frac(positions6[0], THUMB_MAX)
    for jn in thumb_flex:
        angles[jn] = f_thumb * limit(jn)

    # Thumb opposition (ch1) drives the metacarpal joint.
    angles[thumb_opp] = _frac(positions6[1], POS_MAX) * limit(thumb_opp)


def _set_finger_angles(angles: Dict[str, float], positions6: Sequence[float],
                       finger_slots: Dict[int, Tuple[str, str]],
                       limit) -> None:
    # Four fingers: each value drives its proximal + distal (the URDF mimic).
    for slot, (prox, dist) in finger_slots.items():
        f = _frac(positions6[slot], POS_MAX)
        angles[prox] = f * limit(prox)
        angles[dist] = f * limit(dist)


def revo2_joint_angles_from_positions(positions6: Sequence[float],
                                      tree: "JointTree | None" = None,
                                      side: Optional[str] = None
                                      ) -> Dict[str, float]:
    """Map 6 Revo2 channel values to the 11 revolute joint angles (rad).

    positions6 order = [Thumb(flex), ThumbAux(opposition), Index, Middle, Ring,
    Pinky]. All six channels reach full scale at 1000. Each joint angle =
    clamp01(value/full_scale) * upper_limit.

    The side is taken from ``side``, else from ``tree.side``, else "right". If a
    parsed ``tree`` is supplied its (per-side) limits are used; otherwise the
    URDF ground-truth limits baked into this module are used (so the mapping
    works standalone for either hand).
    """
    if len(positions6) != 6:
        raise ValueError(f"expected 6 positions, got {len(positions6)}")

    side = _resolve_mapping_side(tree, side)
    finger_slots = _side_finger_slot_joints(side)
    thumb_flex = _side_thumb_flex_joints(side)
    thumb_opp = _side_thumb_opp_joint(side)
    limit = _limit_reader(tree, side)
    angles: Dict[str, float] = {}
    _set_thumb_angles(angles, positions6, thumb_flex, thumb_opp, limit)
    _set_finger_angles(angles, positions6, finger_slots, limit)
    return angles


def _position_from_angle(angles: Dict[str, float], joint_name: str,
                         limit, full_scale: int = POS_MAX) -> int:
    up = limit(joint_name)
    if up <= 0:
        return 0
    frac = float(angles.get(joint_name, 0.0)) / up
    frac = 0.0 if frac < 0.0 else (1.0 if frac > 1.0 else frac)
    return int(round(frac * float(full_scale)))


def _build_positions_from_angles(angles: Dict[str, float],
                                 finger_slots: Dict[int, Tuple[str, str]],
                                 thumb_prox_jn: str, thumb_opp_jn: str,
                                 limit) -> List[int]:
    positions = [0] * 6
    positions[0] = _position_from_angle(
        angles, thumb_prox_jn, limit, THUMB_MAX)   # Thumb flexion
    positions[1] = _position_from_angle(
        angles, thumb_opp_jn, limit, POS_MAX)      # ThumbAux opposition
    for slot, (prox_jn, _dist_jn) in finger_slots.items():
        positions[slot] = _position_from_angle(
            angles, prox_jn, limit, POS_MAX)       # finger proximal drives slot
    return positions


def revo2_positions_from_angles(angles: Dict[str, float],
                                tree: "JointTree | None" = None,
                                side: Optional[str] = None
                                ) -> List[int]:
    """Inverse of revo2_joint_angles_from_positions: 11 joint angles (rad) -> 6
    Revo2 channel positions, the order [Thumb(flex), ThumbAux(opp), Index,
    Middle, Ring, Pinky].

    This is the missing link between the calibrated-or-fallback glove solve and
    the real 6-channel Revo2 command: revo2_joint_angles_from_glove() turns the
    glove frame into 11 joint angles, and this turns those angles into the exact
    6-vector we BOTH send to the hand and render -- so the screen shows what the
    hand is commanded to do. Each channel reads its DRIVING joint (the proximal joint
    for the four fingers and the thumb flexion, the metacarpal for opposition)
    and normalizes by that joint's upper limit. All six hardware channels use
    1000 as their full command scale:
        position = clamp01(angle / upper_limit) * channel_full_scale
    The distal joints are not read back: in the forward map each finger's
    proximal and distal are driven by the SAME channel value, so the proximal
    alone recovers it. Limits come from a parsed ``tree`` if given, else the
    module's URDF ground-truth limits for ``side``. Returns 6 ints in [0,1000].
    """
    side = _resolve_mapping_side(tree, side)
    finger_slots = _side_finger_slot_joints(side)     # {2:(prox,dist),...}
    thumb_prox_jn, _thumb_dist_jn = _side_thumb_flex_joints(side)
    thumb_opp_jn = _side_thumb_opp_joint(side)
    limit = _limit_reader(tree, side)
    return _build_positions_from_angles(
        angles, finger_slots, thumb_prox_jn, thumb_opp_jn, limit)
