"""First motion demo: a small, slow, reversible single-finger move (Index only).

Sequence (Revo2 order [Thumb,ThumbAux,Index,Middle,Ring,Pinky]; all channels
use the SDK normalized 0..1000 range):
  1. read baseline motor status
  2. set unit mode = Normalized
  3. move Index 0 -> 300 (~30%) over 1500 ms, hold, read
  4. move Index back to 0 over 1500 ms, read

Thumb and all other fingers are commanded to 0 (open) throughout.

NOTE: this sends an ABSOLUTE vector, so fingers resting at a nonzero
position (e.g. thumb) also move. To move ONE finger while HOLDING the
others where they are, use examples/move_one_demo.py (Revo2Hand.move_one). Every command
passes through revo2_control.safety (range 0..1000,
duration floor 200ms). Ctrl-C aborts.

    source .venv/bin/activate
    python examples/safe_finger_demo.py            # auto-discover port
    python examples/safe_finger_demo.py /dev/ttyUSB0 127
"""
import asyncio
import sys

from revo2_control import Revo2Hand
from revo2_control.safety import NUM_FINGERS

INDEX = 2          # channel order: [Thumb, ThumbAux, Index, Middle, Ring, Pinky]
TARGET = 300       # ~30% closed
DURATION_MS = 1500 # slow


def _open_vec():
    return [0] * NUM_FINGERS


def _index_vec(value):
    v = _open_vec()
    v[INDEX] = value
    return v


async def main(argv):
    port = argv[1] if len(argv) > 1 else None
    slave = int(argv[2], 0) if len(argv) > 2 else None

    hand = await Revo2Hand.connect(port=port, slave_id=slave)
    info = hand.info
    print("[connect] {} (slave {})".format(getattr(info, "description", info), hand.slave_id))

    base = await hand.read_state()
    print("[baseline] {}".format(base.description))

    await hand.set_unit_mode_normalized()
    print("[mode] Normalized")

    print("[move] Index 0 -> {} over {} ms".format(TARGET, DURATION_MS))
    sent = await hand.move(_index_vec(TARGET), [DURATION_MS] * NUM_FINGERS)
    print("[move] sent (clamped) = {}".format(sent))
    await asyncio.sleep(DURATION_MS / 1000.0 + 0.5)
    mid = await hand.read_state()
    print("[after-open] {}".format(mid.description))

    await asyncio.sleep(1.0)

    print("[move] Index back to 0 over {} ms".format(DURATION_MS))
    sent = await hand.move(_open_vec(), [DURATION_MS] * NUM_FINGERS)
    print("[move] sent (clamped) = {}".format(sent))
    await asyncio.sleep(DURATION_MS / 1000.0 + 0.5)
    end = await hand.read_state()
    print("[after-return] {}".format(end.description))

    await hand.close()
    print("[done] hand returned to open; connection closed.")


if __name__ == "__main__":
    try:
        asyncio.run(main(sys.argv))
    except KeyboardInterrupt:
        print("\n[abort] interrupted by user", file=sys.stderr)
        sys.exit(130)
    except Exception as e:
        print("[error] {!r}".format(e), file=sys.stderr)
        sys.exit(1)
