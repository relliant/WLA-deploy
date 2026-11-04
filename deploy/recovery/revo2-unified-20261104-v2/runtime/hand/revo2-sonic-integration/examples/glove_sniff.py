"""Capture raw Virdyn/mHand UDP packets and hexdump them, to reverse the format.

Run this on the Orin while mHand Studio (on Windows) broadcasts to this machine's
IP. It prints packet length + a hexdump + a float interpretation guess, so we can
work out the real FrameSpec (offsets, float order, bone count).

    source .venv/bin/activate
    python examples/glove_sniff.py --port 5001 --count 5

This sends NOTHING to the hand. It only listens.
"""
import argparse
import struct
import sys

from revo2_control.glove_udp import receive_frames


def hexdump(data, width=16):
    lines = []
    for off in range(0, len(data), width):
        chunk = data[off:off + width]
        hexs = " ".join("{:02x}".format(b) for b in chunk)
        ascii_ = "".join(chr(b) if 32 <= b < 127 else "." for b in chunk)
        lines.append("  {:04x}  {:<{w}}  {}".format(off, hexs, ascii_, w=width * 3))
    return "\n".join(lines)


def float_guess(data, fmt="<f", limit=32):
    n = min(limit, len(data) // 4)
    vals = [struct.unpack_from(fmt, data, i * 4)[0] for i in range(n)]
    return ", ".join("{:.3f}".format(v) for v in vals)


def main(argv):
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=5001)
    ap.add_argument("--count", type=int, default=5, help="packets to capture then exit")
    ap.add_argument("--timeout", type=float, default=30.0)
    args = ap.parse_args(argv[1:])

    print("[sniff] listening on {}:{} (timeout {}s) — start mHand Studio broadcast"
          .format(args.host, args.port, args.timeout))
    seen = 0
    try:
        for data in receive_frames(args.host, args.port, timeout=args.timeout):
            seen += 1
            print("\n[packet {}] len={} bytes".format(seen, len(data)))
            print(hexdump(data))
            print("  little-endian float32 guess: {}".format(float_guess(data)))
            if seen >= args.count:
                break
    except OSError as e:
        print("[sniff] socket error / timeout: {}".format(e), file=sys.stderr)
        return 1
    print("\n[sniff] captured {} packet(s). Use lengths+floats to fill FrameSpec.".format(seen))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
