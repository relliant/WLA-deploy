#!/usr/bin/env python3
"""Start the pinned Job61877 r4 body controller once (Python >=3.8, stdlib only).

Default: fixed endpoint, no shared session. --session selects legacy bound mode.
--help never opens hardware or executes the native binary. --dry-run verifies
assets and exclusivity, then prints argv without starting a controller. Actual
startup requires an interactive foreground terminal and explicit permission.
"""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import signal
import socket
import subprocess
import sys
import uuid
from datetime import datetime, timezone

ROOT = Path('/home/unitree/lsy/md_wla_deploy')
BINARY = ROOT / 'experiments/job61877-native-fullbuild-20261013-r4/sonic-controller/target/release/g1_deploy_onnx_ref'
DECODER = ROOT / 'experiments/job61877-decoder-engine-20261012-r1'
MOTIONS = ROOT / 'sonic-controller/reference/example'
HASHES = {
    BINARY: '950be992fb3dcf9e8a2c37139daaf22b8d770cd678f0220cfa84a5129c0d8db8',
    DECODER / 'model_decoder.onnx': 'c7241a123eaa36b5d64bad19540efde93cac1ad443bd4572fd12ca99898118ed',
    DECODER / 'policy_model_decoder.trt': '5fc2faa0a6fc5996e4b75c2aef1d6925e2c8ee6bb2bea3e3b4591ea8922433ff',
    DECODER / 'observation_config.yaml': '466d05947c78af6c76388adfb86e3a2a77b2a1d921a64883ed3d085ebf58de1b',
}
# Checked against the generated r3 zmq_endpoint_interface.hpp, not legacy help.
KEYS = (
    '] requests takeover only after valid rows arrive; no keys are injected.\n'
    'o/O requests a sticky software stop. s/S is NOT a stop key in this endpoint.\n'
    'Enter and p/n/r/q/e/i (either case) fault this WLA session; no reset/rearm.\n'
    'Ctrl+C requests process stop; software stops are NOT a physical emergency stop.\n'
    'BrainCo hands remain external: --hand-backend none disables native hand output.'
)


def session_id(value):
    if not re.fullmatch('[0-9a-f]{32}', value):
        raise argparse.ArgumentTypeError(
            'session must be exactly 32 lowercase hex characters; pass --session "$SESSION", '
            'not --session "SESSION=..."')
    return value


def verify_assets():
    verified = {}
    for path, expected in HASHES.items():
        if path.is_symlink() or not path.is_file():
            raise ValueError('missing or symlinked asset: ' + str(path))
        digest = hashlib.sha256()
        with path.open('rb') as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b''):
                digest.update(block)
        verified[str(path)] = digest.hexdigest()
        if verified[str(path)] != expected:
            raise ValueError('SHA256 mismatch: ' + str(path))
    if not os.access(BINARY, os.X_OK):
        raise ValueError('controller is not executable: ' + str(BINARY))
    if not MOTIONS.is_dir() or not any(path.is_file() for path in MOTIONS.rglob('*.csv')):
        raise ValueError('reference motions directory is missing or has no CSV files')
    return verified


def controller_processes(proc_root=Path('/proc')):
    matches = []
    for proc in proc_root.iterdir():
        if not proc.name.isdecimal():
            continue
        try:
            argv = (proc / 'cmdline').read_bytes().rstrip(b'\0').split(b'\0')
        except (FileNotFoundError, ProcessLookupError):
            continue  # Process exited during the snapshot; permission errors fail closed.
        if argv and argv[0].rsplit(b'/', 1)[-1] == b'g1_deploy_onnx_ref':
            matches.append({'pid': int(proc.name), 'argv': [os.fsdecode(a) for a in argv]})
    return matches


def require_free_endpoint(proc_net=Path('/proc/net')):
    # Also reject IPv6-only listeners, which need not conflict with an IPv4 bind.
    for name in ('tcp', 'tcp6'):
        path = proc_net / name
        if name == 'tcp6' and not path.exists():
            continue
        for row in path.read_text().splitlines()[1:]:
            if int(row.split()[1].rsplit(':', 1)[1], 16) == 5557:
                raise ValueError('robot output port 5557 is already occupied')
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        try:
            probe.bind(('0.0.0.0', 5557))  # No listen, connect, or published bytes.
        except OSError as error:
            raise ValueError('robot output port 5557 is unavailable: ' + str(error)) from error


