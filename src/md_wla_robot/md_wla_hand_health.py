#!/usr/bin/env python3
"""Read-only, bounded health probe for the running unified hand executor.

No command socket or SDK is imported. Fresh disarmed measurements are healthy;
feedback.valid describes actuation, not whether the serial measurement exists.
"""
from __future__ import annotations

import argparse
import json
import math
import time

CAPABILITIES = {'direct_enable': True, 'source_diagnostic_only': True,
                'body_control_interlock': False}
MAX_AGE_NS = 100_000_000


def feedback_identity(packet):
    if not isinstance(packet, dict) or packet.get('schema') != 'revo2.feedback.v3':
        raise ValueError('expected unified revo2.feedback.v3')
    caps = packet.get('capabilities')
    if (not isinstance(caps, dict)
            or any(not isinstance(key, str) or not key or type(value) is not bool
                   for key, value in caps.items())
            or any(caps.get(key) is not value for key, value in CAPABILITIES.items())):
        raise ValueError('running agent lacks unified executor capabilities')
    boot, seq, now = (packet.get(key) for key in ('agent_boot_id', 'feedback_seq', 'agent_monotonic_ns'))
    if not isinstance(boot, str) or not boot or type(seq) is not int or seq < 0:
        raise ValueError('invalid feedback identity')
    if type(now) is not int or now <= 0:
        raise ValueError('invalid feedback clock')
    if packet.get('global_fault') != '':
        raise ValueError('hand executor reports a global fault')
    hands = packet.get('hands')
    if (packet.get('actuated_sides') != ['left', 'right']
            or not isinstance(hands, dict) or set(hands) != {'left', 'right'}):
        raise ValueError('expected both physical hands')
    measured = []
    for side in ('left', 'right'):
        hand = hands[side]
        if not isinstance(hand, dict):
            raise ValueError('invalid ' + side + ' feedback')
        stamp = hand.get('measured_agent_monotonic_ns')
        if type(stamp) is not int or stamp <= 0 or not 0 <= now - stamp < MAX_AGE_NS:
            raise ValueError(side + ' measurement is stale')
        if hand.get('fault') != '' or hand.get('state') in ('fault', 'unavailable', 'stale'):
            raise ValueError(side + ' is unavailable or faulted')
        values = hand.get('position_norm')
        if (not isinstance(values, (tuple, list)) or len(values) != 6
                or any(type(v) not in (int, float) or not math.isfinite(v) or not 0 <= v <= 1
                       for v in values)):
            raise ValueError(side + ' positions are invalid')
        measured.append(stamp)
    return boot, seq, now, tuple(measured)


class HealthWindow:
    def __init__(self):
        self.previous = None
        self.received_ns = None

    def observe(self, packet, received_ns):
        try:
            identity = feedback_identity(packet)
        except ValueError:
            self.previous = self.received_ns = None
            raise
        previous, arrived = self.previous, self.received_ns
        self.previous, self.received_ns = identity, received_ns
        return bool(previous is not None and identity[0] == previous[0]
                    and identity[1] > previous[1] and identity[2] > previous[2]
                    and all(a > b for a, b in zip(identity[3], previous[3]))
                    and 0 < received_ns - arrived < 200_000_000)


def probe(timeout_s):
    import msgpack
    import zmq

    window = HealthWindow()
    context = zmq.Context()
    socket = context.socket(zmq.SUB)
    detail = 'no fresh unified hand feedback'
    try:
        socket.setsockopt(zmq.LINGER, 0)
        socket.setsockopt(zmq.CONFLATE, 1)
        socket.setsockopt(zmq.SUBSCRIBE, b'')
        socket.connect('tcp://127.0.0.1:5561')
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            if not socket.poll(min(100, max(1, int((deadline - time.monotonic()) * 1000)))):
                continue
            try:
                packet = msgpack.unpackb(socket.recv(), raw=False)
                if window.observe(packet, time.monotonic_ns()):
                    return True, 'fresh measurements from unified agent ' + packet['agent_boot_id']
            except (ValueError, TypeError, msgpack.UnpackException) as error:
                window.previous = window.received_ns = None
                detail = str(error)
        return False, detail
    finally:
        socket.close()
        context.term()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--timeout-s', type=float, default=5.0)
    args = parser.parse_args(argv)
    if not math.isfinite(args.timeout_s) or args.timeout_s <= 0:
        parser.error('--timeout-s must be positive and finite')
    try:
        ok, detail = probe(args.timeout_s)
    except (ImportError, OSError, RuntimeError) as error:
        ok, detail = False, str(error)
    print(json.dumps({'healthy': ok, 'detail': detail}))
    return 0 if ok else 1


if __name__ == '__main__':
    raise SystemExit(main())
