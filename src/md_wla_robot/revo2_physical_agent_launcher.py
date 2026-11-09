#!/usr/bin/env python3
"""Launch the source-neutral Revo2 executor; never select an upstream controller.

The independent hand-source relay publishes on the local command endpoint.
This owner keeps stdin open, sends an explicit shutdown on SIGTERM/SIGINT, and
holds the hand lifetime lock through child shutdown. No body heartbeat is read.
Use one persistent system OR user service; an explicit session child is also
supported for maintenance, but cannot run alongside another device owner.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import fcntl
import os
from pathlib import Path
import signal
import stat
import subprocess
import sys
import time
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent))
from md_wla_common.md_wla_addresses import HAND_COMMAND_PORT, endpoint, with_port
from md_wla_common.md_wla_site import ROOT, settings

WORKSPACE = str(ROOT)
HAND_ROOT = WORKSPACE + "/runtime/hand"
VENV_PYTHON = str(Path(os.environ.get(
    'MD_WLA_G1_HAND_PYTHON',
    str(ROOT / '.venv-md-wla-g1-hand/bin/python')
    if (ROOT / '.venv-md-wla-g1-hand/bin/python').is_file()
    else HAND_ROOT + "/venv/bin/python")).expanduser().resolve())
CHECKOUT = HAND_ROOT + "/revo2-sonic-integration"
RUN_ROOT = HAND_ROOT + "/runs"
COMMAND_ENDPOINT = with_port('127.0.0.1', HAND_COMMAND_PORT)
LOCK_PATH = ROOT / 'service/.revo2-physical-agent.lock'
# SDK close alone settles for one second. This does not extend the motion lease.
SHUTDOWN_TIMEOUT_MS = 5000
SERIAL_BY_PATH = "/dev/serial/by-path"
LEFT_ADAPTER_ID_PATH = "platform-3610000.xhci-usb-0:2.3.1:1.0"
RIGHT_ADAPTER_ID_PATH = "platform-3610000.xhci-usb-0:2.3.3:1.0"
ADAPTER_VID = "1a86"
ADAPTER_PID = "55d3"

# Import only the deployed candidate, never an older installed wheel. The
# capability check fails before main/preflight can open a device on old runtimes.
BOOTSTRAP = (
    "import importlib,pathlib,sys;"
    "root=pathlib.Path(sys.argv.pop(1)).resolve(strict=True);"
    "source=(root/'src').resolve(strict=True);"
    "expected=(source/'revo2_control'/'sonic_physical_agent.py').resolve(strict=True);"
    "sys.path.insert(0,str(source));"
    "module=importlib.import_module('revo2_control.sonic_physical_agent');"
    "actual=pathlib.Path(module.__file__).resolve(strict=True);"
    "actual==expected or sys.exit('physical agent module source mismatch');"
    "getattr(module,'UNIFIED_EXECUTOR_VERSION',None)==1 or "
    "sys.exit('unified Revo2 runtime required; tools-only sync is insufficient');"
    "sys.exit(module.main())"
)


def command_endpoint(value):
    host, port = endpoint(value, '--command-endpoint')
    if host != '127.0.0.1' or port != HAND_COMMAND_PORT:
        raise ValueError('executor command endpoint must be ' + COMMAND_ENDPOINT)
    return with_port(host, port)


@contextmanager
def hand_lock(path=LOCK_PATH):
    """An advisory lifetime lock shared by system, user and child launchers.

    Never unlink it: replacing the inode would admit another owner. The runtime
    still checks actual tty owners, including processes not using this launcher.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(path), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_mode & 0o022 or info.st_nlink != 1):
            raise ValueError('unsafe hand lock file: ' + str(path))
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise ValueError('another hand executor owns ' + str(path)) from error
        yield fd
    finally:
        # Children inherit this same open description. Do not explicitly unlock
        # it while an unexpectedly orphaned agent/worker may still hold it.
        os.close(fd)


