"""Forward-kinematics helpers for parsed Revo2 URDF trees."""
from __future__ import annotations

from typing import Dict, List, Sequence, Tuple

import numpy as np

from .revo2_urdf_parser import (
    JointTree,
    _make_transform,
    axis_angle_to_matrix,
)

Vec3 = Tuple[float, float, float]


def revo2_fk(tree: JointTree,
             joint_angles: Dict[str, float]
             ) -> Dict[str, Tuple[Vec3, np.ndarray]]:
    """Forward kinematics: {link_name: (world_xyz, world_rot_3x3)}.

    Walks the tree from the root. For each joint:
        X_child = X_parent @ T(origin_xyz, origin_rpy) @ R(axis, angle)
    Revolute joints use joint_angles[name] (default 0); fixed joints (the
    fingertip / touch links) contribute only their origin transform, so the
    tips are included in the output and can be drawn.
    """
    poses: Dict[str, np.ndarray] = {tree.root: np.eye(4)}

    stack = [tree.root]
    while stack:
        parent = stack.pop()
        X_parent = poses[parent]
        for j in tree.children_of.get(parent, []):
            T_origin = _make_transform(j.origin_rot, j.origin_xyz)
            if j.joint_type == "revolute":
                angle = float(joint_angles.get(j.name, 0.0))
                R_motion = axis_angle_to_matrix(j.axis, angle)
            else:
                R_motion = np.eye(3)
            X_child = X_parent @ T_origin @ _make_transform(R_motion, (0, 0, 0))
            poses[j.child] = X_child
            stack.append(j.child)

    out: Dict[str, Tuple[Vec3, np.ndarray]] = {}
    for link, X in poses.items():
        out[link] = (tuple(X[:3, 3]), X[:3, :3].copy())
    return out


def revo2_link_segments(link_world_positions: Dict[str, Sequence[float]],
                        tree: JointTree
                        ) -> List[Tuple[Vec3, Vec3]]:
    """Skeleton bones to draw: one (parent_pos, child_pos) pair per joint edge."""
    segs: List[Tuple[Vec3, Vec3]] = []
    for child, joint in tree.parent_joint_of.items():
        parent = joint.parent
        if child in link_world_positions and parent in link_world_positions:
            a = tuple(float(v) for v in link_world_positions[parent])
            b = tuple(float(v) for v in link_world_positions[child])
            segs.append((a, b))
    return segs
