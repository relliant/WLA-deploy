#!/usr/bin/env python3
"""Offline fit and publish dual Revo2 skeleton-task calibration artifacts.

Run this only after ``capture_skeleton_task_calibration.py`` has exited and the
Virdyn SDK has released both gloves.  The command reads a finalized raw capture,
fits left and right independently, re-fits them again through the strict IO
gate, and atomically publishes one simulation-only bundle.  It has no SDK,
serial, robot-driver, ROS, or G1 control path.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path


_REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_REPO / "src"))

from revo2_control.skeleton_task_pipeline import (  # noqa: E402
    fit_dual_skeleton_task_calibrations,
    save_dual_skeleton_task_calibration_bundle,
)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--capture", required=True,
        help="已完成并含 manifest.json 的七姿势原始采集目录",
    )
    parser.add_argument(
        "--out", required=True,
        help="新的双手校准 bundle 目录；存在时拒绝覆盖",
    )
    return parser


def main(argv=None) -> int:
    args = _parser().parse_args(argv)
    try:
        artifacts = fit_dual_skeleton_task_calibrations(args.capture)
        output = save_dual_skeleton_task_calibration_bundle(
            artifacts,
            capture_run_dir=args.capture,
            output_dir=args.out,
        )
    except (OSError, RuntimeError, TypeError, ValueError) as exc:
        print(f"[fit] FAILED CLOSED: {exc}", file=sys.stderr)
        return 1
    print(f"[fit] COMPLETE: {output}")
    print(f"[fit] raw_capture_sha256={artifacts.raw_capture_sha256}")
    print("[fit] mode=sim; physical_use_approved=false")
    print("[fit] 未连接或移动手套、Revo2、G1。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
