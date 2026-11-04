#!/usr/bin/env python3
"""Capture ALL raw Virdyn glove fields to a persistent, timestamped file.

The ONE canonical glove capture tool. Records every field the SDK's
``GloveMocapData`` exposes -- frameIndex/power/frequency/glove/isUpdate,
sensorState[20], gyr[20][3], acc[20][3], velocity[20][3], position[20][3],
quaternion[20][4] -- for BOTH hands, by hooking the raw SDK callback (so nothing
is dropped the way GloveFrame's slim snapshot drops gyr/acc/velocity).

Data is saved UNDER THE REPO at ``captures/<label>_<UTCstamp>.jsonl`` (NOT /tmp,
which is wiped on reboot), so every capture is kept and diffable. A ``_meta``
header line records label, connect state, frequency, side, and the field schema.

Startup mirrors GloveStreamReader.start() exactly (mHand Studio order):
    ensure_calibration_dir -> set_callback -> initial(WS_Unity) -> connect
    -> get/set_frequency(60) -> set_fingers_horizontal_dimension(True)

The glove dongle is single-owner: STOP glove_viz (or any other reader) before
running this, e.g. ``systemctl --user stop glovaviz.service`` on the Orin.

Usage:
    python scripts/capture_glove_raw.py                 # 15s, label "capture"
    python scripts/capture_glove_raw.py --seconds 20 --label bend_only
    python scripts/capture_glove_raw.py --out /some/dir/foo.jsonl
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time

# repo root = parent of scripts/
_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(_REPO, "src"))

from revo2_control.virdyn import VirdynGlove, NODES_HAND  # noqa: E402
from revo2_control.sdk_workdir import ensure_calibration_dir  # noqa: E402

DEFAULT_SO = os.path.join(
    _REPO, "third_party", "mhandpro_linux_sdk", "lib", "arm64",
    "libVDMocapSDK_mHandProArm64.so")


def _vec3(arr):
    return [[float(arr[i][0]), float(arr[i][1]), float(arr[i][2])]
            for i in range(NODES_HAND)]


def _snapshot(g):
    """Every field of one GloveMocapData struct, JSON-ready."""
    return {
        "frame_index": int(g.frameIndex),
        "power": float(g.devicePower),
        "frequency": int(g.frequency),
        "glove": int(g.glove),
        "is_update": bool(g.isUpdate),
        "sensor_state": [int(g.sensorState[i]) for i in range(NODES_HAND)],
        "gyr": _vec3(g.gyr),
        "acc": _vec3(g.acc),
        "velocity": _vec3(g.velocity),
        "position": _vec3(g.position),
        "quaternion": [[float(g.quaternion[i][j]) for j in range(4)]
                       for i in range(NODES_HAND)],  # wxyz
    }


def _default_out(label: str) -> str:
    # UTC stamp WITHOUT Date.now-in-script concerns (this is a normal CLI).
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    cap_dir = os.path.join(_REPO, "captures")
    os.makedirs(cap_dir, exist_ok=True)
    return os.path.join(cap_dir, f"{label}_{stamp}.jsonl")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--seconds", type=float, default=15.0,
                    help="capture duration (default 15)")
    ap.add_argument("--label", default="capture",
                    help="filename label (default 'capture')")
    ap.add_argument("--out", default=None,
                    help="explicit output path (overrides --label/captures/)")
    ap.add_argument("--so", default=DEFAULT_SO, help="path to the SDK .so")
    ap.add_argument("--hz", type=int, default=60, help="SetFrequency (default 60)")
    args = ap.parse_args(argv)

    out = args.out or _default_out(args.label)

    ensure_calibration_dir()

    lock = threading.Lock()
    latest = {"R": None, "L": None}

    def cb(R, L):
        with lock:
            latest["R"] = _snapshot(R)
            latest["L"] = _snapshot(L)

    g = VirdynGlove(args.so)
    g.set_callback(cb)                 # 1. callback FIRST (Studio order)
    g.initial()                        # 2. WS_Unity + Unity rest rig
    state = g.connect()                # 3. connect
    try:                               # 4-5. frequency (best-effort)
        g.get_frequency()
        g.set_frequency(args.hz)
    except Exception:
        pass
    try:                               # 6. four-finger spread
        g.set_fingers_horizontal_dimension(True)
    except Exception:
        pass

    print(f"connect state = {state} (1=R 2=L 3=both). "
          f"MOVE NOW: bend thumb + sweep thumb + curl fingers. "
          f"Capturing {args.seconds:.0f}s ...", flush=True)

    n = 0
    last = -1
    with open(out, "w") as f:
        f.write(json.dumps({"_meta": {
            "tool": "capture_glove_raw.py",
            "label": args.label,
            "connect_state": int(state),
            "hz": args.hz,
            "seconds": args.seconds,
            "nodes": NODES_HAND,
            "fields": ["frame_index", "power", "frequency", "glove", "is_update",
                       "sensor_state[20]", "gyr[20][3]", "acc[20][3]",
                       "velocity[20][3]", "position[20][3]", "quaternion[20][4]wxyz"],
            "quat_order": "wxyz",
            "note": "R and L are full GloveMocapData snapshots; L may be null if "
                    "only a right glove is connected.",
        }}) + "\n")
        t0 = time.time()
        while time.time() - t0 < args.seconds:
            with lock:
                R = latest["R"]
                L = latest["L"]
            if R is not None and R["frame_index"] != last:
                last = R["frame_index"]
                f.write(json.dumps({"t": round(time.time() - t0, 4),
                                    "R": R, "L": L}) + "\n")
                n += 1
            time.sleep(0.006)

    g.disconnect()
    l_present = latest["L"] is not None
    print(f"captured {n} frames -> {out}  (L_present={l_present})", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
