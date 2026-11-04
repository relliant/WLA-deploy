"""Versioned robot-side targets for natural skeleton-task calibration.

The human calibration poses and the robot targets are different evidence.  This
module binds the latter to the exact checked-in Revo2 URDF nearest-tip table.
The thumb-to-palm target remains explicitly simulation-only until collision and
physical-hand testing approve it; callers cannot accidentally promote that
provisional target through a generic "calibrated" flag.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Mapping, Tuple

from .revo2_retarget import (
    COMMAND_ORDER,
    NEAREST_TIP_POSE_MANIFESTS,
    POSE_GENERATOR_VERSION,
    TIP_ORIGIN_METRIC,
)
from .skeleton_task_command import SKELETON_TASK_MODEL_COMMAND_MAX
from .skeleton_task_retarget import (
    FINGERS,
    THUMB_ANCHOR_PHASES,
    SkeletonTaskCalibration,
)


SKELETON_TASK_TARGET_SCHEMA = "revo2.skeleton_task_targets.v1"
_PROVISIONAL_THUMB_PALM_TARGET = (500, 1000)
_THUMB_PALM_PROVENANCE = (
    "thumb-palm-provisional-urdf-command-limit-no-collision-proof-v1"
)


def _canonical_json_bytes(document: dict) -> bytes:
    return json.dumps(
        document, sort_keys=True, separators=(",", ":"),
        ensure_ascii=True,
    ).encode("utf-8")


@dataclass(frozen=True)
class SkeletonTaskTargetSet:
    side: str
    urdf_sha256: str
    thumb_targets: Tuple[Tuple[str, Tuple[int, int]], ...]
    contact_targets: Tuple[Tuple[str, int], ...]
    contact_evidence: Tuple[Tuple[str, float, str], ...]
    physical_use_approved: bool = False

    def __post_init__(self) -> None:
        if self.side not in ("left", "right"):
            raise ValueError(f"invalid target side {self.side!r}")
        if (len(self.urdf_sha256) != 64
                or any(ch not in "0123456789abcdef" for ch in self.urdf_sha256)):
            raise ValueError("urdf_sha256 must be lowercase hexadecimal")
        if tuple(name for name, _ in self.thumb_targets) != THUMB_ANCHOR_PHASES:
            raise ValueError("thumb targets must follow natural task phase order")
        if tuple(name for name, _ in self.contact_targets) != FINGERS:
            raise ValueError("contact targets must follow canonical finger order")
        if tuple(name for name, _gap, _status in self.contact_evidence) != FINGERS:
            raise ValueError("contact evidence must follow canonical finger order")
        if type(self.physical_use_approved) is not bool:
            raise TypeError("physical_use_approved must be bool")

    @property
    def thumb_targets_raw(self) -> Mapping[str, Tuple[int, int]]:
        return dict(self.thumb_targets)

    @property
    def contact_targets_raw(self) -> Mapping[str, int]:
        return dict(self.contact_targets)

    @property
    def manifest_document(self) -> dict:
        evidence = {
            finger: {"tip_origin_gap_m": gap, "reachability": reachability}
            for finger, gap, reachability in self.contact_evidence
        }
        phases = []
        contacts = self.contact_targets_raw
        for phase, thumb_target in self.thumb_targets:
            row = {
                "phase": phase,
                "thumb_raw": thumb_target[0],
                "thumb_aux_raw": thumb_target[1],
            }
            if phase.startswith("thumb_") and phase != "thumb_palm":
                finger = phase.removeprefix("thumb_")
                row.update({
                    "active_finger": finger,
                    "active_finger_raw": contacts[finger],
                    **evidence[finger],
                })
            if phase == "thumb_palm":
                row["provenance"] = _THUMB_PALM_PROVENANCE
            phases.append(row)
        return {
            "schema": SKELETON_TASK_TARGET_SCHEMA,
            "side": self.side,
            "urdf_sha256": self.urdf_sha256,
            "command_order": list(COMMAND_ORDER),
            "command_max": list(SKELETON_TASK_MODEL_COMMAND_MAX),
            "nearest_tip_metric": TIP_ORIGIN_METRIC,
            "nearest_tip_generator": POSE_GENERATOR_VERSION,
            "physical_use_approved": self.physical_use_approved,
            "phases": phases,
        }

    @property
    def manifest_id(self) -> str:
        digest = hashlib.sha256(
            _canonical_json_bytes(self.manifest_document)).hexdigest()
        return f"{SKELETON_TASK_TARGET_SCHEMA}:{digest}"

    @property
    def manifest_json(self) -> str:
        return _canonical_json_bytes(self.manifest_document).decode("utf-8")


def default_skeleton_task_targets(side: str) -> SkeletonTaskTargetSet:
    """Return exact side-specific sim targets; physical use is still blocked."""
    if side not in ("left", "right"):
        raise ValueError(f"side must be 'left' or 'right', got {side!r}")
    nearest = NEAREST_TIP_POSE_MANIFESTS[side]
    thumb_targets = [("open", (0, 0))]
    contact_targets = []
    contact_evidence = []
    for pose in nearest.poses:
        thumb_targets.append((
            f"thumb_{pose.finger}",
            (pose.thumb_raw, pose.thumb_aux_raw),
        ))
        contact_targets.append((pose.finger, pose.finger_raw))
        contact_evidence.append((
            pose.finger, pose.tip_origin_gap_m, pose.reachability))
    thumb_targets.append(("thumb_palm", _PROVISIONAL_THUMB_PALM_TARGET))
    return SkeletonTaskTargetSet(
        side=side,
        urdf_sha256=nearest.urdf_sha256,
        thumb_targets=tuple(thumb_targets),
        contact_targets=tuple(contact_targets),
        contact_evidence=tuple(contact_evidence),
        physical_use_approved=False,
    )


def require_physical_skeleton_task_targets(
    targets: SkeletonTaskTargetSet,
) -> None:
    """Fail closed while the palm target lacks collision/real-hand approval."""
    if not isinstance(targets, SkeletonTaskTargetSet):
        raise TypeError("targets must be SkeletonTaskTargetSet")
    if not targets.physical_use_approved:
        raise RuntimeError(
            "skeleton task target manifest is not approved for physical use")


def validate_skeleton_task_target_binding(
    calibration: SkeletonTaskCalibration,
    targets: SkeletonTaskTargetSet,
) -> None:
    """Bind every learned target slot to a code-owned robot target table."""
    if not isinstance(calibration, SkeletonTaskCalibration):
        raise TypeError("calibration must be SkeletonTaskCalibration")
    if not isinstance(targets, SkeletonTaskTargetSet):
        raise TypeError("targets must be SkeletonTaskTargetSet")
    if calibration.side != targets.side:
        raise ValueError(
            f"calibration side {calibration.side!r} does not match targets "
            f"{targets.side!r}")
    actual_thumb = tuple(
        (phase, calibration.anchor(phase).target_raw)
        for phase in THUMB_ANCHOR_PHASES
    )
    if actual_thumb != targets.thumb_targets:
        raise ValueError(
            "calibration thumb targets do not match the trusted target manifest")
    actual_contacts = tuple(zip(FINGERS, calibration.contact_target_raw))
    if actual_contacts != targets.contact_targets:
        raise ValueError(
            "calibration contact targets do not match the trusted target manifest")
