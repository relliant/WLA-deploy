#!/usr/bin/env python3
"""Regenerate the URDF tip-link-origin nearest-pose manifest.

This offline development tool never opens a glove or hand.  It searches the
integer Revo2 command lattice for three channels at a time: Thumb, ThumbAux,
and one long finger.  The objective is the Euclidean distance between the two
URDF fixed ``*_tip_link`` origins.  It is deliberately not a mesh-surface or
touch-pad contact calculation.

The deterministic v1 search uses the accepted model-command lattice, whose
Thumb-flex range is 0..500. Each candidate is converted to hardware-equivalent
raw before the current URDF consumes it. A coarse multistart grid followed by
integer pattern search reaches one model raw command unit. ``--check`` compares
the result with :mod:`revo2_control.revo2_retarget` and exits nonzero on drift.
"""
from __future__ import annotations

import argparse
import hashlib
import itertools
import json
import math
from pathlib import Path
from typing import Dict, Sequence, Tuple

from revo2_control.revo2_retarget import (
    COMMAND_MAX,
    FINGERS,
    FINGER_SLOTS,
    NEAREST_TIP_POSE_MANIFESTS,
    POSE_GENERATOR_VERSION,
    TIP_ORIGIN_METRIC,
)
from revo2_control.revo2_urdf import (
    default_urdf_path,
    parse_revo2_urdf,
    revo2_fk,
    revo2_joint_angles_from_positions,
)
from revo2_control.skeleton_task_command import (
    skeleton_task_model_raw_to_hardware_raw,
)


Command3 = Tuple[int, int, int]


def _tip_origin_distance(tree, side: str, finger: str,
                         command3: Sequence[int]) -> float:
    positions = [0] * 6
    positions[0] = int(command3[0])
    positions[1] = int(command3[1])
    positions[FINGER_SLOTS[finger]] = int(command3[2])
    hardware_positions = skeleton_task_model_raw_to_hardware_raw(positions)
    angles = revo2_joint_angles_from_positions(
        hardware_positions, tree=tree, side=side)
    links = revo2_fk(tree, angles)
    return math.dist(
        links[f"{side}_thumb_tip_link"][0],
        links[f"{side}_{finger}_tip_link"][0],
    )


def search_integer_pose(tree, side: str, finger: str) -> Tuple[Command3, float]:
    """Return the best candidate found by the deterministic v1 search."""
    limits = (
        COMMAND_MAX[0],
        COMMAND_MAX[1],
        COMMAND_MAX[FINGER_SLOTS[finger]],
    )
    cache: Dict[Command3, float] = {}

    def objective(command: Sequence[int]) -> float:
        key = tuple(int(value) for value in command)
        if key not in cache:
            cache[key] = _tip_origin_distance(tree, side, finger, key)
        return cache[key]

    coarse = itertools.product(*(
        (0, limit // 4, limit // 2, 3 * limit // 4, limit)
        for limit in limits
    ))
    starts = sorted(
        ((tuple(command), objective(command)) for command in coarse),
        key=lambda item: (item[1], item[0]),
    )[:10]

    best_command: Command3 | None = None
    best_value = math.inf
    for start, start_value in starts:
        command = list(start)
        value = start_value
        for step in (128, 64, 32, 16, 8, 4, 2, 1):
            improved = True
            while improved:
                improved = False
                candidates = []
                for axis in range(3):
                    for direction in (-step, step):
                        candidate = list(command)
                        candidate[axis] = max(
                            0,
                            min(limits[axis], candidate[axis] + direction),
                        )
                        candidates.append(tuple(candidate))
                candidate, candidate_value = min(
                    ((item, objective(item)) for item in candidates),
                    key=lambda item: (item[1], item[0]),
                )
                if candidate_value + 1e-15 < value:
                    command = list(candidate)
                    value = candidate_value
                    improved = True
        candidate = tuple(command)
        if (value, candidate) < (best_value, best_command or candidate):
            best_command = candidate
            best_value = value
    assert best_command is not None
    return best_command, best_value


def generate_side(side: str) -> dict:
    urdf = Path(default_urdf_path(side))
    tree = parse_revo2_urdf(str(urdf), side)
    poses = []
    for finger in FINGERS:
        command, gap = search_integer_pose(tree, side, finger)
        reachability = (
            "near_zero_tip_origin"
            if gap < 0.0001 else "best_found_at_thumb_aux_limit"
        )
        poses.append({
            "finger": finger,
            "thumb_raw": command[0],
            "thumb_aux_raw": command[1],
            "finger_raw": command[2],
            "tip_origin_gap_m": gap,
            "reachability": reachability,
            "limiting_channel": (
                "ThumbAux"
                if (reachability == "best_found_at_thumb_aux_limit"
                    and command[1] == 1000)
                else None
            ),
        })
    return {
        "side": side,
        "urdf": str(urdf),
        "urdf_sha256": hashlib.sha256(urdf.read_bytes()).hexdigest(),
        "metric": TIP_ORIGIN_METRIC,
        "generator_version": POSE_GENERATOR_VERSION,
        "poses": poses,
    }


def check_generated(generated: dict) -> None:
    side = generated["side"]
    expected = NEAREST_TIP_POSE_MANIFESTS[side]
    if generated["urdf_sha256"] != expected.urdf_sha256:
        raise RuntimeError(f"{side}: URDF SHA256 differs from checked manifest")
    if generated["metric"] != expected.metric:
        raise RuntimeError(f"{side}: metric differs from checked manifest")
    if generated["generator_version"] != expected.generator_version:
        raise RuntimeError(
            f"{side}: generator version differs from checked manifest")
    if len(generated["poses"]) != len(expected.poses):
        raise RuntimeError(f"{side}: pose count differs from checked manifest")
    for actual, pose in zip(generated["poses"], expected.poses):
        if actual["finger"] != pose.finger:
            raise RuntimeError(
                f"{side}: finger order differs: "
                f"{actual['finger']} != {pose.finger}")
        actual_command = (
            actual["thumb_raw"], actual["thumb_aux_raw"], actual["finger_raw"])
        expected_command = (pose.thumb_raw, pose.thumb_aux_raw, pose.finger_raw)
        if actual_command != expected_command:
            raise RuntimeError(
                f"{side}/{pose.finger}: command differs: "
                f"{actual_command} != {expected_command}")
        if not math.isclose(
                actual["tip_origin_gap_m"], pose.tip_origin_gap_m,
                rel_tol=0.0, abs_tol=1e-12):
            raise RuntimeError(
                f"{side}/{pose.finger}: gap differs: "
                f"{actual['tip_origin_gap_m']} != {pose.tip_origin_gap_m}")
        if actual["reachability"] != pose.reachability:
            raise RuntimeError(
                f"{side}/{pose.finger}: reachability differs")
        if actual["limiting_channel"] != pose.limiting_channel:
            raise RuntimeError(
                f"{side}/{pose.finger}: limiting channel differs")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--side", choices=("right", "left", "both"), default="both")
    parser.add_argument(
        "--check", action="store_true",
        help="fail unless regenerated values match the checked-in manifest")
    args = parser.parse_args(argv)
    sides = ("right", "left") if args.side == "both" else (args.side,)
    output = [generate_side(side) for side in sides]
    if args.check:
        for generated in output:
            check_generated(generated)
    print(json.dumps(output, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
