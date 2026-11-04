"""Per-user palm basis from a live glove frame.

The thumb swing-twist solver decomposes the CMC rotation about a 'palm
normal' axis: rotations along the axis are read as opposition (twist),
rotations perpendicular to it are read as flexion (swing). The choice of
axis IS the decomposition: pick the wrong axis and the two scalars cross-
talk. This module computes the axis from the LIVE 4-finger-root + wrist
positions instead of a hard-coded identity-rig basis.

Why this matters: the identity-rig basis is correct ONLY if the user's
glove sits at identity wrist orientation. A 47-degree wrist roll (the
field observation that motivated this rewrite) tilts the user's REAL palm
plane that far from the identity basis. Same hand motion -> different
axis -> opposition leaks into flexion and vice versa.

Pure math, no SDK, no GUI. The output is consumed by hand_calibration
(captured at the C-press) and by the thumb solver (used as the axis at
every live frame when a calibration is present).

Frame convention: positions come from studio_bone_fk in WORLD frame; we
then rotate the basis into the WRIST-LOCAL frame (the frame R_CMC lives
in), so the swing-twist axis and the rotation are in the same frame --
the bug that doomed the earlier URDF-axis attempt.
"""
from __future__ import annotations

import math
from typing import Dict, Tuple

from .glove_fk import studio_bone_fk
from .quat import conjugate, normalize, rotate_vector
from .virdyn import HN, _all_node_quats


_PALM_KNUCKLES = (HN["IndexFinger"], HN["MiddleFinger"],
                  HN["RingFinger"], HN["PinkyFinger"])


def _norm(v):
    n = math.sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2])
    if n < 1e-12:
        return (0.0, 0.0, 1.0)
    return (v[0] / n, v[1] / n, v[2] / n)


def _cross(a, b):
    return (a[1] * b[2] - a[2] * b[1],
            a[2] * b[0] - a[0] * b[2],
            a[0] * b[1] - a[1] * b[0])


def _coplanarity_rms_err(pts, plane_normal):
    """Plane fit residual: RMS of (point . normal) across pts, after
    centering. A perfectly coplanar set returns 0; the rms grows with how
    much the 4 finger roots + wrist deviate from a single flat palm plane.

    pts: 5 (x,y,z) tuples (wrist + 4 finger bases).
    plane_normal: a unit 3-tuple, the normal the test is run against.
    """
    cx = sum(p[0] for p in pts) / len(pts)
    cy = sum(p[1] for p in pts) / len(pts)
    cz = sum(p[2] for p in pts) / len(pts)
    sq = 0.0
    for p in pts:
        d = ((p[0] - cx) * plane_normal[0]
             + (p[1] - cy) * plane_normal[1]
             + (p[2] - cz) * plane_normal[2])
        sq += d * d
    return math.sqrt(sq / len(pts))


def _angle_between(q, q_ref=(1.0, 0.0, 0.0, 0.0)):
    """Rotation angle (rad, [0, pi]) of q relative to q_ref. Used to report
    'how far the live wrist is from identity' so a HUD sanity panel can
    warn the user."""
    qw = q[0] * q_ref[0] + q[1] * q_ref[1] + q[2] * q_ref[2] + q[3] * q_ref[3]
    # equivalent rotations: |qw| close to 1 means small angle
    qw = max(-1.0, min(1.0, abs(qw)))
    return 2.0 * math.acos(qw)


def _palm_nodes(frame, side: str):
    quats = _all_node_quats(frame)
    pos, world_rot = studio_bone_fk(quats, side)
    wrist_pos = pos[HN["Hand"]]
    knuckle_positions = [pos[i] for i in _PALM_KNUCKLES]
    return wrist_pos, knuckle_positions, world_rot


def _palm_world_axes(wrist_pos, knuckle_positions):
    # 'up' = direction from wrist toward the mean of the four finger bases.
    kx = sum(p[0] for p in knuckle_positions) / 4.0
    ky = sum(p[1] for p in knuckle_positions) / 4.0
    kz = sum(p[2] for p in knuckle_positions) / 4.0
    up_world = _norm((kx - wrist_pos[0], ky - wrist_pos[1], kz - wrist_pos[2]))

    # 'lateral' = pinky_base - index_base, orthogonalized against up.
    index_pos = knuckle_positions[0]
    pinky_pos = knuckle_positions[-1]
    lat_raw = (pinky_pos[0] - index_pos[0],
               pinky_pos[1] - index_pos[1],
               pinky_pos[2] - index_pos[2])
    d = (lat_raw[0] * up_world[0]
         + lat_raw[1] * up_world[1]
         + lat_raw[2] * up_world[2])
    lat_orth = (lat_raw[0] - d * up_world[0],
                lat_raw[1] - d * up_world[1],
                lat_raw[2] - d * up_world[2])
    lateral_world = _norm(lat_orth)
    normal_world = _norm(_cross(up_world, lateral_world))
    return up_world, lateral_world, normal_world


def _orient_palm_normal_for_side(normal_world, side: str):
    if side == "left":
        return (-normal_world[0], -normal_world[1], -normal_world[2])
    return normal_world


def _basis_to_wrist_local(world_rot, normal_world, up_world, lateral_world):
    wrist_quat = normalize(world_rot[0])
    q_wrist_inv = conjugate(wrist_quat)
    return (
        _norm(rotate_vector(q_wrist_inv, normal_world)),
        _norm(rotate_vector(q_wrist_inv, up_world)),
        _norm(rotate_vector(q_wrist_inv, lateral_world)),
        _angle_between(wrist_quat),
    )


def _pack_palm_basis(palm_normal_local, up_local, lateral_local,
                     rms: float, wrist_off: float) -> Dict:
    return {
        "palm_normal": palm_normal_local,
        "up": up_local,
        "lateral": lateral_local,
        "rms_coplanarity_err": float(rms),
        "wrist_off_identity_rad": float(wrist_off),
    }


def palm_basis_from_frame(frame, side: str = "right") -> Dict:
    """Compute the live palm basis from glove node positions.

    Axes are returned in the wrist-local studio-remapped frame so the
    swing-twist consumer uses a palm axis in the same frame as R_CMC. The
    left-hand normal is flipped so positive twist means opposition on both
    hands.
    """
    wrist_pos, knuckle_positions, world_rot = _palm_nodes(frame, side)
    up_world, lateral_world, normal_world = _palm_world_axes(
        wrist_pos, knuckle_positions)
    normal_world = _orient_palm_normal_for_side(normal_world, side)
    rms = _coplanarity_rms_err([wrist_pos] + knuckle_positions, normal_world)
    palm_normal_local, up_local, lateral_local, wrist_off = \
        _basis_to_wrist_local(
            world_rot, normal_world, up_world, lateral_world)
    return _pack_palm_basis(
        palm_normal_local, up_local, lateral_local, rms, wrist_off)


def palm_basis_angle_diff_rad(a: Dict, b: Dict) -> float:
    """Angle (rad) between two palm-normal axes. Used in HUD telemetry to
    show 'live palm basis is X rad off the identity-rig basis we used
    before' -- a quick read on how badly the user's wear shifted things."""
    n1 = a["palm_normal"]
    n2 = b["palm_normal"]
    dot = max(-1.0, min(1.0,
                        n1[0] * n2[0] + n1[1] * n2[1] + n1[2] * n2[2]))
    return float(math.acos(dot))
