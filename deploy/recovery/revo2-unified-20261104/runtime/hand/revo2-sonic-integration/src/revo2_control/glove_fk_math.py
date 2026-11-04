"""Shared math helpers for glove forward kinematics."""
from __future__ import annotations

from typing import Tuple

from .quat import normalize

Vec3 = Tuple[float, float, float]
Quat = Tuple[float, float, float, float]


def rotate_vec(q: Quat, v: Vec3) -> Vec3:
    """Rotate vector v by unit quaternion q (wxyz): q * (0,v) * q^-1."""
    w, x, y, z = normalize(q)
    vx, vy, vz = v
    tx = 2.0 * (y * vz - z * vy)
    ty = 2.0 * (z * vx - x * vz)
    tz = 2.0 * (x * vy - y * vx)
    rx = vx + w * tx + (y * tz - z * ty)
    ry = vy + w * ty + (z * tx - x * tz)
    rz = vz + w * tz + (x * ty - y * tx)
    return (rx, ry, rz)
