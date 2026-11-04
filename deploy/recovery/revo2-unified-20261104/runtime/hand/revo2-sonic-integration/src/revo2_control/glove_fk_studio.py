"""Studio exact, point-line, and spread-aware FK variants."""
from __future__ import annotations

from typing import Dict, List, Sequence

from .glove_fk_math import Quat, Vec3, rotate_vec
from .glove_fk_model import (
    END_OFFSETS_L,
    END_OFFSETS_R,
    PARENT_CHAIN,
    REST_LOCAL_OFFSETS_L,
    REST_LOCAL_OFFSETS_R,
    _POINTLINE_THUMB_DRIVERS,
)
from .quat import conjugate, multiply, normalize
from .virdyn import NODES_HAND


def _apply_pointline_thumb(pos: List[Vec3],
                           quats_wxyz: Sequence[Quat],
                           hand: str) -> List[Vec3]:
    offsets = _offsets_for(hand)
    out = list(pos)
    for child in (1, 2, 3):
        parent = PARENT_CHAIN[child]
        px, py, pz = out[parent]
        driver = _POINTLINE_THUMB_DRIVERS[child]
        dx, dy, dz = rotate_vec(quats_wxyz[driver], offsets[child])
        out[child] = (px + dx, py + dy, pz + dz)
    return out


def studio_fk_pointline(quats_wxyz: Sequence[Quat],
                        hand: str = "right") -> List[Vec3]:
    """Point-line glove FK for the live visualization.

    Starts from :func:`studio_fk_exact` so the wrist, rest geometry, and all four
    long fingers remain byte-for-byte identical. The explicit thumb driver map
    exists to pin that the thumb base is driven by its parent chain, not by a
    downstream bend node. Identity quaternions still reproduce the exact
    canonical rest pose.
    """
    pos = studio_fk_exact(quats_wxyz, hand=hand)
    return _apply_pointline_thumb(pos, quats_wxyz, hand)


def studio_fk_pointline_tips(quats_wxyz: Sequence[Quat],
                             hand: str = "right") -> List[Vec3]:
    """Fingertip End points for :func:`studio_fk_pointline`.

    Tips are ordered Thumb, Index, Middle, Ring, Pinky.  The four long-finger
    tips are unchanged from :func:`studio_fk_exact_tips`; only the thumb tip is
    reattached to the corrected point-line thumb chain.
    """
    pos = studio_fk_pointline(quats_wxyz, hand=hand)
    tips = studio_fk_exact_tips(quats_wxyz, hand=hand)
    end_offsets = END_OFFSETS_R if hand == "right" else END_OFFSETS_L
    bx, by, bz = pos[3]
    dx, dy, dz = rotate_vec(quats_wxyz[3], end_offsets[3])
    tips[0] = (bx + dx, by + dy, bz + dz)
    return tips


def studio_fk_exact(quats_wxyz: Sequence[Quat], hand: str = "right") -> List[Vec3]:
    """EXACT mHand Studio forward kinematics: 20 node world positions.

    Reproduces Studio's rendering bit-for-bit (verified against the extracted
    prefab, error 0.0) with NO calibration required.

    For each node i (1..19):
        pos[i] = pos[parent[i]] + rotate_vec(quats_wxyz[parent[i]], offset[i])
    where offset[i] is restLocalOffset[i] in the PARENT node's frame and the
    rotation applied is the PARENT node's world quaternion. pos[0] = rootPos.

    Args:
        quats_wxyz: 20 per-node world quaternions (w, x, y, z), straight from the
            SDK under WS_Unity (no repack/flip needed; rotate_vec takes wxyz).
        hand: 'right' (default) or 'left'. Left mirrors X for every offset and
            for the root position.

    Returns:
        list of 20 (x, y, z) world positions.
    """
    offsets = _offsets_for(hand)
    pos: List[Vec3] = [(0.0, 0.0, 0.0)] * NODES_HAND
    pos[0] = offsets[0]  # rootPos = (+/-0.125, 0, 0)
    for i in range(1, NODES_HAND):
        parent = PARENT_CHAIN[i]
        px, py, pz = pos[parent]
        dx, dy, dz = rotate_vec(quats_wxyz[parent], offsets[i])
        pos[i] = (px + dx, py + dy, pz + dz)
    return pos


