"""Studio bone-driven forward kinematics for the glove skeleton."""
from __future__ import annotations

from typing import List, Sequence

from .glove_fk_math import Quat, Vec3, rotate_vec
from .glove_fk_model import (
    END_OFFSETS_L,
    END_OFFSETS_R,
    PARENT_CHAIN,
    REST_LOCAL_OFFSETS_L,
    REST_LOCAL_OFFSETS_R,
)
from .virdyn import NODES_HAND


def _offsets_for(hand: str):
    if hand == "right":
        return REST_LOCAL_OFFSETS_R
    if hand == "left":
        return REST_LOCAL_OFFSETS_L
    raise ValueError(f"hand must be 'right' or 'left', got {hand!r}")


def studio_remap_quat(q_wxyz: Quat) -> Quat:
    """mHand Studio's EXACT SDK->engine quaternion remap (reverse-engineered from
    Assembly-CSharp CoordinateTools.RightHandCoordinate_To_LeftHandCoordinate):
    the SDK world quaternion (w, x, y, z) becomes (w, -x, -z, -y). Applied to BOTH
    hands (it is the right-handed-SDK -> Unity-left-handed-Y-up bridge, NOT a
    left/right mirror). Returns wxyz."""
    w, x, y, z = q_wxyz
    return (w, -x, -z, -y)


def studio_bone_fk(quats_wxyz: Sequence[Quat], hand: str = "right"):
    """Bone-driven Studio FK -- reproduces mHand Studio's RenderPoseByMD EXACTLY.

    Studio drives a rigged skeleton: it sets each bone's WORLD rotation to the
    remapped SDK quat (the prefab bind rotation is identity, so it drops out), and
    the bone's WORLD position follows from the Unity hierarchy: a child sits at its
    parent's world position plus the child's fixed rest offset rotated by the
    PARENT's world rotation. This is the key fix over studio_fk_spread, which
    rotated each rest offset by the node's OWN quat (wrong index) and skipped the
    Studio coordinate remap.

        world_rot[i] = studio_remap_quat(sdk_quat[i])          # bind = identity
        world_pos[0] = rootOffset (+/-0.125, 0, 0)
        world_pos[i] = world_pos[parent] + R(world_rot[parent]) * restOffset[i]

    Args:
        quats_wxyz: 20 per-node SDK world quaternions (w, x, y, z), WS_Unity, raw
            from the glove (this function applies the Studio remap internally).
        hand: 'right' (default) or 'left'. Left negates X of every rest offset.

    Returns:
        (positions, world_rots): positions is a list of 20 (x, y, z); world_rots
        is a list of 20 (w, x, y, z) per-node world orientations (= remapped quats).
    """
    offsets = _offsets_for(hand)
    world_rot: List[Quat] = [studio_remap_quat(q) for q in quats_wxyz]
    pos: List[Vec3] = [(0.0, 0.0, 0.0)] * NODES_HAND
    pos[0] = offsets[0]  # wrist root at (+/-0.125, 0, 0)
    for i in range(1, NODES_HAND):
        parent = PARENT_CHAIN[i]
        px, py, pz = pos[parent]
        # child rest offset rotated by the PARENT's world rotation (Studio:
        # child world = parent world TRS * child localPosition).
        dx, dy, dz = rotate_vec(world_rot[parent], offsets[i])
        pos[i] = (px + dx, py + dy, pz + dz)
    return pos, world_rot


def studio_bone_fk_tips(quats_wxyz: Sequence[Quat], hand: str = "right"):
    """The 5 fingertip End points for studio_bone_fk (Thumb, Index, Middle, Ring,
    Pinky), each = last-node world pos + R(world_rot[lastNode]) * endOffset."""
    pos, world_rot = studio_bone_fk(quats_wxyz, hand)
    end_offsets = END_OFFSETS_R if hand == "right" else END_OFFSETS_L
    tips: List[Vec3] = []
    for last in (3, 7, 11, 15, 19):
        bx, by, bz = pos[last]
        dx, dy, dz = rotate_vec(world_rot[last], end_offsets[last])
        tips.append((bx + dx, by + dy, bz + dz))
    return tips


