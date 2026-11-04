"""Native Virdyn mHand Pro -> Revo2 teleoperation (the real thing).

Pipeline:  glove .so callback (GloveMocapData, 20-node quaternions)
        -> glove_frame_to_revo2_positions
           (chain-sum flexion + wrist-frame thumb opposition, in the correct
            Revo2 channel order [Thumb, ThumbAux, Index, Middle, Ring, Pinky]
            -> calibration -> uniform per-slot SDK command scale 0..1000
            -> safety)
        -> Revo2Hand.move

Modes:
  --calibrate         guide open/closed poses, save calibration JSON, exit
  (default dry-run)   stream glove -> print target positions, hand does NOT move
  --drive             legacy live path; refuses unless --legacy-drive is also set
  --legacy-drive      explicitly allow the old native mapping to MOVE THE HAND
  --record FILE       additionally log each frame (glove pose + clamped 6
                      positions) to a JSONL file; works in dry-run AND --drive.
                      Replay later with examples/teleop_playback.py.

Requires the dongle plugged into the Orin (driver loaded -> /dev/ttyXRUSB0) and
the glove powered/paired. Usage:
  source .venv/bin/activate
  python examples/glove_teleop.py --calibrate --calib glove_calib.json
  python examples/glove_teleop.py --calib glove_calib.json              # dry-run
  python examples/glove_teleop.py --calib glove_calib.json --record s.jsonl  # dry-run + record
  python examples/glove_teleop.py --calib glove_calib.json --drive --legacy-drive
"""
import argparse
import asyncio
import json
import sys
import threading
import time

import os

from revo2_control.virdyn import (
    VirdynGlove, GloveMocapData,
    glove_frame_to_revo2_raw, glove_frame_to_revo2_positions,
)
from revo2_control.sdk_workdir import ensure_calibration_dir
from revo2_control.teleop import GloveCalibrator, FlexCalibration
from revo2_control.safety import NUM_FINGERS
from revo2_control.recording import RecordedFrame, SessionRecorder

DEFAULT_SO = "third_party/mhandpro_linux_sdk/lib/arm64/libVDMocapSDK_mHandProArm64.so"


def build_record_meta(args) -> dict:
    """Header for a recording made by this teleop session.

    Captures the provenance needed to interpret/replay the file later: which
    hand, the streaming rate (fps), whether the hand was being driven, and the
    calibration / SDK library used (by basename, not full path). Pure: builds a
    plain dict from args, touches no hardware -- so it is unit-testable offline.
    """
    calib = getattr(args, "calib", None)
    return {
        "source": "glove_teleop",
        "hand": "right",
        "fps": float(getattr(args, "rate", 0.0)),
        "drive": bool(getattr(args, "drive", False)),
        "calib": os.path.basename(calib) if calib else None,
        "so": os.path.basename(getattr(args, "so", "") or ""),
        "move_ms": int(getattr(args, "move_ms", 0)),
    }


class LatestFrame:
    """Thread-safe holder for the most recent right-hand frame from the callback."""
    def __init__(self):
        self._lock = threading.Lock()
        self._data = None

    def set(self, gmd: GloveMocapData):
        with self._lock:
            self._data = gmd

    def get(self):
        with self._lock:
            return self._data


def _bends_from_frame(gmd: GloveMocapData):
    """The 6 raw scalars in correct Revo2 order
    [Thumb(flex), ThumbAux(opposition), Index, Middle, Ring, Pinky] -- the SAME
    quantities glove_frame_to_revo2_positions normalizes, so calibration and
    runtime stay consistent."""
    return glove_frame_to_revo2_raw(gmd)


def open_glove(so_path):
    # Ensure the Virdyn pose solver's CalibrationFiles dir exists + holds the two
    # XMLs BEFORE any SDK call. The SDK looks for it next to the running
    # interpreter (dirname(realpath('/proc/self/exe'))); if missing/unwritable the
    # per-node quaternions stay FROZEN. ensure_calibration_dir() auto-creates it
    # when writable, else prints the exact sudo fix (never suppresses the
    # diagnostic). See revo2_control.sdk_workdir.
    ensure_calibration_dir()
    # mHand Studio order (decompiled, authoritative): register the data callback
    # FIRST, THEN Initial (WS_Unity + Unity-frame rest rig), THEN Connect, then
    # GetFrequency/SetFrequency(60). Registering the callback before Initial is
    # what makes the per-node quaternions arrive LIVE rather than frozen.
    glove = VirdynGlove(so_path)
    latest = LatestFrame()

    def cb(right, left):
        # right hand drives our right Revo2
        latest.set(right.Clone() if hasattr(right, "Clone") else right)

    glove.set_callback(cb)        # 1. callback FIRST
    glove.initial()               # 2. WS_Unity + Unity-frame rest rig
    state = glove.connect()       # 3. connect
    try:                          # 4-5. frequency (best-effort, informational)
        glove.get_frequency()
        glove.set_frequency(60)
    except Exception:
        pass
    print("[glove] connect() -> state {}".format(state))
    return glove, latest


