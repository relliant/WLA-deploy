"""URDF kinematic parser primitives for the Revo2 hand."""
from __future__ import annotations

import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence

import numpy as np


# Default root link / side (kept for backward compatibility with right-hand
# callers that don't pass a side).
ROOT_LINK = "right_base_link"


def rpy_to_matrix(roll: float, pitch: float, yaw: float) -> np.ndarray:
    """URDF fixed-axis rpy -> 3x3 rotation R = Rz(yaw) @ Ry(pitch) @ Rx(roll)."""
    cr, sr = np.cos(roll), np.sin(roll)
    cp, sp = np.cos(pitch), np.sin(pitch)
    cy, sy = np.cos(yaw), np.sin(yaw)
    Rx = np.array([[1, 0, 0], [0, cr, -sr], [0, sr, cr]], dtype=float)
    Ry = np.array([[cp, 0, sp], [0, 1, 0], [-sp, 0, cp]], dtype=float)
    Rz = np.array([[cy, -sy, 0], [sy, cy, 0], [0, 0, 1]], dtype=float)
    return Rz @ Ry @ Rx


def axis_angle_to_matrix(axis: Sequence[float], angle: float) -> np.ndarray:
    """Rotation about a (possibly negative / non-unit) axis by ``angle`` rad."""
    a = np.asarray(axis, dtype=float)
    n = np.linalg.norm(a)
    if n == 0.0 or angle == 0.0:
        return np.eye(3)
    x, y, z = a / n
    c, s, t = np.cos(angle), np.sin(angle), 1.0 - np.cos(angle)
    return np.array([
        [t * x * x + c,     t * x * y - s * z, t * x * z + s * y],
        [t * x * y + s * z, t * y * y + c,     t * y * z - s * x],
        [t * x * z - s * y, t * y * z + s * x, t * z * z + c],
    ], dtype=float)


def _make_transform(R: np.ndarray, p: Sequence[float]) -> np.ndarray:
    T = np.eye(4)
    T[:3, :3] = R
    T[:3, 3] = np.asarray(p, dtype=float)
    return T


@dataclass
class Joint:
    name: str
    joint_type: str          # "revolute" | "fixed" | ...
    parent: str
    child: str
    origin_xyz: np.ndarray   # (3,) translation in parent frame
    origin_rpy: np.ndarray   # (3,) roll/pitch/yaw
    origin_rot: np.ndarray   # (3,3) rotation matrix for origin_rpy
    axis: np.ndarray         # (3,) joint axis (child frame, post-origin)
    lower: float
    upper: float


@dataclass
class LinkVisual:
    """A link's preferred visual mesh + its constant <visual><origin>."""
    link: str
    mesh_path: str
    origin_xyz: np.ndarray   # (3,)
    origin_rpy: np.ndarray   # (3,)
    origin_rot: np.ndarray   # (3,3)


@dataclass
class JointTree:
    root: str
    joints: Dict[str, Joint]                       # name -> Joint
    links: List[str] = field(default_factory=list)  # all link names
    side: str = "right"                            # "right" | "left"
    # child_link -> parent Joint (every non-root link has exactly one)
    parent_joint_of: Dict[str, Joint] = field(default_factory=dict)
    # parent_link -> list of child Joints (FK traversal order)
    children_of: Dict[str, List[Joint]] = field(default_factory=dict)


def _parse_vec3(text: str) -> np.ndarray:
    return np.array([float(v) for v in text.split()], dtype=float)


def _detect_side(root_link: str) -> str:
    if root_link.startswith("left"):
        return "left"
    return "right"


def _parse_links(root_xml) -> List[str]:
    links: List[str] = []
    for link in root_xml.findall("link"):
        name = link.get("name")
        if name is not None:
            links.append(name)
    return links


def _parse_joint(jx) -> Joint:
    name = jx.get("name")
    jtype = jx.get("type", "fixed")
    parent = jx.find("parent").get("link")
    child = jx.find("child").get("link")

    origin = jx.find("origin")
    xyz = _parse_vec3(origin.get("xyz", "0 0 0")) if origin is not None \
        else np.zeros(3)
    rpy = _parse_vec3(origin.get("rpy", "0 0 0")) if origin is not None \
        else np.zeros(3)

    axis_el = jx.find("axis")
    axis = _parse_vec3(axis_el.get("xyz", "0 0 0")) if axis_el is not None \
        else np.zeros(3)

    limit_el = jx.find("limit")
    if limit_el is not None:
        lower = float(limit_el.get("lower", "0"))
        upper = float(limit_el.get("upper", "0"))
    else:
        lower = upper = 0.0

    return Joint(
        name=name,
        joint_type=jtype,
        parent=parent,
        child=child,
        origin_xyz=xyz,
        origin_rpy=rpy,
        origin_rot=rpy_to_matrix(*rpy),
        axis=axis,
        lower=lower,
        upper=upper,
    )


def _choose_root_link(links: List[str], joints: Dict[str, Joint],
                      side: Optional[str]) -> tuple[str, str]:
    child_links = {j.child for j in joints.values()}
    roots = [ln for ln in links if ln not in child_links]
    if side is None:
        guessed = roots[0] if roots else ROOT_LINK
        side = _detect_side(guessed)
    expected_root = f"{side}_base_link"
    if expected_root in roots:
        return expected_root, side
    if roots:
        return roots[0], side
    return expected_root, side


def _build_joint_indexes(links: List[str], joints: Dict[str, Joint]):
    parent_joint_of: Dict[str, Joint] = {}
    children_of: Dict[str, List[Joint]] = {ln: [] for ln in links}
    for j in joints.values():
        parent_joint_of[j.child] = j
        children_of.setdefault(j.parent, []).append(j)
    return parent_joint_of, children_of


def parse_revo2_urdf(path: str, side: Optional[str] = None) -> JointTree:
    """Parse a Revo2 hand URDF into a kinematic JointTree rooted at the base link.

    Works for either hand. ``side`` ("right"/"left") is auto-detected from the
    root link prefix when not given. Reads link/joint elements with xml.etree.
    For each joint we capture its origin (xyz + rpy, plus the precomputed 3x3
    rotation), axis, type and limits.
    """
    root_xml = ET.parse(path).getroot()
    links = _parse_links(root_xml)
    joints = {
        joint.name: joint
        for joint in (_parse_joint(jx) for jx in root_xml.findall("joint"))
    }
    root, side = _choose_root_link(links, joints, side)
    parent_joint_of, children_of = _build_joint_indexes(links, joints)

    return JointTree(
        root=root,
        joints=joints,
        links=links,
        side=side,
        parent_joint_of=parent_joint_of,
        children_of=children_of,
    )
