"""Core forward-kinematics helpers for the glove skeleton."""
from __future__ import annotations

from typing import Dict, List, Optional, Sequence

from .glove_fk_math import Quat, Vec3, rotate_vec
from .glove_fk_model import (
    DEFAULT_BONE_LEN,
    REST_BONE_DIRS,
    REST_DIR,
    REST_OFFSETS,
)
from .glove_skeleton import SKELETON_EDGES
from .quat import conjugate, multiply, normalize
from .virdyn import NODES_HAND


def _children_map():
    kids = {i: [] for i in range(NODES_HAND)}
    for a, b in SKELETON_EDGES:
        kids[a].append(b)
    return kids


_KIDS = _children_map()


def forward_kinematics(quats: Sequence[Quat],
                       bone_len: float = DEFAULT_BONE_LEN,
                       rest_offsets: Optional[Dict[int, Vec3]] = None) -> List[Vec3]:
    """Compute 20 local node positions from per-node world quaternions.

    By default uses the captured REST_OFFSETS (realistic hand). If
    rest_offsets is None AND bone_len is passed, falls back to the simple
    uniform model (REST_DIR * bone_len) so legacy callers/tests still work.

    Placement uses the PARENT's orientation on the child's rest offset:
        pos[child] = pos[parent] + R(quat[parent]) * offset[child]
    """
    offsets = rest_offsets if rest_offsets is not None else (
        REST_OFFSETS if bone_len == DEFAULT_BONE_LEN else None)

    pos: List[Vec3] = [(0.0, 0.0, 0.0)] * NODES_HAND
    simple_seg = (REST_DIR[0] * bone_len,
                  REST_DIR[1] * bone_len,
                  REST_DIR[2] * bone_len)

    queue = [0]
    visited = {0}
    while queue:
        parent = queue.pop(0)
        px, py, pz = pos[parent]
        pq = quats[parent]
        for child in _KIDS[parent]:
            if child in visited:
                continue
            if offsets is not None and child in offsets:
                seg = offsets[child]
                dx, dy, dz = rotate_vec(pq, seg)
            else:
                dx, dy, dz = rotate_vec(quats[child], simple_seg)
            pos[child] = (px + dx, py + dy, pz + dz)
            visited.add(child)
            queue.append(child)
    return pos


def studio_fk(quats_wxyz: Sequence[Quat],
              rest_dirs: Optional[Dict[int, Vec3]] = None,
              bone_len: Optional[float] = None) -> List[Vec3]:
    """Studio-paradigm forward kinematics: 20 node positions from per-node
    world quaternions."""
    dirs = rest_dirs if rest_dirs is not None else REST_BONE_DIRS
    uniform = None
    if bone_len is not None:
        uniform = (REST_DIR[0] * bone_len,
                   REST_DIR[1] * bone_len,
                   REST_DIR[2] * bone_len)

    pos: List[Vec3] = [(0.0, 0.0, 0.0)] * NODES_HAND
    queue = [0]
    visited = {0}
    while queue:
        parent = queue.pop(0)
        px, py, pz = pos[parent]
        for child in _KIDS[parent]:
            if child in visited:
                continue
            seg = uniform if uniform is not None else dirs.get(child, (0.0, 0.0, 0.0))
            dx, dy, dz = rotate_vec(quats_wxyz[child], seg)
            pos[child] = (px + dx, py + dy, pz + dz)
            visited.add(child)
            queue.append(child)
    return pos


def studio_fk_relative(quats_wxyz: Sequence[Quat],
                       rest_dirs: Optional[Dict[int, Vec3]] = None,
                       bone_len: Optional[float] = None) -> List[Vec3]:
    """studio_fk with the global wrist heading removed."""
    qw_inv = conjugate(normalize(quats_wxyz[0]))
    rel = [multiply(qw_inv, q) for q in quats_wxyz]
    return studio_fk(rel, rest_dirs=rest_dirs, bone_len=bone_len)


def studio_fk_calibrated(quats_wxyz: Sequence[Quat],
                         rest_quats_wxyz: Optional[Sequence[Quat]],
                         rest_dirs: Optional[Dict[int, Vec3]] = None,
                         bone_len: Optional[float] = None) -> List[Vec3]:
    """Rest-calibrated relative FK from live quats and captured rest quats."""
    if rest_quats_wxyz is None:
        return studio_fk_relative(quats_wxyz, rest_dirs=rest_dirs, bone_len=bone_len)

    dq = [multiply(normalize(quats_wxyz[i]), conjugate(normalize(rest_quats_wxyz[i])))
          for i in range(NODES_HAND)]
    dqw_inv = conjugate(normalize(dq[0]))
    dq_local = [multiply(dqw_inv, d) for d in dq]
    return studio_fk(dq_local, rest_dirs=rest_dirs, bone_len=bone_len)
