"""revo2_urdf — parse the Revo2 hand URDF and run forward kinematics BY HAND
(numpy only, no external URDF libraries) for SKELETON / MESH VISUALIZATION.

This is a READ-ONLY visualization helper. It must NEVER import the hardware
control layer (Revo2Hand) or open a serial port. It only:

  1. parse_revo2_urdf(path)            -> a kinematic JointTree (xml.etree)
  2. revo2_joint_angles_from_positions -> 6 per-slot commands -> 11 angles
  3. revo2_fk(tree, joint_angles)      -> {link: (world_xyz, world_R)}
  4. revo2_link_segments(...)          -> [(start_xyz, end_xyz)] bones to draw
  5. load_binary_stl(path)             -> (vertices Nx3, faces Mx3) for meshes
  6. revo2_link_meshes(side[, path])   -> {link: (mesh_path, vorigin_xyz, vR)}

Both hands (right + left) are supported. The joint/link names differ only by a
``right_`` / ``left_`` prefix; axes and rpy signs are mirrored in the URDF, so
once a side's tree is parsed the same FK code drives it. Pass ``side=`` (or let
it be auto-detected from the root link) so the glove->angle mapping picks the
matching joint names; nothing is hardcoded to the right hand.

URDF FK convention
------------------
Each joint places its child link relative to its parent link by a fixed origin
transform T(xyz, rpy) followed by the joint's own motion R(axis, q):

    X_child = X_parent @ T(origin_xyz, origin_rpy) @ R(axis, angle)

rpy is the standard URDF fixed-axis convention R = Rz(yaw) @ Ry(pitch) @ Rx(roll).
Fixed joints (the fingertips/touch pads) contribute T only (angle = 0).

Mesh placement
--------------
Each link's STL is authored in that LINK's own local frame. To draw it in the
world we first apply the link's <visual><origin> (a constant offset, all zero in
the Revo2 URDFs but honoured generically) and then the link's FK world pose:

    world_R     = link_world_rot @ visual_origin_rot
    world_xyz   = link_world_xyz + link_world_rot @ visual_origin_xyz
    world_verts = (world_R @ local_verts.T).T + world_xyz

Glove -> joint-angle mapping (6 values -> 11 revolute joints)
------------------------------------------------------------
positions6 order = [Thumb(flex), ThumbAux(opposition), Index, Middle, Ring,
Pinky]. All six BrainCo normalized position channels use 0..1000. Per joint the
angle is the clamped command fraction times the URDF upper limit:

  * Thumb  flex  ch0 -> <side>_thumb_proximal_joint AND <side>_thumb_distal_joint
  * Thumb  oppo  ch1 -> <side>_thumb_metacarpal_joint
  * Index  ch2   -> <side>_index_proximal_joint  + <side>_index_distal_joint
  * Middle ch3   -> <side>_middle_proximal_joint + <side>_middle_distal_joint
  * Ring   ch4   -> <side>_ring_proximal_joint   + <side>_ring_distal_joint
  * Pinky  ch5   -> <side>_pinky_proximal_joint  + <side>_pinky_distal_joint
"""
from __future__ import annotations

from typing import List, Tuple

from .revo2_joint_mapping import (
    REVOLUTE_JOINT_NAMES,
    _FINGER_SLOT_JOINTS,
    _LIMITS,
    _THUMB_FLEX_JOINTS,
    _THUMB_OPP_JOINT,
    _default_limits,
    _frac,
    _side_finger_slot_joints,
    _side_thumb_flex_joints,
    _side_thumb_opp_joint,
    revo2_joint_angles_from_positions,
    revo2_positions_from_angles,
    revolute_joint_names,
)
from .glove_node_indices import (
    _GLOVE_FINGER_BASE,
    _GLOVE_HAND,
    _GLOVE_THUMB_BASE,
)
from .revo2_glove_quat import (
    _CURL_DEADZONE,
    _CURL_GAIN_DISTAL,
    _CURL_GAIN_PROXIMAL,
    _glove_quats,
    _rel_bone_angle,
    glove_frame_to_revo2_positions_cf,
    revo2_joint_angles_from_glove,
)
from .revo2_sdk_position import (
    glove_frame_to_revo2_positions_from_sdk_positions,
    revo2_joint_angles_from_sdk_positions,
    sdk_position_raw_curls,
    sdk_position_thumb_opposition_azimuth,
)
from .revo2_urdf_mesh import (
    default_urdf_path,
    load_binary_stl,
    parse_link_visuals,
    revo2_link_meshes,
)
from .revo2_urdf_fk import (
    revo2_fk,
    revo2_link_segments,
)
from .revo2_urdf_parser import (
    ROOT_LINK,
    Joint,
    JointTree,
    LinkVisual,
    _detect_side,
    _make_transform,
    _parse_vec3,
    axis_angle_to_matrix,
    parse_revo2_urdf,
    rpy_to_matrix,
)

Vec3 = Tuple[float, float, float]
