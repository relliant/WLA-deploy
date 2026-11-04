"""Task-space thumb OPPOSITION: the palm-frame azimuth of the wrist->thumb-tip
vector.

WHY (see docs/superpowers/specs/2026-07-02-thumb-task-space-design.md):
the joint-space swing-twist decomposition needed a correct CMC split, a
correct palm-normal axis, and two hand-tuned constants -- any one wrong
corrupted BOTH opposition and flexion (the field-observed "thumb both wrong"
bug). Current v9 mapping uses canonical glove landmarks for the human skeleton
and the thumb-tip azimuth/opposition signal, while thumb flexion is separated in
hand_calibration.py by the user's C/V/B relative-rotation vector basis.
Hence this module owns the geometry-derived opposition signal (+ an optional
smoother), not the final Thumb flex split.

    v   = thumb_tip - wrist           (studio world frame)
    opp = atan2(v . lateral, v . up)  in-plane azimuth -> metacarpal joint

Pure geometry, no SDK/serial; accepts either frame type via
virdyn._all_node_quats.
"""
from __future__ import annotations

import math
from typing import Optional, Tuple

from .glove_fk import studio_bone_fk, studio_bone_fk_tips
from .glove_landmarks import (
    PALM_BASIS_SOURCE_CANONICAL,
    landmarks_from_frame,
)
from .quat import normalize, rotate_vector
from .virdyn import HN, _all_node_quats

Vec3 = Tuple[float, float, float]


def _norm(v: Vec3) -> Vec3:
    m = math.sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2])
    if m < 1e-12:
        return (0.0, 0.0, 1.0)
    return (v[0] / m, v[1] / m, v[2] / m)


def _cross(a: Vec3, b: Vec3) -> Vec3:
    return (a[1] * b[2] - a[2] * b[1],
            a[2] * b[0] - a[0] * b[2],
            a[0] * b[1] - a[1] * b[0])


def _palm_axes_world(pos, side: str) -> Tuple[Vec3, Vec3, Vec3]:
    """(up, lateral, normal) unit axes in the studio WORLD frame, derived from
    node positions exactly as palm_basis does (Gram-Schmidt lateral, normal =
    up x lateral, left-hand normal flipped)."""
    wx, wy, wz = pos[HN["Hand"]]
    kn = (HN["IndexFinger"], HN["MiddleFinger"], HN["RingFinger"], HN["PinkyFinger"])
    kx = sum(pos[i][0] for i in kn) / 4.0
    ky = sum(pos[i][1] for i in kn) / 4.0
    kz = sum(pos[i][2] for i in kn) / 4.0
    up = _norm((kx - wx, ky - wy, kz - wz))
    ix, iy, iz = pos[HN["IndexFinger"]]
    px, py, pz = pos[HN["PinkyFinger"]]
    lat_raw = (px - ix, py - iy, pz - iz)
    d = lat_raw[0] * up[0] + lat_raw[1] * up[1] + lat_raw[2] * up[2]
    lateral = _norm((lat_raw[0] - d * up[0], lat_raw[1] - d * up[1], lat_raw[2] - d * up[2]))
    normal = _norm(_cross(up, lateral))
    if side == "left":
        normal = (-normal[0], -normal[1], -normal[2])
    return up, lateral, normal


def thumb_opposition_azimuth(frame, side: str = "right",
                             palm_basis: Optional[dict] = None) -> float:
    """Signed opposition azimuth (rad) of the wrist->thumb-tip vector in the
    palm plane. Identity rest ~ -0.910; increases as the thumb sweeps across
    the palm. Heading-invariant with palm_basis=None (verified).

    palm_basis: current canonical calibrations carry a source marker and use
        live canonical landmarks. Legacy non-canonical basis dictionaries are
        still accepted and rotated to world for migration/fallback paths.
    """
    d_up, d_lat, _d_normal = thumb_tip_palm_vector(
        frame, side=side, palm_basis=palm_basis)
    if math.sqrt(d_up * d_up + d_lat * d_lat) < 1e-9:
        return 0.0
    return math.atan2(d_lat, d_up)


def thumb_tip_palm_vector(frame, side: str = "right",
                          palm_basis: Optional[dict] = None) -> Vec3:
    """Thumb-tip vector in the palm frame: ``(up, lateral, normal)``.

    The current canonical path comes from glove_landmarks.landmarks_from_frame()
    and expresses wrist -> thumb tip in that frame's palm axes. Legacy
    non-canonical palm_basis dictionaries still use the older studio_bone_fk
    fallback below. The Revo2 v9 flex split is not solved here; it uses the
    C/V/B relative-rotation vector basis in hand_calibration.py.
    """
    if (palm_basis is None
            or palm_basis.get("source") == PALM_BASIS_SOURCE_CANONICAL):
        lm = landmarks_from_frame(frame, side=side)
        v = lm.vectors["thumb_tip_from_wrist_palm"]
        return (float(v[0]), float(v[1]), float(v[2]))

    quats = _all_node_quats(frame)
    pos, world_rot = studio_bone_fk(quats, side)
    tips = studio_bone_fk_tips(quats, side)
    wx, wy, wz = pos[HN["Hand"]]
    tx, ty, tz = tips[0]  # thumb tip
    v = (tx - wx, ty - wy, tz - wz)
    if math.sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2]) < 1e-9:
        return (0.0, 0.0, 0.0)
    if palm_basis is not None:
        qw = normalize(world_rot[0])
        up = rotate_vector(qw, tuple(palm_basis["up"]))
        lateral = rotate_vector(qw, tuple(palm_basis["lateral"]))
        normal = rotate_vector(qw, tuple(palm_basis["palm_normal"]))
    else:
        up, lateral, normal = _palm_axes_world(pos, side)
    d_up = v[0] * up[0] + v[1] * up[1] + v[2] * up[2]
    d_lat = v[0] * lateral[0] + v[1] * lateral[1] + v[2] * lateral[2]
    d_normal = v[0] * normal[0] + v[1] * normal[1] + v[2] * normal[2]
    return float(d_up), float(d_lat), float(d_normal)


class ThumbSmoother:
    """First-order EMA over one scalar (the opposition azimuth), like Manus's
    low_pass_alpha=0.5. STATEFUL -- the GUI/teleop loop holds one instance;
    thumb_opposition_azimuth stays stateless. alpha in [0,1]: 1.0 = no
    filtering, smaller = smoother + more latency."""

    def __init__(self, alpha: float = 0.5):
        self.alpha = alpha
        self._v = None

    def reset(self) -> None:
        self._v = None

    def update(self, value: float) -> float:
        a = self.alpha
        if a < 0.0:
            a = 0.0
        elif a > 1.0:
            a = 1.0
        if self._v is None:
            self._v = value
        else:
            self._v = a * value + (1.0 - a) * self._v
        return self._v
