"""Pure quaternion math for IMU-glove teleop. No SDK, no numpy, no hardware.

Virdyn/mHand gloves stream per-bone orientation quaternions (w, x, y, z). A
finger's "bend" is the magnitude of the rotation between a parent bone and its
child bone — i.e. the angle of the relative quaternion parent^-1 * child.

We deliberately compute a single scalar bend angle (radians, in [0, pi]) rather
than decompose into MCP/PIP/DIP Euler angles: it is convention-independent and
robust, and downstream calibration (FlexCalibration open/closed) turns it into a
0..1 finger command regardless of the absolute scale.

Quaternions are 4-tuples (w, x, y, z).
"""
from __future__ import annotations

import math
from typing import List, Sequence, Tuple

Quat = Tuple[float, float, float, float]


def normalize(q: Quat) -> Quat:
    w, x, y, z = q
    n = math.sqrt(w * w + x * x + y * y + z * z)
    if n == 0:
        return (1.0, 0.0, 0.0, 0.0)
    return (w / n, x / n, y / n, z / n)


def conjugate(q: Quat) -> Quat:
    w, x, y, z = q
    return (w, -x, -y, -z)


def multiply(a: Quat, b: Quat) -> Quat:
    aw, ax, ay, az = a
    bw, bx, by, bz = b
    return (
        aw * bw - ax * bx - ay * by - az * bz,
        aw * bx + ax * bw + ay * bz - az * by,
        aw * by - ax * bz + ay * bw + az * bx,
        aw * bz + ax * by - ay * bx + az * bw,
    )


def relative_rotation(parent: Quat, child: Quat) -> Quat:
    """Rotation taking parent orientation to child: parent^-1 * child (unit)."""
    return multiply(conjugate(normalize(parent)), normalize(child))


def rotate_vector(q: Quat, v: Tuple[float, float, float]
                  ) -> Tuple[float, float, float]:
    """Rotate a 3-vector v by the (unit) quaternion q: r = q * (0,v) * q^-1.

    Used to express a bone's local axis (e.g. its +X "pointing" direction) in
    a reference frame after taking a relative_rotation into that frame.
    """
    w, x, y, z = normalize(q)
    qv = (0.0, v[0], v[1], v[2])
    r = multiply(multiply((w, x, y, z), qv), (w, -x, -y, -z))
    return (r[1], r[2], r[3])


def vector_angle(a: Tuple[float, float, float],
                 b: Tuple[float, float, float]) -> float:
    """Unsigned angle (radians, [0, pi]) between two 3-vectors. Zero-safe."""
    na = math.sqrt(a[0] * a[0] + a[1] * a[1] + a[2] * a[2]) or 1.0
    nb = math.sqrt(b[0] * b[0] + b[1] * b[1] + b[2] * b[2]) or 1.0
    dot = (a[0] * b[0] + a[1] * b[1] + a[2] * b[2]) / (na * nb)
    return math.acos(max(-1.0, min(1.0, dot)))


def rotation_angle(q: Quat) -> float:
    """Total rotation angle of a unit quaternion, in [0, pi] radians.

    Uses the |w| form so that q and -q (same rotation) give the same angle.
    """
    w = normalize(q)[0]
    return 2.0 * math.acos(min(1.0, abs(w)))


def bend_angle(parent: Quat, child: Quat) -> float:
    """Scalar bend (radians, [0, pi]) between a parent bone and its child."""
    return rotation_angle(relative_rotation(parent, child))


def quats_to_bend_angles(pairs: Sequence[Tuple[Quat, Quat]]) -> List[float]:
    """Map 6 (parent, child) quaternion pairs to 6 bend angles (one per finger)."""
    if len(pairs) != 6:
        raise ValueError(f"expected 6 (parent, child) pairs, got {len(pairs)}")
    return [bend_angle(p, c) for (p, c) in pairs]
