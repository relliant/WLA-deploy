#!/usr/bin/env python3
"""Start the md_wla body controller once (Python >=3.8, stdlib only).

Default: fixed endpoint, no shared session. --session selects legacy bound mode.
--help never opens hardware or executes the native binary. --dry-run verifies
assets and exclusivity, then prints argv without starting a controller. Actual
startup requires an interactive foreground terminal and explicit permission.
"""
import argparse
import fcntl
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

# Sibling tool: the robot side has no package layout, so entries import each other
# by path exactly like run_entry.py does.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from md_wla_addresses import BODY_OBSERVATION_PORT, BODY_TOKEN_PORT, THOR_ADDRESS, ipv4, parse_ipv4

ROOT = Path('/home/unitree/lsy/md_wla_deploy')
# Promoted runtime payloads. They live under ROOT/assets/ (with a promotion.json
# recording provenance and hashes) so that the whole experiments/ directory can be
# deleted at any time without breaking this entry.
# 20261015-r1 adds --body-control-run-id (a receiver may pin the run id the hand
# agent must match) and names the stop cause at shutdown (operator key flags,
# guard fault reason), instead of stopping silently.
# 20261015-r1 adds --body-control-run-id (a receiver may pin the run id the hand
# agent must match) and names the stop cause at shutdown (operator key flags,
# guard fault reason), instead of stopping silently.
# 20261016-r1 adds --wla-initial-observation-wait-s with an unlimited default: the
# receiver waits for its first admitted row until the operator's sender is ready,
# instead of faulting md_wla_initial_observation_wait_timeout after 300 s, and
# names a silent wait on the console every five seconds.
# 20261016-r7 adds the same attribution to the operator start: it prints the
# MotionSwitcher mode it is about to release and the SDK code when that release is
# rejected, so `md_wla_startup_release_mode_failed` no longer looks like a dead key.
# 20261016-r8 makes the token source address configuration (--zmq-host must be an
# explicit IPv4 literal): a wired data path changes one address, not the binary.
# 20261016-r9 restores the SDK's 5 s MotionSwitcher timeout (the shortened 250 ms
# made a real ReleaseMode answer 3104 "call api timeout" -> release_mode_failed)
# and reports a measured-body observation gap with its reason and length.
# 20261016-r10 splits the takeover in two: ] ramps to the default standing pose and
# holds it, [ hands the body to the streamed tokens, and the body-control heartbeat
# only attests "enabled" from that handover on, which is the gate that lets the hand
# agent arm/enable at all.
# 20261016-r11 latches those two keys: sampling them at a 20 ms row window lost
# presses on a jittery link (the console showed nothing and operator_start stayed 0).
# Motors are still authorized only against a CURRENT row.
# 20261019-r13 renews only local precontrol targets with current tickets,
# verifies measured joint convergence, and blends/slew-limits model handover.
# Joint convergence is not proof of balance; qualify under physical support.
BINARY = ROOT / 'assets/native-controller-20261019-r13/g1_deploy_onnx_ref'
DECODER = ROOT / 'assets/decoder-engine-20261012-r1'
MOTIONS = ROOT / 'sonic-controller/reference/example'
# Mutable runtime state (startup lock) lives under ROOT/service/, never under
# experiments/, so deleting run evidence cannot leave a stale lock behind.
LOCK = ROOT / 'service/.md_wla-native-5557.lock'
# Fixed-endpoint mode pins one run id and the hand agent must present the same
# value in its own --run-id. The field pairs them by hand every run, so the shared
# value is the default here and both robot entries use it; --body-control-run-id
# overrides it for a different pairing. Omitting it in the library API
# (native_argv(session, out)) still leaves the id to the controller.
DEFAULT_BODY_CONTROL_RUN_ID = '20261015000000000000000000000000'
# The default asset and an explicitly selected candidate may use different gates.
KEYS = (
    '] requests the default-joint ramp and continuous hold.\n'
    '   r16+ uses independent local standing authority; older receivers need a current row.\n'
    '   [ requests a blended, joint-rate-limited handover after measured joint\n'
    '   position/velocity convergence. Joint convergence is NOT proof of balance.\n'
    '   Model output always requires a current row, and hands enable only\n'
    '   after a completed blend has actually been written. No keys are injected.\n'
    'o/O requests a sticky software stop. s/S is NOT a stop key in this endpoint.\n'
    '   r16+ keeps observations alive after motion faults; Ctrl+C exits the process.\n'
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


def nonnegative_seconds(value):
    if not re.fullmatch('0|[1-9][0-9]{0,7}', value):
        raise argparse.ArgumentTypeError(
            'expected 0 (wait indefinitely) or a decimal number of seconds without a sign')
    return int(value)


def verify_assets():
    verified = {}
    # The v1.0 payload also carries TensorRT engine caches. The vendor binary only
    # reads the ONNX paths given in argv and writes a cache next to them when it can,
    # so a cache is not a startup requirement; the v1.1 payload is installed without
    # one and gains it on the first engine load.
    for path in (BINARY, DECODER / 'model_decoder.onnx',
                 DECODER / 'observation_config.yaml'):
        if path.is_symlink() or not path.is_file():
            raise ValueError('missing or symlinked asset: ' + str(path))
        verified[str(path)] = True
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


def listeners_on(port, proc_net=Path('/proc/net')):
    """Local LISTEN sockets on `port`, from the IPv4 and IPv6 tables alike.

    Only an actual listener conflicts with this process binding the port. Stopping
    a controller leaves its accepted connections behind as TIME_WAIT with the same
    local port, and counting those made a just-stopped controller look occupied for
    about a minute -- which then refused the next start with no listener in sight.
    """
    found = []
    for name in ('tcp', 'tcp6'):
        path = proc_net / name
        if not path.exists():
            continue
        for row in path.read_text().splitlines()[1:]:
            fields = row.split()
            if len(fields) < 4 or ':' not in fields[1]:
                continue
            try:
                local_port = int(fields[1].rsplit(':', 1)[1], 16)
            except ValueError:
                continue
            # Field 3 is the socket state; 0A is LISTEN.
            if local_port == port and fields[3] == '0A':
                found.append((name, row))
    return found


def require_free_endpoint(proc_net=Path('/proc/net'), *, port=5557):
    # Also reject IPv6-only listeners, which need not conflict with an IPv4 bind.
    if listeners_on(port, proc_net):
        raise ValueError(f'robot output port {port} is already occupied')
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        # Match the native ZMQ listener: old TCP connections in TIME_WAIT do not
        # own a listening endpoint. This still rejects an active listener and
        # does not enable SO_REUSEPORT or bypass the inherited controller lock.
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind(('0.0.0.0', port))  # No listen, connect, or published bytes.
        except OSError as error:
            raise ValueError(f'robot output port {port} is unavailable: ' + str(error)) from error


def native_argv(session, out, body_control_run_id=None, initial_observation_wait_s=None,
                thor_address=None):
    """Fixed endpoint is the default; the run id is the hand agent's --run-id.

    The controller publishes this run id in sonic.body_control_status.v1 and every
    Revo2 hand agent compares it with its own --run-id, so an operator may pin it
    here (--body-control-run-id) instead of letting the process generate one that
    changes on every restart.

    The receiver's wait for its FIRST admitted wla_pose row is a separate choice:
    the patched controller defaults to waiting indefinitely, so bring-up order is
    the operator's. An explicit positive value fails the session closed with
    md_wla_initial_observation_wait_timeout instead.

    `thor_address` is the peer this controller subscribes to for body tokens. It is
    configuration, not a constant: a wired link keeps every port and changes only
    the address, and it must stay an explicit IPv4.
    """
    if session is not None and body_control_run_id is not None:
        raise ValueError('--session and --body-control-run-id are mutually exclusive')
    if initial_observation_wait_s is not None and (type(initial_observation_wait_s) is not int
                                                   or initial_observation_wait_s < 0):
        raise ValueError('--initial-observation-wait-s must be a nonnegative integer of seconds')
    if thor_address is None:
        thor_address = THOR_ADDRESS
    thor_address = parse_ipv4(thor_address, '--thor-address')
    argv = [str(BINARY), 'eth1', str(DECODER / 'model_decoder.onnx'), str(MOTIONS),
            '--obs-config', str(DECODER / 'observation_config.yaml'), '--policy-precision', '32',
            '--input-type', 'zmq', '--output-type', 'zmq', '--zmq-host', thor_address,
            '--zmq-port', str(BODY_TOKEN_PORT), '--zmq-topic', 'wla_pose',
            '--zmq-out-port', str(BODY_OBSERVATION_PORT)]
    if session is None:
        argv += ['--wla-fixed-endpoint']
        if body_control_run_id is not None:
            argv += ['--body-control-run-id', body_control_run_id]
    else:
        argv += ['--wla-session', session, '--body-control-run-id', session]
    if initial_observation_wait_s is not None:
        argv += ['--wla-initial-observation-wait-s', str(initial_observation_wait_s)]
    return argv + ['--hand-backend', 'none', '--logs-dir', str(out / 'native-logs')]


native_argv_base = native_argv


def save(path, report):
    path.write_text(json.dumps(report, indent=2) + '\n')


class SessionHooks:
    """Optional operator-session extension of this entry; a no-op by default.

    The body controller entry stays the single source of truth for asset checks,
    the startup lock, endpoint exclusivity, argv and the controller lifecycle. A
    session wrapper (tools/md_wla_robot_session.py) passes hooks to start and stop
    the hand agent around that same controller run instead of duplicating it. A
    hook may add fields to `report`; the controller's own behaviour never depends
    on one existing.
    """
    def before_controller(self, report, out):
        pass

    def after_controller(self, report, out):
        pass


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


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    transport = parser.add_mutually_exclusive_group()
    transport.add_argument('--session', type=session_id,
                           help='legacy bound-session mode only; default requires no shared session')
    transport.add_argument('--fixed-endpoint', action='store_true',
                           help='fixed Thor endpoint without session matching (default)')
    parser.add_argument('--body-control-run-id', type=session_id, default=DEFAULT_BODY_CONTROL_RUN_ID,
                        help='fixed-endpoint only: pin the run id the hand agent must match '
                             '(default: ' + DEFAULT_BODY_CONTROL_RUN_ID + ', so the field pairing '
                             'needs no argument)')
    parser.add_argument('--initial-observation-wait-s', type=nonnegative_seconds,
                        help='WLA only: seconds the receiver may stay armed without one admitted row; '
                             'omit to use the controller default (0 = wait indefinitely)')
    parser.add_argument('--thor-address', type=ipv4,
                        help='explicit IPv4 of the Thor host that publishes body tokens '
                             '(default: ' + THOR_ADDRESS + '; a wired data path changes only this)')
    parser.add_argument('--permit-controller-start', action='store_true',
                        help='explicitly permit one native body-controller process')
    parser.add_argument('--dry-run', action='store_true', help='verify and print argv; never execute')
    return parser


def main(argv=None, *, hooks=None):
    hooks = hooks if hooks is not None else SessionHooks()
    parser = build_parser()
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
        # remains held even if the wrapper fails. Both the state directory and the
        # run directory are created on demand, so the caller may delete all of
        # experiments/ and service/ between runs.
        LOCK.parent.mkdir(parents=True, exist_ok=True)
        with LOCK.open('a') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise ValueError('another native startup owns endpoint 5557') from error
            if out.exists() or out.is_symlink():
                raise ValueError('session already used; preserve its logs and choose a new --session')
            if not args.dry_run:
                out.mkdir(mode=0o700, parents=True)
                created = True
                print('Run evidence: ' + str(out), flush=True)
            report['assets_verified'] = verify_assets()
            report['processes_before'] = controller_processes()
            if report['processes_before']:
                raise ValueError('existing g1_deploy_onnx_ref process(es): ' +
                                 ', '.join(str(p['pid']) for p in report['processes_before']))
            require_free_endpoint()
            report['body_control_run_id'] = args.session or args.body_control_run_id
            report['thor_address'] = parse_ipv4(args.thor_address or THOR_ADDRESS)
            report['argv'] = native_argv(args.session, out, args.body_control_run_id,
                                         args.initial_observation_wait_s, report['thor_address'])
            print(('Verified dry-run argv: ' if args.dry_run else 'Verified argv: ') +
                  shlex.join(report['argv']), flush=True)
            print(KEYS, flush=True)
            if args.dry_run:
                return 0
            hooks.before_controller(report, out)
            save(out / 'request.json', report)
            try:
                return run_controller(report['argv'], out, report, lock.fileno())
            finally:
                hooks.after_controller(report, out)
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