def native_argv(session, out):
    argv = [str(BINARY), 'eth1', str(DECODER / 'model_decoder.onnx'), str(MOTIONS),
            '--obs-config', str(DECODER / 'observation_config.yaml'), '--policy-precision', '32',
            '--input-type', 'zmq', '--output-type', 'zmq', '--zmq-host', '192.168.103.188',
            '--zmq-port', '5556', '--zmq-topic', 'wla_pose', '--zmq-out-port', '5557']
    argv += (['--wla-fixed-endpoint'] if session is None else
             ['--wla-session', session, '--body-control-run-id', session])
    return argv + ['--hand-backend', 'none', '--logs-dir', str(out / 'native-logs')]


def save(path, report):
    path.write_text(json.dumps(report, indent=2) + '\n')


def run_controller(argv, out, report, lock_fd):
    child = None
    # Both processes stay in the terminal foreground group. Native receives the
    # terminal's SIGINT directly; a caught (not ignored) handler resets on exec.
    previous = signal.signal(signal.SIGINT, lambda signum, frame: None)
    try:
        with (out / 'controller.log').open('xb') as log:
            child = subprocess.Popen(argv, cwd=str(out), stdin=None, stdout=subprocess.PIPE,
                                     stderr=subprocess.STDOUT, bufsize=0, pass_fds=(lock_fd,))
            report.update(controller_started=True, pid=child.pid)
            save(out / 'process.json', report)
            for data in iter(lambda: child.stdout.read(65536), b''):
                log.write(data)
                log.flush()
                sys.stdout.buffer.write(data)
                sys.stdout.buffer.flush()
            report['returncode'] = child.wait()
            return report['returncode'] if report['returncode'] >= 0 else 128 - report['returncode']
    finally:
        if child is not None:
            report['controller_still_alive'] = child.poll() is None
            if child.stdout is not None:
                child.stdout.close()
        signal.signal(signal.SIGINT, previous)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    transport = parser.add_mutually_exclusive_group()
    transport.add_argument('--session', type=session_id,
                           help='legacy bound-session mode only; default requires no shared session')
    transport.add_argument('--fixed-endpoint', action='store_true',
                           help='fixed Thor endpoint without session matching (default)')
    parser.add_argument('--permit-controller-start', action='store_true',
                        help='explicitly permit one native body-controller process')
    parser.add_argument('--dry-run', action='store_true', help='verify and print argv; never execute')
    args = parser.parse_args(argv)
    if not args.dry_run:
        if not args.permit_controller_start:
            parser.error('actual startup requires --permit-controller-start')
        if not sys.stdin.isatty() or os.tcgetpgrp(sys.stdin.fileno()) != os.getpgrp():
            parser.error('actual startup requires an interactive foreground stdin TTY')
    run_id = args.session or uuid.uuid4().hex
    out = ROOT / 'experiments' / (('native-session-' if args.session else 'native-fixed-') + run_id)
    report = dict(session=args.session, local_run_id=run_id,
                  action_session_matching=args.session is not None,
                  output=str(out), controller_started=False,
                  injected_keyboard_bytes=0, physical_stop_verified=False,
                  started_at=datetime.now(timezone.utc).isoformat())
    created = False
    try:
        # Persistent file; never unlink it. Inherited by the child, so the lock
        # remains held even if the wrapper fails. mkdir separately forbids reuse.
        with (ROOT / 'experiments/.job61877-native-5557.lock').open('a') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise ValueError('another native startup owns endpoint 5557') from error
            if out.exists() or out.is_symlink():
                raise ValueError('session already used; preserve its logs and choose a new --session')
            if not args.dry_run:
                out.mkdir(mode=0o700)
                created = True
                print('Run evidence: ' + str(out), flush=True)
            report['hashes'] = verify_assets()
            report['processes_before'] = controller_processes()
            if report['processes_before']:
                raise ValueError('existing g1_deploy_onnx_ref process(es): ' +
                                 ', '.join(str(p['pid']) for p in report['processes_before']))
            require_free_endpoint()
            report['argv'] = native_argv(args.session, out)
            print(('Verified dry-run argv: ' if args.dry_run else 'Verified argv: ') +
                  shlex.join(report['argv']), flush=True)
            print(KEYS, flush=True)
            if args.dry_run:
                return 0
            save(out / 'request.json', report)
            return run_controller(report['argv'], out, report, lock.fileno())
    except (OSError, ValueError) as error:
        report['error'] = str(error)
        print('Startup failed: ' + str(error), file=sys.stderr)
        if report.get('controller_still_alive'):
            print('Controller may still be running; inspect PID ' + str(report['pid']), file=sys.stderr)
        return 1
    finally:
        if created:
            report['finished_at'] = datetime.now(timezone.utc).isoformat()
            save(out / 'result.json', report)


if __name__ == '__main__':
    raise SystemExit(main())