def do_calibrate(args):
    glove, latest = open_glove(args.so)
    cal = GloveCalibrator()
    try:
        for phase, adder, secs in (("OPEN  (spread hand flat)", cal.add_open, args.seconds),
                                   ("CLOSED(make a fist)", cal.add_closed, args.seconds)):
            input("\n>>> Pose: {}  — hold it, then press ENTER to record {}s...".format(phase, secs))
            t0 = time.monotonic()
            n = 0
            while time.monotonic() - t0 < secs:
                gmd = latest.get()
                if gmd is not None:
                    adder(_bends_from_frame(gmd))
                    n += 1
                time.sleep(0.02)
            print("    recorded {} samples".format(n))
        calib = cal.build()
        data = GloveCalibrator.calibrations_to_list(calib)
        with open(args.calib, "w") as f:
            json.dump({"calibration": data}, f, indent=2)
        print("\n[calib] saved {} -> {}".format(data, args.calib))
    finally:
        glove.disconnect()


def load_calib(path):
    with open(path) as f:
        d = json.load(f)
    return GloveCalibrator.calibrations_from_list(d["calibration"])


async def _connect_stream_hand(args):
    if args.drive:
        from revo2_control import Revo2Hand
        hand = await Revo2Hand.connect()
        await hand.set_unit_mode_normalized()
        print("[teleop] DRIVE mode — hand connected (slave {})".format(
            hand.slave_id))
        return hand
    print("[teleop] DRY-RUN — printing target positions, hand will NOT move")
    return None


def _open_stream_recorder(args):
    # Optional recording: append each frame's glove pose + the EXACT clamped 6
    # positions we computed (the same vector that drives the hand when --drive).
    # Works in dry-run and drive alike. t is seconds since the loop started, so
    # playback can reproduce real timing. Recorder flushes per line, so a crash
    # leaves a valid replayable prefix.
    if not args.record:
        return None
    recorder = SessionRecorder(args.record, meta=build_record_meta(args))
    print("[teleop] RECORD -> {}".format(args.record))
    return recorder


async def _process_stream_frame(args, gmd, calib, hand, recorder, n, elapsed):
    pos = glove_frame_to_revo2_positions(gmd, calib)
    if args.drive and hand is not None:
        await hand.move(pos, [args.move_ms] * NUM_FINGERS,
                        min_ms=args.move_ms, max_ms=args.move_ms)
    if recorder is not None:
        recorder.record(RecordedFrame.from_glove(elapsed, gmd, pos))
    if n % args.print_every == 0:
        print("[frame {}] target = {}".format(n, pos))
    await asyncio.sleep(max(0.0, 1.0 / args.rate))


async def _close_stream_resources(glove, recorder, hand, args):
    glove.disconnect()
    if recorder is not None:
        recorder.close()
        print("[teleop] recording closed — {} frames -> {}".format(
            recorder.count, args.record))
    if hand is not None:
        await hand.close()
        print("[teleop] hand connection closed")


async def do_stream(args):
    calib = load_calib(args.calib)
    glove, latest = open_glove(args.so)
    hand = None
    recorder = None
    # Everything that needs cleanup is built INSIDE the try below so that ANY
    # failure during setup (Revo2Hand.connect, SessionRecorder opening its
    # output file, etc.) still runs the finally and tears the glove + hand +
    # recorder back down. The previous wiring built the recorder OUTSIDE the
    # try, so an unwritable --record path skipped finally entirely and left
    # the dongle session live + the SDK callback registered.
    n = 0
    t0 = time.monotonic()
    t_end = t0 + args.seconds if args.seconds else None
    try:
        hand = await _connect_stream_hand(args)
        recorder = _open_stream_recorder(args)
        while True:
            now = time.monotonic()
            if t_end and now > t_end:
                break
            gmd = latest.get()
            if gmd is None:
                time.sleep(0.01)
                continue
            n += 1
            await _process_stream_frame(
                args, gmd, calib, hand, recorder, n, now - t0)
    finally:
        await _close_stream_resources(glove, recorder, hand, args)


def main(argv):
    ap = argparse.ArgumentParser()
    ap.add_argument("--so", default=DEFAULT_SO)
    ap.add_argument("--calib", default="glove_calib.json")
    ap.add_argument("--calibrate", action="store_true", help="run calibration, save JSON, exit")
    ap.add_argument("--drive", action="store_true",
                    help="ACTUALLY MOVE THE HAND through the legacy native mapping")
    ap.add_argument("--legacy-drive", action="store_true",
                    help="required acknowledgement for --drive on this legacy entrypoint")
    ap.add_argument("--seconds", type=float, default=0.0, help="0 = run until Ctrl-C (calibrate uses per-phase secs)")
    ap.add_argument("--move-ms", type=int, default=100)
    ap.add_argument("--rate", type=float, default=30.0)
    ap.add_argument("--print-every", type=int, default=15)
    ap.add_argument("--record", default=None, metavar="FILE.jsonl",
                    help="also record each frame (glove pose + clamped positions) to a JSONL file")
    args = ap.parse_args(argv[1:])
    if args.drive and not args.legacy_drive:
        print("[teleop] REFUSING legacy --drive: this script uses the old "
              "native mapping path. For current thumb/canonical mapping use "
              "examples/glove_viz.py --drive --yes, or re-run this command "
              "with --drive --legacy-drive to intentionally use the legacy "
              "path.", file=sys.stderr)
        return 3
    if args.calibrate:
        if args.seconds == 0.0:
            args.seconds = 3.0
        do_calibrate(args)
        return 0
    try:
        asyncio.run(do_stream(args))
    except KeyboardInterrupt:
        print("\n[teleop] stopped by user")
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
