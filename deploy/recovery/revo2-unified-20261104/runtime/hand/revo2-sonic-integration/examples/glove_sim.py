"""Simulated Virdyn/mHand glove: broadcast UDP packets our teleop loop consumes.

Generates a smooth open<->close finger motion (per-finger phase-shifted sine),
turns each finger's bend angle into a parent(identity)/child(rotation-about-X)
quaternion pair, lays them into a packet with encode_quaternion_frame using a
chosen FrameSpec, and sends it over UDP at a fixed rate.

This lets us exercise the ENTIRE teleop pipeline (UDP -> parse -> quat -> bend ->
position -> hand) end-to-end without the physical glove. Pair it with
teleop_run.py (--dry-run to just print, or --drive --legacy-drive to move the hand).

    # default: 12 bones (6 parent + 6 child), sends to 127.0.0.1:5001 at 50 Hz
    python examples/glove_sim.py --host 127.0.0.1 --port 5001 --rate 50 --seconds 10

Sends NOTHING to the hand itself — it only emits UDP. (teleop_run.py decides
whether to move the hand.)
"""
import argparse
import math
import socket
import sys
import time

from revo2_control.glove_udp import FrameSpec, encode_quaternion_frame

NUM_FINGERS = 6


def rot_x(angle):
    h = angle / 2.0
    return (math.cos(h), math.sin(h), 0.0, 0.0)


def make_frame_quats(t, max_bend=math.pi / 2):
    """12 bones: [6 parents (identity), 6 children (bent)]. Pairs are (i, i+6)."""
    ident = (1.0, 0.0, 0.0, 0.0)
    quats = [ident] * NUM_FINGERS
    for f in range(NUM_FINGERS):
        # phase-shift each finger so they ripple open/closed
        phase = t * 2.0 * math.pi * 0.5 + f * (math.pi / 6)
        frac = (1.0 - math.cos(phase)) / 2.0   # 0..1
        quats.append(rot_x(frac * max_bend))
    return quats


def main(argv):
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1", help="target IP (Orin) to send to")
    ap.add_argument("--port", type=int, default=5001)
    ap.add_argument("--rate", type=float, default=50.0, help="frames per second")
    ap.add_argument("--seconds", type=float, default=10.0)
    args = ap.parse_args(argv[1:])

    # Simulator's own format. Must match the FrameSpec teleop_run.py uses.
    spec = FrameSpec(num_bones=12, quat_offset=0, bone_stride=16,
                     float_fmt="<f", quat_order="wxyz")

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    period = 1.0 / args.rate
    n = 0
    t0 = time.monotonic()
    print("[sim] sending simulated glove frames to {}:{} at {} Hz for {}s"
          .format(args.host, args.port, args.rate, args.seconds))
    try:
        while True:
            t = time.monotonic() - t0
            if t >= args.seconds:
                break
            quats = make_frame_quats(t)
            payload = encode_quaternion_frame(quats, spec)
            sock.sendto(payload, (args.host, args.port))
            n += 1
            time.sleep(period)
    except KeyboardInterrupt:
        pass
    finally:
        sock.close()
    print("[sim] sent {} frames.".format(n))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
