"""Read-only Revo2 bring-up: connect, print device info + motor status, close.

Sends NO motion commands. The hand will not move. Use this to verify the
full comms path (CH340 -> /dev/ttyUSB0 -> Modbus -> hand) is healthy.

    source .venv/bin/activate
    python examples/read_state.py            # auto-detect
    python examples/read_state.py /dev/ttyUSB0 127   # explicit port + slave_id
"""
import asyncio
import sys

from revo2_control import Revo2Hand


async def main(argv):
    port = argv[1] if len(argv) > 1 else None
    slave = int(argv[2], 0) if len(argv) > 2 else None

    where = port if port else "auto-detect"
    print("[connect] port={} slave_id={}".format(where, slave))
    hand = await Revo2Hand.connect(port=port, slave_id=slave)
    print("[connect] OK, slave_id={}".format(hand.slave_id))

    info = await hand.device_info()
    print("[device_info] {}".format(getattr(info, "description", info)))

    state = await hand.read_state()
    print("[motor_status] {}".format(state.description))

    await hand.close()
    print("[close] done -- no motion was commanded.")


if __name__ == "__main__":
    try:
        asyncio.run(main(sys.argv))
    except Exception as e:
        print("[error] {!r}".format(e), file=sys.stderr)
        sys.exit(1)