def _remap_vec(v: Vec3) -> Vec3:
    """Apply the Studio coordinate remap to a plain 3-vector, i.e. the vector
    part of ``studio_remap_quat((0, *v))`` = ``(-x, -z, -y)``. This is the SAME
    proper rotation studio_remap_quat applies to quaternions, so a rest offset
    pushed through it lands in the SAME frame as the remapped node quats."""
    _w, x, y, z = studio_remap_quat((0.0, v[0], v[1], v[2]))
    return (x, y, z)


def studio_bone_fk_articulated(quats_wxyz: Sequence[Quat], hand: str = "right"):
    """Frame-CONSISTENT bone-driven Studio FK -- the point-line hand's
    articulating FK. Identical to :func:`studio_bone_fk` EXCEPT the rest offsets
    are pushed through the SAME ``studio_remap_quat`` as the node quaternions.

    WHY (root cause, confirmed 2026-07-03 on the real thumb captures): the
    original ``studio_bone_fk`` remaps every node QUATERNION by
    ``studio_remap_quat`` (``(w,x,y,z)->(w,-x,-z,-y)``) but leaves ``restOffset``
    in the ORIGINAL frame. The remap is a proper rotation (det +1, angle
    preserving) so it cannot break articulation on its own -- but applying it to
    only HALF the geometry (quats yes, offsets no) is a FRAME MISMATCH that
    crushes each finger's rendered curl. It is catastrophic for the 3-segment
    thumb: a real ~106deg IP curl renders as an almost-straight thumb (tip-to-
    wrist distance barely moves). Rotating the offsets by the same remap restores
    the curl exactly (measured thumb tip-to-wrist span 0.05 -> 0.28 of bone
    length across the bend clip), because quats and offsets are now expressed in
    ONE coordinate frame.

        world_rot[i] = studio_remap_quat(sdk_quat[i])
        world_pos[i] = world_pos[parent] + R(world_rot[parent]) * remap(restOffset[i])

    ``studio_bone_fk`` is intentionally left UNCHANGED (its rest orientation is
    relied on by the Revo2 tab, telemetry, and its pinned tests); this is an
    additive sibling used by the glove point-line skeleton so the thumb (and every
    finger) visibly articulates.

    Args/Returns mirror :func:`studio_bone_fk`: 20 SDK world quats in, returns
    ``(positions[20], world_rots[20])``.
    """
    offsets = _offsets_for(hand)
    world_rot: List[Quat] = [studio_remap_quat(q) for q in quats_wxyz]
    pos: List[Vec3] = [(0.0, 0.0, 0.0)] * NODES_HAND
    pos[0] = _remap_vec(offsets[0])  # wrist root, remapped to match the frame
    for i in range(1, NODES_HAND):
        parent = PARENT_CHAIN[i]
        px, py, pz = pos[parent]
        dx, dy, dz = rotate_vec(world_rot[parent], _remap_vec(offsets[i]))
        pos[i] = (px + dx, py + dy, pz + dz)
    return pos, world_rot


def studio_bone_fk_articulated_tips(quats_wxyz: Sequence[Quat], hand: str = "right"):
    """The 5 fingertip End points for :func:`studio_bone_fk_articulated` -- end
    offsets are remapped the same way so tips stay attached to the articulated
    chain."""
    pos, world_rot = studio_bone_fk_articulated(quats_wxyz, hand)
    end_offsets = END_OFFSETS_R if hand == "right" else END_OFFSETS_L
    tips: List[Vec3] = []
    for last in (3, 7, 11, 15, 19):
        bx, by, bz = pos[last]
        dx, dy, dz = rotate_vec(world_rot[last], _remap_vec(end_offsets[last]))
        tips.append((bx + dx, by + dy, bz + dz))
    return tips
