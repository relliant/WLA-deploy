#!/usr/bin/env python3
"""Build a real recorded request for a contract from a training view (host-side tool).

Runs on the deployment host: reads one episode of a derived 30 Hz view, selects the
canonical four-frame history with the same helper the deployment observation path
uses, and writes a request that md_wla_plan_bridge.py can replay against the local
model service. The anchor comes from the view's legal anchor list and every history
target must exist, so no synthetic padding or interpolation enters the request.

This tool only prepares data. It never contacts a service, opens a device or sends a
robot command; running the resulting request through recorded-smoke stays a separate,
explicit step.

Example (on Thor, after the view has been fetched):

    ./.venv-md_wla-thor/bin/python -I -B tools/build_revo2_recorded_request.py \
      --view /tmp/recorded/view --bundle releases/md_wla-revo2-job65887-step2200/bundle \
      --episode 2 --output assets/inputs/recorded-request.json
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys

import numpy as np
import pyarrow.parquet as pq

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.append(str(HERE))

from md_wla_thor.wla.wla_model_selection import contract_for_bundle  # noqa: E402

from md_wla.data.revo2_native import legal_anchors  # noqa: E402
from md_wla.data.video import nearest_history_selection, read_video_frames  # noqa: E402
from md_wla.deploy.brainco.wire import encode_frames  # noqa: E402
from md_wla.deploy.revo2.observation import history_identity  # noqa: E402

RAW_STATE_WIDTH = 41
FRAME_SHAPE = (4, 480, 640, 3)


def build(view: Path, bundle: Path, episode: int, output: Path) -> dict:
    view, bundle, output = Path(view), Path(bundle), Path(output)
    manifest = json.loads((view / "meta/revo2_view.json").read_text())
    descriptor = json.loads((view / "meta/revo2_normalization.json").read_text())
    if descriptor["statistics_hash"] != manifest["statistics_hash"]:
        raise ValueError("view and normalization statistics differ")
    record = next((r for r in manifest["episodes"] if r["episode_index"] == episode), None)
    if record is None:
        raise ValueError(f"view has no episode {episode}")
    columns = pq.read_table(view / record["data_path"]).to_pydict()
    rows = len(columns["source.selected_capture_ns"])
    grid_ns = np.asarray(columns["source.grid_capture_ns"], dtype=np.int64)
    states = np.asarray(columns["observation.state"], dtype=np.float32)
    if states.shape != (rows, RAW_STATE_WIDTH):
        raise ValueError(f"unexpected raw state width: {states.shape}")
    anchors = legal_anchors(columns, max_gap_s=manifest["max_gap_s"])
    if not anchors:
        raise ValueError("episode has no legal anchor with a full 1.5s history")
    anchor = anchors[len(anchors) // 2]
    selection = nearest_history_selection((grid_ns - grid_ns[0]) / 1e9, anchor)
    if not all(selection.valid):
        raise ValueError(f"history targets missing at anchor {anchor}: {selection.valid}")
    indices = list(selection.indices)
    # Decode only the selected frames: the view loader takes explicit indices.
    frames = np.asarray(read_video_frames(view / record["video_path"], indices))
    if frames.shape != FRAME_SHAPE or frames.dtype != np.uint8:
        raise ValueError(f"unexpected frame tensor: {frames.shape} {frames.dtype}")
    states4, times4 = states[indices], grid_ns[indices]
    task_text = record["task"]["instruction"]
    bundle_manifest = json.loads((bundle / "bundle.json").read_text())
    codec = json.loads((bundle / "codec.json").read_text())
    try:
        # Both Revo2 codecs share the v1/v2 schemas, so the codec name decides.
        contract = contract_for_bundle(bundle_manifest["schema"], codec["name"])
    except (KeyError, TypeError) as exc:
        raise ValueError("bundle has no supported schema") from exc
    if contract.name != "revo2":
        raise ValueError("recorded Revo2 request requires a Revo2 bundle")
    request = {
        "schema": contract.request_schema,
        "bundle_id": hashlib.sha256((bundle / "bundle.json").read_bytes()).hexdigest(),
        "session_id": f"recorded-{record.get('capture_session_id', 'session')}",
        "request_id": f"{contract.name}-recorded-ep{episode:06d}-{anchor}",
        "seq": 0, "reset": True,
        "anchor_ns": int(times4[-1]),
        "history_times_ns": [int(t) for t in times4],
        "history_valid": [True, True, True, True],
        "history_id": history_identity(frames, states4, times4, task_text),
        "frames_rgb": encode_frames(frames),
        contract.state_field: states4.tolist(),
        "description": task_text,
        "noise_seed": 0,
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(request) + "\n")
    return {
        "episode_index": episode, "rows": rows, "legal_anchors": len(anchors), "anchor": anchor,
        "selected_indices": indices,
        "history_spacing_s": [round(float((times4[i + 1] - times4[i]) / 1e9), 4) for i in range(3)],
        "request_bytes": output.stat().st_size,
        "request_schema": contract.request_schema, "state_field": contract.state_field,
        "bundle_id": request["bundle_id"], "history_id": request["history_id"],
        "task": task_text, "output": str(output), "source_episode_id": record.get("source_episode_id"),
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--view", type=Path, required=True, help="derived 30Hz view directory")
    parser.add_argument("--bundle", type=Path, required=True, help="selected bundle directory")
    parser.add_argument("--episode", type=int, required=True, help="episode_index from the view manifest")
    parser.add_argument("--output", type=Path, required=True, help="new request JSON path")
    args = parser.parse_args(argv)
    for path in (args.view, args.bundle):
        if not path.is_dir() or path.is_symlink():
            parser.error(f"expected an existing directory, not a symlink: {path}")
    if args.output.exists() or args.output.is_symlink():
        parser.error("output already exists; keep earlier requests and choose a new path")
    print(json.dumps(build(args.view, args.bundle, args.episode, args.output), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
