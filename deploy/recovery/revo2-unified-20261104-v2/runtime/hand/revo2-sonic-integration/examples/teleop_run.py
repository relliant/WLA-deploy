"""End-to-end glove -> Revo2 teleop runner (Virdyn/mHand IMU glove over UDP).

Pipeline: UDP packet (from mHand Studio on Windows) -> parse_quaternion_frame ->
pick parent/child bone pairs per finger -> quats_to_positions (bend + calibration
+ safety clamp) -> Revo2Hand.move (or just print, in --dry-run).

--dry-run is the default and sends NOTHING to the hand: it parses, maps, and
prints the target positions so we can validate the whole chain safely before any
motion. Live mode is a legacy path and requires --drive plus --legacy-drive.

Config (FrameSpec + bone pairing + calibration) is loaded from a JSON file,
because the real Virdyn packet layout must be discovered first with glove_sniff.py.

    source .venv/bin/activate
    python examples/teleop_run.py --config teleop_config.json            # dry-run
    python examples/teleop_run.py --config teleop_config.json --drive --legacy-drive
"""
import argparse
import asyncio
import json
import sys

from revo2_control.glove_udp import FrameSpec, parse_quaternion_frame, receive_frames
from revo2_control.teleop import FlexCalibration, quats_to_positions
from revo2_control.safety import NUM_FINGERS


def load_config(path):
    with open(path) as f:
        cfg = json.load(f)
    spec = FrameSpec(**cfg["frame_spec"])
    # bone_pairs: list of 6 [parent_index, child_index] into the parsed bone list
    pairs_idx = cfg["bone_pairs"]
    if len(pairs_idx) != NUM_FINGERS:
        raise ValueError("bone_pairs must have {} entries".format(NUM_FINGERS))
    calib = [FlexCalibration(c["open"], c["closed"]) for c in cfg["calibration"]]
    if len(calib) != NUM_FINGERS:
        raise ValueError("calibration must have {} entries".format(NUM_FINGERS))
    channel_order = cfg.get("channel_order", list(range(NUM_FINGERS)))
    port = cfg.get("udp_port", 5001)
    return spec, pairs_idx, calib, channel_order, port


def frame_to_positions(payload, spec, pairs_idx, calib, channel_order):
    bones = parse_quaternion_frame(payload, spec)
    pairs = [(bones[p], bones[c]) for (p, c) in pairs_idx]
    return quats_to_positions(pairs, calib, channel_order=channel_order)


async def run(args):
    spec, pairs_idx, calib, channel_order, port = load_config(args.config)
    hand = None
    if args.drive:
        from revo2_control import Revo2Hand
        hand = await Revo2Hand.connect()
        await hand.set_unit_mode_normalized()
        print("[teleop] DRIVE mode — hand connected (slave {})".format(hand.slave_id))
    else:
        print("[teleop] DRY-RUN — parsing + mapping only, hand will NOT move")

    n = 0
    try:
        frames = receive_frames(port=port, timeout=args.timeout)
        while True:
            try:
                payload = next(frames)
            except StopIteration:
                break
            except (TimeoutError, OSError):
                # socket timed out waiting for the next frame -> end of stream
                print("[teleop] no more frames (timeout) — stopping")
                break
            try:
                pos = frame_to_positions(payload, spec, pairs_idx, calib, channel_order)
            except Exception as e:
                print("[teleop] parse/map error: {}".format(e), file=sys.stderr)
                continue
            n += 1
            if args.drive and hand is not None:
                await hand.move(pos, [args.move_ms] * NUM_FINGERS, min_ms=args.move_ms, max_ms=args.move_ms)
            if n % args.print_every == 0:
                print("[frame {}] target positions = {}".format(n, pos))
            if args.frames and n >= args.frames:
                break
    finally:
        if hand is not None:
            await hand.close()
            print("[teleop] hand connection closed")


def main(argv):
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", required=True, help="JSON config (frame_spec, bone_pairs, calibration)")
    ap.add_argument("--drive", action="store_true",
                    help="ACTUALLY MOVE THE HAND through the legacy UDP mapping")
    ap.add_argument("--legacy-drive", action="store_true",
                    help="required acknowledgement for --drive on this legacy entrypoint")
    ap.add_argument("--move-ms", type=int, default=120, help="per-frame move duration in live mode")
    ap.add_argument("--timeout", type=float, default=30.0)
    ap.add_argument("--frames", type=int, default=0, help="stop after N frames (0 = run until timeout)")
    ap.add_argument("--print-every", type=int, default=10)
    args = ap.parse_args(argv[1:])
    if args.drive and not args.legacy_drive:
        print("[teleop] REFUSING legacy --drive: this script uses the old UDP "
              "mapping path. For current thumb/canonical mapping use "
              "examples/glove_viz.py --drive --yes, or re-run this command "
              "with --drive --legacy-drive to intentionally use the legacy "
              "path.", file=sys.stderr)
        return 3
    try:
        asyncio.run(run(args))
    except KeyboardInterrupt:
        print("\n[teleop] stopped by user")
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
