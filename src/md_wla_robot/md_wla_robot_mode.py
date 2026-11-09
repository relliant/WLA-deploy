#!/usr/bin/env python3
"""Read-only robot motion-mode query for the WLA takeover gate.

The body controller's operator start (`]`) first releases the robot's current
MotionSwitcher mode. When that release fails, the session ends with
`md_wla_startup_release_mode_failed` and nothing moves: from the operator's seat
it looks like the key did nothing. This entry answers the only question that
distinguishes the cases -- is a mode actually active right now? -- before the key
is pressed, and it is deliberately read-only: it never calls ReleaseMode, never
writes a motor command, never touches a serial device and never starts anything.

`CheckMode()` returning an empty name means the release step has nothing to do
and the gate should pass. A non-empty name means some other owner currently holds
the motion service; releasing it is the controller's job, and if that owner keeps
re-grabbing it the release fails.
"""
from __future__ import annotations

import argparse
from pathlib import Path
import json
import os
import subprocess
import sys

from md_wla_common.md_wla_site import ROOT

DEFAULT_INTERFACE = 'eth1'
MOTION_SWITCHER_TIMEOUT_S = 5.0
# The body controller publishes BODY diagnostic state on this port. The existing
# hand venv interpreter is used because it has the required zmq+msgpack packages.
WORKSPACE = ROOT
HAND_PYTHON = Path(os.environ.get(
    'MD_WLA_G1_HAND_PYTHON',
    str((WORKSPACE / '.venv-md-wla-g1-hand/bin/python')
        if (WORKSPACE / '.venv-md-wla-g1-hand/bin/python').is_file()
        else WORKSPACE / 'runtime/hand/venv/bin/python'))).expanduser().resolve()
BODY_HEARTBEAT_ENDPOINT = 'tcp://127.0.0.1:5557'
BODY_HEARTBEAT_TOPIC = 'sonic_body_control'
BODY_HEARTBEAT_TIMEOUT_S = 3.0

# Read-only BODY diagnostic: disarmed -> (]) armed while standing -> ([) enabled
# once streamed body tokens are being applied. It does not authorize hand control.
HEARTBEAT_PROBE = r'''
import json, time, zmq, msgpack
context = zmq.Context()
socket = context.socket(zmq.SUB)
socket.setsockopt(zmq.LINGER, 0)
socket.setsockopt(zmq.SUBSCRIBE, probe_topic)
socket.connect(probe_endpoint)
deadline = time.monotonic() + probe_timeout
payload = None
while time.monotonic() < deadline:
    if not socket.poll(200, zmq.POLLIN):
        continue
    payload = socket.recv()
    break
socket.close()
context.term()
if payload is None:
    print(json.dumps({"seen": False}))
else:
    value = msgpack.unpackb(payload[len(probe_topic):], raw=False)
    value["seen"] = True
    print(json.dumps(value))
'''


def body_heartbeat_argv(endpoint=BODY_HEARTBEAT_ENDPOINT, topic=BODY_HEARTBEAT_TOPIC,
                        timeout_s=BODY_HEARTBEAT_TIMEOUT_S, python=HAND_PYTHON):
    program = ('probe_endpoint = ' + repr(endpoint) + '\n'
               'probe_topic = ' + repr(topic.encode()) + '\n'
               'probe_timeout = ' + repr(float(timeout_s)) + '\n' + HEARTBEAT_PROBE)
    return [str(python), '-I', '-B', '-c', program]


def body_heartbeat(*, runner=subprocess.run, **kwargs):
    """Return the decoded body-control heartbeat, or None when none arrived."""
    argv = body_heartbeat_argv(**kwargs)
    try:
        result = runner(argv, capture_output=True, text=True, timeout=kwargs.get('timeout_s', BODY_HEARTBEAT_TIMEOUT_S) + 15.0)
    except (OSError, subprocess.SubprocessError):
        return None
    for line in reversed((result.stdout or '').splitlines()):
        line = line.strip()
        if line.startswith('{') and line.endswith('}'):
            try:
                value = json.loads(line)
            except ValueError:
                continue
            if isinstance(value, dict) and value.get('seen'):
                return value
    return None


def check_mode(interface=DEFAULT_INTERFACE):
    """Return the robot's own (code, form, name) for its current motion mode."""
    from unitree_sdk2py.core.channel import ChannelFactoryInitialize
    from unitree_sdk2py.comm.motion_switcher.motion_switcher_client import MotionSwitcherClient

    ChannelFactoryInitialize(0, interface)
    client = MotionSwitcherClient()
    client.SetTimeout(MOTION_SWITCHER_TIMEOUT_S)
    client.Init()
    code, mode = client.CheckMode()
    if not isinstance(mode, dict):
        return code, '', ''
    return code, str(mode.get('form', '')), str(mode.get('name', ''))


def report_body_heartbeat(*, timeout_s=BODY_HEARTBEAT_TIMEOUT_S, heartbeat=body_heartbeat):
    """Print read-only BODY controller diagnostic state; never fail on it."""
    value = heartbeat(timeout_s=timeout_s)
    if value is None:
        print('body control heartbeat: none within ' + str(timeout_s) + ' s '
              '(controller not running or not streaming)')
        return None
    keys = [key for key in ('state', 'run_id', 'estop', 'fault', 'lease_ms', 'source')
            if key in value]
    if keys:
        print('body control heartbeat: ' + ' '.join(str(key) + '=' + str(value[key])
                                                    for key in keys))
    else:
        print('body control heartbeat: ' + json.dumps(value, sort_keys=True))
    return value


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter,
                                     allow_abbrev=False)
    parser.add_argument('--no-body-heartbeat', action='store_true',
                        help='skip the read-only body-control heartbeat query')
    parser.add_argument('--body-heartbeat-timeout-s', type=float, default=BODY_HEARTBEAT_TIMEOUT_S)
    parser.add_argument('--interface', default=DEFAULT_INTERFACE,
                        help='robot DDS interface the controller also uses (default: ' +
                             DEFAULT_INTERFACE + ')')
    args = parser.parse_args(argv)
    if not args.no_body_heartbeat:
        report_body_heartbeat(timeout_s=args.body_heartbeat_timeout_s)
    try:
        code, form, name = check_mode(args.interface)
    except Exception as error:
        print('mode query failed: ' + type(error).__name__ + ': ' + str(error), file=sys.stderr)
        return 2
    print('CheckMode code=' + str(code) + ' form=' + (form or '<empty>') +
          ' name=' + (name or '<empty>'))
    if code != 0:
        print('the motion service rejected the query; releasing a mode would likely fail too',
              file=sys.stderr)
        return 1
    if name:
        print('a motion mode is active: the controller must release it before motors can be '
              'enabled; if another client keeps re-grabbing it, expect '
              'md_wla_startup_release_mode_failed', file=sys.stderr)
        return 1
    print('no motion mode is active; the operator start (`]`) has nothing to release')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
