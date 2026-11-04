"""Forward kinematics for the glove skeleton: per-node world quaternions + a
per-bone REST offset (captured from a real flat-open hand) -> local 3D node
positions. Produces a realistic hand shape (fingers fan out, real bone lengths)
that is stable regardless of the hand's absolute world position, and articulates
when joints bend. The FK core is pure math (no SDK); the viz helper
flatten_to_palm() additionally uses numpy (lazily imported) for the PCA.

Model (each node carries a world-orientation quaternion, wxyz):
    pos[child] = pos[parent] + R(quat[parent]) * REST_OFFSET[child]
REST_OFFSET[child] is the bone vector from parent to child expressed in the
PARENT node's local frame at rest (flat open hand). At rest the quats reproduce
that pose; bending a joint rotates its downstream offsets, so fingers curl.
Wrist (node 0) is the origin.

Also provides the STUDIO paradigm (studio_fk / studio_fk_relative), which
reproduces mHand Studio's quaternion-driven rendering: each node's segment is
its rest bone vector rotated by that NODE's OWN world orientation
(boneWorldRotation = Q_sdk * restRotation). See studio_fk for details.
"""
from __future__ import annotations

from .glove_fk_math import Quat, Vec3, rotate_vec
from .glove_fk_core import (
    _KIDS,
    _children_map,
    forward_kinematics,
    studio_fk,
    studio_fk_calibrated,
    studio_fk_relative,
)
from .glove_fk_model import (
    DEFAULT_BONE_LEN,
    END_OFFSETS_L,
    END_OFFSETS_R,
    PARENT_CHAIN,
    REST_BONE_DIRS,
    REST_DIR,
    REST_LOCAL_OFFSETS_L,
    REST_LOCAL_OFFSETS_R,
    REST_OFFSETS,
    _POINTLINE_THUMB_DRIVERS,
)
from .glove_palm_frame import apply_palm_frame, flatten_to_palm, palm_frame
from .glove_fk_studio import (
    _apply_pointline_thumb,
    _offsets_for,
    _wrist_relative,
    studio_fk_exact,
    studio_fk_exact_tips,
    studio_fk_pointline,
    studio_fk_pointline_tips,
    studio_fk_spread,
    studio_fk_spread_tips,
)
from .glove_fk_studio_bone import (
    _remap_vec,
    studio_bone_fk,
    studio_bone_fk_articulated,
    studio_bone_fk_articulated_tips,
    studio_bone_fk_tips,
    studio_remap_quat,
)


# ===========================================================================
# EXACT mHand Studio forward kinematics (Phase 1)
# ===========================================================================
# Confirmed by decompiling mHand Studio's Assembly-CSharp.dll and extracting the
# hand prefab: an independent FK reimplementation matched the prefab's world
# node positions with error 0.0. Studio renders the hand correctly with ZERO
# calibration; this reproduces it EXACTLY.
#
# Key facts:
#   * 20 nodes, parent chain below (0 = Hand root; 1-3 Thumb; 4-7 Index;
#     8-11 Middle; 12-15 Ring; 16-19 Pinky).
#   * The rest world rotation of every node is IDENTITY, so R[i] = the SDK
#     quaternion directly (no rest-rotation composition needed).
#   * pos[i] = pos[parent[i]] + R[parent[i]] applied to restLocalOffset[i].
#     NOTE: it is the PARENT's quaternion that rotates the CHILD's offset.
#   * SDK gives (w,x,y,z); used straight as the engine quaternion (x,y,z,w) with
#     NO axis flips / NO negation (valid because Initial uses WS_Unity, which
#     virdyn.initial() already defaults to). rotate_vec() already takes wxyz, so
#     no repack is needed inside Python.
#   * RIGHT hand: rootPos = (+0.125, 0, 0). LEFT hand: negate X of every offset
#     and of rootPos.
