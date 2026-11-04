"""Small math helpers for hand calibration signal fitting."""
from __future__ import annotations

import math
from typing import Tuple

Quat = Tuple[float, float, float, float]


def vec3(v) -> Tuple[float, float, float]:
    return (float(v[0]), float(v[1]), float(v[2]))


def v_sub(a, b):
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def v_scale(v, s: float):
    return (v[0] * s, v[1] * s, v[2] * s)


def v_dot(a, b) -> float:
    return float(a[0] * b[0] + a[1] * b[1] + a[2] * b[2])


def v_norm(v) -> float:
    return math.sqrt(v_dot(v, v))


def unit_or_none(v, eps: float = 1e-6):
    n = v_norm(v)
    if n < eps or not math.isfinite(n):
        return None
    return v_scale(v, 1.0 / n)


def rotation_vector(q: Quat) -> Tuple[float, float, float]:
    """Shortest signed axis-angle vector for q."""
    from .quat import normalize
    w, x, y, z = normalize(q)
    if w < 0.0:
        w, x, y, z = -w, -x, -y, -z
    s = math.sqrt(x * x + y * y + z * z)
    if s < 1e-12:
        return (0.0, 0.0, 0.0)
    angle = 2.0 * math.atan2(s, w)
    return (x / s * angle, y / s * angle, z / s * angle)


def project_out(v, axis):
    if axis is None:
        return v
    return v_sub(v, v_scale(axis, v_dot(v, axis)))
