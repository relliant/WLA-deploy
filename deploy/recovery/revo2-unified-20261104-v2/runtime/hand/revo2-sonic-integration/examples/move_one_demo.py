"""Move ONE finger while holding all others — the corrected single-finger demo.

Unlike examples/safe_finger_demo.py (which sent an absolute 6-vector, so a finger
resting at a nonzero position moved unintentionally), this uses
Revo2Hand.move_one: it reads the live positions and holds every other finger
where it is, moving only the chosen finger. Resting fingers do NOT move.

    source .venv/bin/activate
    python examples/move_one_demo.py                  # default: index finger
    python examples/move_one_demo.py --finger 2 --value 400

Safety: this MOVES the hand. Run only after confirming the hand is fixed and the
area is clear. The motion is bounded (one finger, slow), every command clamped
(0..1000 range, duration floor). Ctrl-C aborts.
"""
import argparse
import asyncio
import sys

from revo2_control import Revo2Hand
from revo2_control.safety import NUM_FINGERS

FINGER_NAMES = ["Thumb", "ThumbAux", "Index", "Middle", "Ring", "Pinky"]


async def main(argv):
    ap = argparse.ArgumentParser()
    ap.add_argument("--finger", type=int, default=2, help="0..5 (default 2=Index)")
    ap.add_argument("--value", type=int, default=300, help="target 0..1000 (~30%% default)")
    ap.add_argument("--duration-ms", type=int, default=1500)
    ap.add_argument("--port", default=None)
    ap.add_argument("--slave", type=lambda s: int(s, 0), default=None)
    args = ap.parse_args(argv[1:])

    if not (0 <= args.finger < NUM_FINGERS):
        print("[error] --finger must be 0..{}".format(NUM_FINGERS - 1), file=sys.stderr)
        return 2

    hand = await Revo2Hand.connect(port=args.port, slave_id=args.slave)
    print("[connect] {} (slave {})".format(
        getattr(hand.info, "description", hand.info), hand.slave_id))
    await hand.set_unit_mode_normalized()

    base = await hand.read_state()
    print("[baseline] {}".format(base.description))

    name = FINGER_NAMES[args.finger]
    print("[move_one] {} (idx {}) -> {} over {} ms; ALL OTHER FINGERS HELD".format(
        name, args.finger, args.value, args.duration_ms))
    sent = await hand.move_one(args.finger, args.value, duration_ms=args.duration_ms)
    print("[move_one] sent (clamped) = {}".format(sent))
    await asyncio.sleep(args.duration_ms / 1000.0 + 0.5)
    mid = await hand.read_state()
    print("[after] {}".format(mid.description))

    # return that finger to its baseline position, others still held
    print("[move_one] return {} to baseline {}".format(name, base.positions[args.finger]))
    await hand.move_one(args.finger, base.positions[args.finger], duration_ms=args.duration_ms)
    await asyncio.sleep(args.duration_ms / 1000.0 + 0.5)
    end = await hand.read_state()
    print("[after-return] {}".format(end.description))

    await hand.close()
    print("[done] only {} moved; other fingers held throughout.".format(name))


if __name__ == "__main__":
    try:
        sys.exit(asyncio.run(main(sys.argv)) or 0)
    except KeyboardInterrupt:
        print("\n[abort] interrupted by user", file=sys.stderr)
        sys.exit(130)
    except Exception as e:
        print("[error] {!r}".format(e), file=sys.stderr)
        sys.exit(1)
