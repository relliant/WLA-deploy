"""Replay a recorded glove->Revo2 teleop session (examples/teleop_playback.py).

Reads a JSONL recording produced by glove_teleop.py --record and replays it
paced by the recorded timestamps (revo2_control.recording.iter_playback), at
real speed by default or faster with --speed.

Two targets:
  (default, SAFE)  print each frame's 6 Revo2 positions as they would be sent.
                   Touches NO hardware. Use this to inspect / feed a visualizer.
  --drive          replay the recorded positions to the REAL hand via
                   Revo2Hand.move. This MOVES THE HAND, so it is gated behind an
                   explicit --yes confirmation flag; without --yes the script
                   refuses and never even connects to the hand.

The load-bearing logic (run_safe_playback / run_drive_playback / format_frame)
takes injectable sink+sleep so it is fully unit-testable offline against a
recorded file and a fake hand -- no glove and no real hand needed.

Usage:
  source .venv/bin/activate
  python examples/teleop_playback.py session.jsonl                 # safe, real speed
  python examples/teleop_playback.py session.jsonl --speed 2.0     # safe, 2x
  python examples/teleop_playback.py session.jsonl --drive --yes   # MOVES THE HAND
"""
import argparse
import asyncio
import sys
import time

from revo2_control.recording import load_recording, iter_playback
from revo2_control.safety import NUM_FINGERS


def format_frame(f) -> str:
    """One-line human-readable summary of a RecordedFrame (time, index, the 6
    target positions). Used by the safe print path."""
    return "t={:.3f}s  frame {}  positions={}".format(f.t, f.frame_index, list(f.positions))


def run_safe_playback(frames, speed=1.0, sink=print, sleep=time.sleep) -> int:
    """SAFE replay: pace by recorded timestamps and hand each frame's summary to
    ``sink`` (default: print). Never touches the hand. Returns the frame count.
    ``sleep`` is injectable so tests don't actually wait."""
    n = 0
    for f in iter_playback(frames, speed=speed, sleep=sleep):
        sink(format_frame(f))
        n += 1
    return n


async def run_drive_playback(frames, hand, speed=1.0, move_ms=100, sleep=time.sleep):
    """DRIVE replay: pace by recorded timestamps and send each frame's positions
    to the real hand via ``hand.move``. Returns the list of sent (clamped)
    position vectors, in order. ``sleep`` is injectable for tests. This is the
    hand-moving path -- callers must have user confirmation before invoking it.

    Passes ``min_ms=max_ms=move_ms`` to ``hand.move``: Revo2Hand.move's defaults
    are min_ms=200 / max_ms=2000, so a faster ``--move-ms`` (e.g. 50ms) would
    silently get lifted up to 200ms and the replay would slow to a crawl while
    looking like it honored the flag. Pinning both bounds makes the SDK respect
    the requested per-frame duration exactly.
    """
    sent = []
    for f in iter_playback(frames, speed=speed, sleep=sleep):
        result = await hand.move(list(f.positions), [move_ms] * NUM_FINGERS,
                                 min_ms=move_ms, max_ms=move_ms)
        sent.append(list(result) if result is not None else list(f.positions))
    return sent


async def _drive_main(frames, args):
    from revo2_control import Revo2Hand
    hand = await Revo2Hand.connect()
    try:
        await hand.set_unit_mode_normalized()
        print("[playback] DRIVE — replaying {} frames to the hand (slave {})"
              .format(len(frames), hand.slave_id))
        await run_drive_playback(frames, hand, speed=args.speed, move_ms=args.move_ms)
        print("[playback] drive replay done")
    finally:
        await hand.close()
        print("[playback] hand connection closed")


def main(argv):
    ap = argparse.ArgumentParser(description="Replay a recorded glove->Revo2 teleop session.")
    ap.add_argument("file", help="recording JSONL produced by glove_teleop.py --record")
    ap.add_argument("--speed", type=float, default=1.0, help="playback speed multiplier (>0)")
    ap.add_argument("--drive", action="store_true",
                    help="ACTUALLY MOVE THE HAND (replays positions to the real hand)")
    ap.add_argument("--yes", action="store_true",
                    help="required confirmation for --drive (without it, --drive refuses)")
    ap.add_argument("--move-ms", type=int, default=100,
                    help="per-frame move duration sent to the hand in --drive mode")
    args = ap.parse_args(argv[1:])

    if args.speed <= 0:
        print("[playback] --speed must be > 0", file=sys.stderr)
        return 2

    meta, frames = load_recording(args.file, with_meta=True)
    if not frames:
        print("[playback] no frames in {}".format(args.file), file=sys.stderr)
        return 1
    print("[playback] loaded {} frames from {}  (meta: {})".format(len(frames), args.file, meta))

    if args.drive:
        if not args.yes:
            # Refuse and do NOT connect to / move the hand.
            print("[playback] REFUSING --drive without --yes: replaying a recorded "
                  "sequence MOVES THE REAL HAND. Re-run with --drive --yes to confirm.",
                  file=sys.stderr)
            return 3
        asyncio.run(_drive_main(frames, args))
        return 0

    # SAFE default: print each frame's target positions, hand stays still.
    print("[playback] SAFE — printing positions at speed {}x, hand will NOT move".format(args.speed))
    run_safe_playback(frames, speed=args.speed, sink=print)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