def build_argv(*, run_id=None, stamp=None, command_endpoint_value=COMMAND_ENDPOINT):
    """One executor configuration; run identity is independent of the body."""
    command = command_endpoint(command_endpoint_value)
    stamp = stamp or (time.strftime('%Y%m%dT%H%M%SZ') + '-' + uuid.uuid4().hex[:12])
    run_dir = os.path.join(RUN_ROOT, 'physical-service-' + stamp)
    argv = [
        VENV_PYTHON, '-I', '-B', '-c', BOOTSTRAP, CHECKOUT,
        '--run-id', run_id or ('physical-service-' + stamp),
        '--run-dir', run_dir,
        '--command-schema', 'revo2.command.v3',
        '--actuated-sides', 'left', 'right',
        '--command-endpoint', command,
        '--expected-command-lease-ms', '200',
        '--ready-timeout-ms', '20000',
        '--shutdown-timeout-ms', str(SHUTDOWN_TIMEOUT_MS),
        '--feedback-bind-endpoint', 'tcp://0.0.0.0:5561',
        '--tactile-wal-dir', os.path.join(run_dir, 'tactile'),
        '--tactile-pub-bind', 'tcp://*:5562',
        '--left-port', SERIAL_BY_PATH + '/' + LEFT_ADAPTER_ID_PATH,
        '--left-adapter-id-path', LEFT_ADAPTER_ID_PATH,
        '--left-adapter-vid', ADAPTER_VID,
        '--left-adapter-pid', ADAPTER_PID,
        '--left-hand-serial', 'BCXTL1357J2500013',
        '--left-hand-hardware-type', 'Revo2Touch',
        '--left-baudrate', '460800',
        '--left-slave-id', '126',
        '--left-tactile-kind', 'auto',
        '--right-port', SERIAL_BY_PATH + '/' + RIGHT_ADAPTER_ID_PATH,
        '--right-adapter-id-path', RIGHT_ADAPTER_ID_PATH,
        '--right-adapter-vid', ADAPTER_VID,
        '--right-adapter-pid', ADAPTER_PID,
        '--right-hand-serial', 'BCXTR1357J2500010',
        '--right-hand-hardware-type', 'Revo2Touch',
        '--right-baudrate', '460800',
        '--right-slave-id', '127',
        '--right-tactile-kind', 'auto',
        '--move-duration-ms', '50',
        '--permit-actuation', '--owner-stdin',
    ]
    site = settings()
    for side in ('left', 'right'):
        for field in ('port', 'adapter-id-path', 'adapter-vid', 'adapter-pid',
                      'hand-serial', 'hand-hardware-type', 'baudrate', 'slave-id', 'tactile-kind'):
            key = side + '_' + field.replace('-', '_')
            if key in site:
                argv[argv.index('--' + side + '-' + field) + 1] = str(site[key])
    return argv


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--command-endpoint', default=COMMAND_ENDPOINT)
    parser.add_argument('--print-argv', action='store_true',
                        help='print the compiled argv without locks, imports or device access')
    args = parser.parse_args(argv)
    try:
        argv_out = build_argv(command_endpoint_value=args.command_endpoint)
        if args.print_argv:
            print(' '.join(argv_out))
            return 0
        with hand_lock() as lock_fd:
            proc = subprocess.Popen(argv_out, stdin=subprocess.PIPE, pass_fds=(lock_fd,))
            closed = False

            def shutdown(signum, frame):
                nonlocal closed
                if not closed:
                    closed = True
                    try:
                        proc.stdin.write(b'shutdown\n')
                        proc.stdin.flush()
                        proc.stdin.close()
                    except (OSError, ValueError):
                        pass

            previous = {sig: signal.signal(sig, shutdown) for sig in (signal.SIGTERM, signal.SIGINT)}
            try:
                return proc.wait()
            finally:
                for sig, handler in previous.items():
                    signal.signal(sig, handler)
                if proc.stdin is not None:
                    proc.stdin.close()
    except (ValueError, OSError) as error:
        parser.exit(1, 'launcher refused: ' + str(error) + '\n')


if __name__ == '__main__':
    sys.exit(main())
