"""Low-level thumb calibration helpers shared by task and lifecycle code."""
from __future__ import annotations

from typing import Tuple

from .hand_calibration_constants import _THUMB_NODE_BASE
from .hand_calibration_math import (
    rotation_vector as _rotation_vector,
    v_sub as _v_sub,
)
from .hand_calibration_model import HandCalibration


def _read_rel_bone_angle(frame, parent_node: int, child_node: int) -> float:
    from .quat import relative_rotation, rotation_angle
    qp = frame.quaternions[parent_node]
    qc = frame.quaternions[child_node]
    return float(rotation_angle(relative_rotation(qp, qc)))


def _thumb_joint(side: str, joint: str) -> str:
    return f"{side}_thumb_{joint}_joint"


def _thumb_opposition_span(c: HandCalibration) -> float:
    return float(c.full_opp_az_rad - c.rest_az_rad)


def _thumb_rel_rotvec_from_quats(quats) -> Tuple[float, float, float]:
    from .quat import relative_rotation
    tb = _THUMB_NODE_BASE
    return _rotation_vector(relative_rotation(quats[tb], quats[tb + 1]))


def _thumb_rel_rotvec_from_frame(frame) -> Tuple[float, float, float]:
    return _thumb_rel_rotvec_from_quats(frame.quaternions)


def _thumb_delta_vec(c: HandCalibration, quats) -> Tuple[float, float, float]:
    zero = c.thumb_rel_zero_vec if c.thumb_rel_zero_vec is not None else (0.0, 0.0, 0.0)
    return _v_sub(_thumb_rel_rotvec_from_quats(quats), zero)