def studio_fk_exact_tips(quats_wxyz: Sequence[Quat],
                         hand: str = "right") -> List[Vec3]:
    """The 5 fingertip End points for the exact Studio FK.

    Each tip = pos[lastSeg] + rotate_vec(quats_wxyz[lastSeg], endOffset), where
    lastSeg is the finger's last segment node (3/7/11/15/19) and the End offset
    is expressed in that segment's frame (rotated by that segment's OWN
    quaternion, since the offset is local to it).

    Returns:
        list of 5 (x, y, z) tip positions, ordered Thumb, Index, Middle, Ring,
        Pinky (i.e. by last-segment node 3, 7, 11, 15, 19).
    """
    pos = studio_fk_exact(quats_wxyz, hand=hand)
    end_offsets = END_OFFSETS_R if hand == "right" else END_OFFSETS_L
    tips: List[Vec3] = []
    for last in (3, 7, 11, 15, 19):
        bx, by, bz = pos[last]
        dx, dy, dz = rotate_vec(quats_wxyz[last], end_offsets[last])
        tips.append((bx + dx, by + dy, bz + dz))
    return tips


def _offsets_for(hand: str) -> Dict[int, Vec3]:
    if hand == "right":
        return REST_LOCAL_OFFSETS_R
    if hand == "left":
        return REST_LOCAL_OFFSETS_L
    raise ValueError(f"hand must be 'right' or 'left', got {hand!r}")


def studio_fk_spread(quats_wxyz: Sequence[Quat],
                     hand: str = "right",
                     face_forward: bool = True) -> List[Vec3]:
    """SPREAD-AWARE Studio FK: 20 node world positions that DO encode four-finger
    abduction (lateral spread), which studio_fk_exact loses.

    Uses the exact Studio rest geometry (PARENT_CHAIN + REST_LOCAL_OFFSETS). The
    four long fingers rotate each segment by the CHILD node's OWN orientation
    (not the parent's), so the abduction stored in the base+1 node reaches the
    first finger segment and the fingers fan. The thumb is then passed through
    the same point-line thumb driver correction as :func:`studio_fk_pointline`:

        dq[i]  = conj(normalize(q[0])) * q[i]    # wrist-relative (face-forward)
        pos[i] = pos[parent[i]] + R(dq[i]) * restLocalOffset[i]

    Args:
        quats_wxyz: 20 per-node world quaternions (w, x, y, z) from the SDK
            (WS_Unity); the same data studio_fk_exact takes.
        hand: 'right' (default) or 'left'. Left mirrors X for every offset and
            the root position.
        face_forward: when True (default) every node quaternion is expressed
            relative to the wrist (node 0 becomes identity), so the hand faces
            the camera regardless of arm heading and spread is read in the
            wrist-local frame. When False the raw live quats are used (each
            node's own world orientation drives its segment), still spread-aware
            but following the real wrist heading.

    Returns:
        list of 20 (x, y, z) world positions; wrist (node 0) at the root pos.
    """
    offsets = _offsets_for(hand)
    quats = _wrist_relative(quats_wxyz) if face_forward else list(quats_wxyz)
    pos: List[Vec3] = [(0.0, 0.0, 0.0)] * NODES_HAND
    pos[0] = offsets[0]  # rootPos = (+/-0.125, 0, 0)
    for i in range(1, NODES_HAND):
        parent = PARENT_CHAIN[i]
        px, py, pz = pos[parent]
        # Rotate the child's rest offset by the CHILD node's OWN orientation
        # (Studio's q_node * restRotation, baked) -> spread is preserved.
        dx, dy, dz = rotate_vec(quats[i], offsets[i])
        pos[i] = (px + dx, py + dy, pz + dz)
    pos = _apply_pointline_thumb(pos, quats, hand)
    return pos


def studio_fk_spread_tips(quats_wxyz: Sequence[Quat],
                          hand: str = "right",
                          face_forward: bool = True) -> List[Vec3]:
    """The 5 fingertip End points for studio_fk_spread (Thumb, Index, Middle,
    Ring, Pinky), each = pos[lastSeg] + R(dq[lastSeg]) * endOffset[lastSeg]."""
    pos = studio_fk_spread(quats_wxyz, hand=hand, face_forward=face_forward)
    quats = _wrist_relative(quats_wxyz) if face_forward else list(quats_wxyz)
    end_offsets = END_OFFSETS_R if hand == "right" else END_OFFSETS_L
    tips: List[Vec3] = []
    for last in (3, 7, 11, 15, 19):
        bx, by, bz = pos[last]
        dx, dy, dz = rotate_vec(quats[last], end_offsets[last])
        tips.append((bx + dx, by + dy, bz + dz))
    return tips


def _wrist_relative(quats_wxyz: Sequence[Quat]) -> List[Quat]:
    """Express every node quaternion relative to the wrist (node 0): node 0
    becomes identity, removing the global hand heading. Preserves relative
    finger shape (flexion + spread)."""
    qw_inv = conjugate(normalize(quats_wxyz[0]))
    return [multiply(qw_inv, q) for q in quats_wxyz]
