#!/usr/bin/env python3
"""Build a v8 thumb calibration JSON from saved thumb diagnostic clips."""
from __future__ import annotations

import argparse
import json
import math
import statistics
from pathlib import Path

from revo2_control.glove_stream import GloveFrame
from revo2_control.hand_calibration import (
    HandCalibration,
    load_calibration,
    save_calibration,
)
from revo2_control.revo2_urdf import (
    default_urdf_path,
    glove_frame_to_revo2_positions_cf,
    parse_revo2_urdf,
)
from revo2_control.thumb_diag_calibration import fit_thumb_task_calibration


def _frame_from_quats(quats):
    return GloveFrame(
        frame_index=0,
        power=1.0,
        frequency=60,
        positions=[(0.0, 0.0, 0.0)] * len(quats),
        quaternions=[tuple(q) for q in quats],
        sensor_states=[1] * len(quats),
    )


def _load_phase(path: Path, keep: float):
    rows = []
    with path.open() as f:
        for line in f:
            d = json.loads(line)
            if "_meta" in d:
                continue
            rows.append((float(d.get("phase_t", d.get("t", 0.0))),
                         _frame_from_quats(d["quaternions"])))
    if not rows:
        raise ValueError(f"{path}: no frames")
    if keep >= 1.0:
        return [fr for _t, fr in rows]
    t0 = min(t for t, _fr in rows)
    t1 = max(t for t, _fr in rows)
    span = max(0.0, t1 - t0)
    lo = t0 + (1.0 - keep) * 0.5 * span
    hi = t1 - (1.0 - keep) * 0.5 * span
    central = [fr for t, fr in rows if lo <= t <= hi]
    return central or [fr for _t, fr in rows]


def _percentile(vals, pct):
    vals = sorted(float(v) for v in vals)
    k = (len(vals) - 1) * pct / 100.0
    i = int(math.floor(k))
    j = int(math.ceil(k))
    if i == j:
        return vals[i]
    return vals[i] * (j - k) + vals[j] * (k - i)


def _print_summary(diag_dir: Path, cal: HandCalibration, keep: float) -> None:
    tree = parse_revo2_urdf(default_urdf_path(cal.side), cal.side)
    for phase in ("rest", "straight_sweep", "bend_only", "natural_pinch"):
        frames = _load_phase(diag_dir / f"{phase}.jsonl", keep)
        thumb = []
        opp = []
        for frame in frames:
            pos = glove_frame_to_revo2_positions_cf(
                frame, tree, cal.side, calibration=cal)
            thumb.append(pos[0])
            opp.append(pos[1])
        print(
            f"{phase}: "
            f"thumb_med={statistics.median(thumb):.0f} "
            f"thumb_p95={_percentile(thumb, 95):.0f} "
            f"opp_med={statistics.median(opp):.0f} "
            f"opp_p95={_percentile(opp, 95):.0f}")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--diag-dir", required=True,
                        help="Directory containing rest/straight_sweep/bend_only jsonl files")
    parser.add_argument("--output", required=True,
                        help="Calibration JSON path to write")
    parser.add_argument("--base",
                        help="Existing calibration JSON whose C/G/N should be preserved")
    parser.add_argument("--side", default="right", choices=("right", "left"))
    parser.add_argument("--keep", type=float, default=0.8,
                        help="Central fraction of each clip to use")
    args = parser.parse_args()

    diag_dir = Path(args.diag_dir)
    base = load_calibration(args.base, migrate=False) if args.base else None
    cal = fit_thumb_task_calibration(
        side=args.side,
        base_calibration=base,
        rest_frames=_load_phase(diag_dir / "rest.jsonl", args.keep),
        straight_sweep_frames=_load_phase(
            diag_dir / "straight_sweep.jsonl", args.keep),
        bend_only_frames=_load_phase(diag_dir / "bend_only.jsonl", args.keep),
    )
    save_calibration(cal, args.output)
    print(f"wrote {args.output}")
    print(
        f"flags: rest={cal.has_rest} V={cal.has_full_opposition} "
        f"B={cal.has_thumb_bend} G={cal.has_full_fist} N={cal.has_pinch}")
    print(f"thumb_task_span_m={cal.thumb_task_flex_full_span:.4f}")
    _print_summary(diag_dir, cal, args.keep)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
