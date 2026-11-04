#!/usr/bin/env python3
"""Selected-model status, safe stop and explicit recorded-input smoke (no robot).

Examples:
  python scripts/md_wla_thor_ops.py status --root /deployment --bundle /models/A/bundle \
    --output /deployment/experiments/operations
  python scripts/md_wla_thor_ops.py stop --root /deployment --bundle /models/A/bundle \
    --output /deployment/experiments/operations
  python scripts/md_wla_thor_ops.py recorded-smoke --root /deployment \
    --bundle /models/A/bundle --request /deployment/assets/inputs/request.json \
    --output /deployment/experiments/operations

Status proves a loaded interface only. Smoke is recorded inference, never parity
or physical-control acceptance. No systemd installation/control is performed.

--output is explicit and must already exist: this tool never creates a directory
of its own. Every invocation writes one <UTC stamp>-<command>.json there, keeps
it on failure, and refuses to overwrite an existing report, so an operator
decides where evidence accumulates instead of the tool inventing a new
per-run directory under the deployment root.
"""
import argparse
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import select
import signal
import subprocess
import sys
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parent))
from wla_model_selection import DEFAULT_MODEL_URL, load_selection
from launch_thor_model_service import (
    AUTHORIZATION, HOST, PORT, LEGACY_SCHEMA, SCHEMA, open_directory,
    process_identity, publish, read_regular,
)


def prepare_output(path):
    """Accept only an existing, non-symlinked directory owned by this user.

    The operator decides where reports accumulate: this tool never creates the
    directory and never requires the deployment root's experiments/ directory to
    be non-group-writable, so evidence can be written beside other records.
    """
    path = Path(path)
    if not path.is_absolute() or '..' in path.parts:
        raise SystemExit('--output must be an absolute path without traversal')
    if path.is_symlink() or not path.is_dir():
        raise SystemExit('--output must be an existing directory, not a symlink: ' + str(path))
    if os.stat(path).st_uid != os.geteuid():
        raise SystemExit('--output must be owned by this user: ' + str(path))
    return path


def checked_run(root, pointer, selection):
    if (pointer.get('schema') not in (SCHEMA, LEGACY_SCHEMA)
            or pointer.get('bundle_id') != selection.bundle_id
            or pointer.get('training_source') != selection.training_source
            or pointer.get('bundle') != str(selection.bundle_path)
            or pointer.get('selection') != selection.as_record()
            or pointer.get('host') != HOST or type(pointer.get('port')) is not int
            or pointer['port'] != PORT or pointer.get('authorization') != AUTHORIZATION
            or any(pointer['authorization'].get(k) is not v for k, v in AUTHORIZATION.items())
            or pointer.get('strict_numerical_parity_passed') is not False
            or pointer.get('physical_control_ready') is not False):
        raise ValueError('current-run differs from selected model or no-robot scope')
    output = Path(pointer['output'])
    if (not output.is_absolute() or output.parent != root / 'experiments/service'
            or output.name != pointer.get('run_id')
            or pointer.get('identity_path') != str(output / 'launch.json')):
        raise ValueError('current-run output must be under ROOT/experiments/service')
    if json.loads(read_regular(output / 'launch.json')) != pointer:
        raise ValueError('current-run differs from immutable launch record')
    return output


def current_run(root, selection):
    raw = read_regular(root / 'service/current-run.json')
    pointer = json.loads(raw)
    return raw, pointer, checked_run(root, pointer, selection)


def unchanged(root, raw):
    if read_regular(root / 'service/current-run.json') != raw:
        raise RuntimeError('current-run changed during verification; retry')


def process_owns_lock(root, process):
    pid = process.get('pid')
    if type(pid) is not int or pid <= 0:
        raise ValueError('Invalid owned process PID')
    if process_identity(pid) != process:
        raise ValueError('Owned process identity changed; refusing to signal a reused PID')
    directory_fd = open_directory(root / 'service')
    fd = None
    try:
        fd = os.open('launcher.lock', os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory_fd)
        identity = os.fstat(fd)
        owned = False
        for entry in Path('/proc/' + str(pid) + '/fd').iterdir():
            try:
                info = entry.stat()
            except FileNotFoundError:
                continue
            if (info.st_dev, info.st_ino) == (identity.st_dev, identity.st_ino):
                owned = True
                break
        if not owned:
            raise ValueError('Process does not own the recorded launcher lock descriptor')
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        raise ValueError('Process does not hold the service lifetime lock')
    finally:
        if fd is not None:
            os.close(fd)
        os.close(directory_fd)


def listener_owned(pid):
    # Identify the exact loopback TCP LISTEN socket, not merely any TCP socket
    # or another process's receipt at the same URL.
    inodes = set()
    for line in Path('/proc/net/tcp').read_text().splitlines()[1:]:
        fields = line.split()
        if fields[1] == f'0100007F:{PORT:04X}' and fields[3] == '0A':
            inodes.add(fields[9])
    for entry in Path('/proc/' + str(pid) + '/fd').iterdir():
        try:
            target = os.readlink(entry)
        except FileNotFoundError:
            continue
        if target.startswith('socket:[') and target[8:-1] in inodes:
            return True
    return False


def check_ready(state, receipt, selection):
    if (state.get('state') != 'model_loaded' or state.get('model_loaded') is not True
            or state.get('interface_ready') is not True or state.get('stop_requested') is not False
            or state.get('bundle_id') != selection.bundle_id
            or state.get('training_source') != selection.training_source):
        raise ValueError('Selected model interface is not loaded and ready, or is stopping')
    selection.validate_receipt(receipt)
    selection.validate_receipt(state.get('receipt'))


def fetch_receipt():
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(DEFAULT_MODEL_URL + '/receipt', timeout=5) as response:
        return json.load(response)


def status(root, selection):
    raw, pointer, output = current_run(root, selection)
    state = json.loads(read_regular(output / 'state.json'))
    if state.get('run_id') != pointer['run_id'] or state.get('process') != pointer['process']:
        raise ValueError('State differs from this launch')
    # A bound startup listener does not yet answer requests. Report loading or
    # failure immediately instead of waiting for an HTTP timeout to imply it.
    check_ready(state, state.get('receipt'), selection)
    process_owns_lock(root, pointer['process'])
    if not listener_owned(pointer['process']['pid']):
        raise ValueError('Listener does not belong to the selected foreground process')
    receipt = fetch_receipt()
    check_ready(state, receipt, selection)
    # Revalidate after HTTP: process exit/restart invalidates an earlier receipt.
    process_owns_lock(root, pointer['process'])
    final_state = json.loads(read_regular(output / 'state.json'))
    check_ready(final_state, receipt, selection)
    unchanged(root, raw)
    recorded = False
    try:
        smoke = json.loads(read_regular(output / 'recorded-inference.json'))
    except FileNotFoundError:
        pass
    else:
        recorded = (smoke.get('passed') is True and smoke.get('run_id') == pointer['run_id']
                    and smoke.get('selection') == selection.as_record()
                    and smoke.get('robot_command_sockets') == 0
                    and type(smoke.get('robot_command_sockets')) is int
                    and smoke.get('robot_commands_sent') == 0
                    and type(smoke.get('robot_commands_sent')) is int)
    return {'passed': True, 'output': str(output), 'run_id': pointer['run_id'],
            'selection': selection.as_record(), 'state': final_state, 'receipt': receipt,
            'model_loaded': True, 'interface_ready': True,
            'recorded_inference_checked': recorded, 'robot_commands_sent': 0,
            'physical_control_ready': False, 'strict_numerical_parity_passed': False}


def pidfd_open(pid):
    """Use the same Linux pidfd API when Python was built without os.pidfd_open."""
    if hasattr(os, 'pidfd_open'):
        return os.pidfd_open(pid)
    import ctypes
    libc = ctypes.CDLL(None, use_errno=True)
    try:
        function = libc.pidfd_open
    except AttributeError as exc:
        # Older libc/conda builds may omit the wrapper although Linux provides
        # the syscall. Thor aarch64 and local x86_64 share syscall number 434.
        if os.uname().machine not in ('aarch64', 'x86_64'):
            raise RuntimeError('Safe stop requires Linux pidfd_open; no PID fallback') from exc
        syscall = libc.syscall
        syscall.restype = ctypes.c_long
        fd = syscall(ctypes.c_long(434), ctypes.c_int(pid), ctypes.c_uint(0))
    else:
        function.argtypes = [ctypes.c_int, ctypes.c_uint]
        function.restype = ctypes.c_int
        fd = function(pid, 0)
    if fd < 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))
    return fd


def pidfd_send_signal(fd, sig):
    if not hasattr(signal, 'pidfd_send_signal'):
        raise RuntimeError('Safe stop requires Linux pidfd_send_signal; no PID fallback')
    return signal.pidfd_send_signal(fd, sig)


def stop(root, selection, timeout=60):
    """Signal only the exact owned process using a pidfd; never kill by port/PID."""
    raw, pointer, output = current_run(root, selection)
    process = pointer['process']
    pid = process.get('pid')
    if type(pid) is not int or pid <= 0:
        raise ValueError('Invalid owned process PID')
    try:
        pidfd = pidfd_open(pid)
    except ProcessLookupError:
        unchanged(root, raw)
        return {'passed': True, 'stopped': True, 'already_exited': True,
                'output': str(output), 'run_id': pointer['run_id'], 'robot_commands_sent': 0}
    try:
        try:
            process_owns_lock(root, process)
        except (FileNotFoundError, ProcessLookupError):
            # Missing state/lock files are not themselves proof of process death.
            # Confirm exit on the pinned pidfd before treating stop as idempotent.
            probe = select.poll()
            probe.register(pidfd, select.POLLIN)
            if not probe.poll(0):
                raise ValueError('Owned process is live but ownership could not be verified')
            unchanged(root, raw)
            return {'passed': True, 'stopped': True, 'already_exited': True,
                    'output': str(output), 'run_id': pointer['run_id'], 'robot_commands_sent': 0}
        unchanged(root, raw)
        pidfd_send_signal(pidfd, signal.SIGTERM)
        poller = select.poll()
        poller.register(pidfd, select.POLLIN)
        exited = bool(poller.poll(int(timeout * 1000)))
        return {'passed': exited, 'stopped': exited, 'stop_requested': True,
                'output': str(output), 'run_id': pointer['run_id'], 'robot_commands_sent': 0,
                'error': None if exited else 'Graceful stop timed out; no forced kill was sent'}
    finally:
        os.close(pidfd)


def execute(argv, timeout):
    result = subprocess.run(argv, text=True, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, timeout=timeout)
    if result.returncode:
        raise RuntimeError('command failed: ' + result.stderr[-2000:] + result.stdout[-2000:])
    return result.stdout


def recorded_smoke(root, selection, request, output, stamp, bridge_python=None):
    request = Path(request).resolve(strict=True)
    # Recorded inputs are assets, not run evidence: they must survive any
    # deletion of the disposable experiments/ tree.
    if not request.is_relative_to(root / 'assets'):
        raise ValueError('Recorded request must be under ROOT/assets')
    request_bytes = read_regular(request)
    base = json.loads(request_bytes)
    request_sha256 = hashlib.sha256(request_bytes).hexdigest()
    # The original recording may belong to another compatible model. The
    # bridge verifies its sensor/history hash and reconstructs the request for
    # the explicitly selected bundle; do not reintroduce a model allowlist here.
    if type(base) is not dict or re.fullmatch(r'[0-9a-f]{64}', str(base.get('bundle_id'))) is None:
        raise ValueError('Recorded request bundle_id must be a hexadecimal SHA-256')
    initial = status(root, selection)
    python = Path(bridge_python or root / '.venv-md_wla-bridge/bin/python').absolute()
    bridge = Path(__file__).resolve().with_name('md_wla_plan_bridge.py')
    capture = output / f'{stamp}-recorded-input'
    stdout = execute([str(python), '-I', '-B', str(bridge), 'recorded-smoke',
                      '--bundle', str(selection.bundle_path), '--request', str(request),
                      '--output', str(capture)], 120)
    (output / f'{stamp}-recorded-smoke.stdout').write_text(stdout)
    smoke = json.loads(read_regular(capture / 'report.json'))
    if (smoke.get('passed') is not True or smoke.get('model_selection') != selection.as_record()
            or smoke.get('input_sha256') != request_sha256
            or smoke.get('current_robot_observations') is not False
            or type(smoke.get('robot_command_sockets')) is not int or smoke['robot_command_sockets'] != 0
            or type(smoke.get('robot_commands_sent')) is not int or smoke['robot_commands_sent'] != 0
            or smoke.get('serial_ports_opened') is not False
            or smoke.get('physical_control_ready') is not False
            or smoke.get('strict_numerical_parity_passed') is not False
            or type(smoke.get('captured_ticks')) is not int or smoke['captured_ticks'] <= 0):
        raise ValueError('Recorded smoke failed or exceeded its no-actuation scope')
    final = status(root, selection)
    if final['run_id'] != initial['run_id']:
        raise RuntimeError('Service restarted during recorded smoke')
    marker = {'passed': True, 'run_id': initial['run_id'], 'selection': selection.as_record(),
              'request': str(request), 'input_sha256': smoke.get('input_sha256'),
              'report': str(capture / 'report.json'),
              'robot_command_sockets': 0, 'robot_commands_sent': 0,
              'strict_numerical_parity_passed': False, 'physical_control_ready': False}
    fd = open_directory(Path(initial['output']))
    try:
        publish(fd, 'recorded-inference.json', marker, replace=True)
    finally:
        os.close(fd)
    return dict(initial, recorded_inference_checked=True, recorded_smoke=smoke, post_check=final)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('command', choices=('status', 'stop', 'recorded-smoke'))
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--bundle', type=Path, required=True)
    parser.add_argument('--request', type=Path, help='Required for recorded-smoke; no historical default')
    parser.add_argument('--output', type=Path, required=True,
                        help='Existing directory that receives this run\'s report; never created here')
    parser.add_argument('--bridge-python', type=Path)
    parser.add_argument('--timeout', type=float, default=60, help='Graceful stop wait seconds; never force kill')
    args = parser.parse_args(argv)
    if args.command == 'recorded-smoke' and args.request is None:
        parser.error('recorded-smoke requires an explicit --request')
    if not 0 < args.timeout <= 300:
        parser.error('--timeout must be greater than zero and at most 300 seconds')
    root = args.root.absolute()
    output = prepare_output(args.output)
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S.%fZ')
    report_path = output / f'{stamp}-{args.command}.json'
    if report_path.exists() or report_path.is_symlink():
        raise SystemExit('Refusing to overwrite an existing report: ' + str(report_path))
    report = {'command': args.command, 'created_at': datetime.now(timezone.utc).isoformat(),
              'run_stamp': stamp, 'artifact_directory': str(output), 'report_path': str(report_path),
              'passed': False, 'robot_commands_sent': 0,
              'physical_control_ready': False, 'strict_numerical_parity_passed': False}
    try:
        selection = load_selection(args.bundle)
        if args.command == 'status':
            report.update(status(root, selection))
        elif args.command == 'stop':
            report.update(stop(root, selection, args.timeout))
        else:
            report.update(recorded_smoke(root, selection, args.request, output, stamp, args.bridge_python))
    except Exception as exc:
        report.update(passed=False, error=f'{type(exc).__name__}: {exc}')
    # Failures are kept, never rewritten: one report file per invocation.
    report_path.write_text(json.dumps(report, indent=2) + '\n')
    print(json.dumps(report, indent=2))
    return 0 if report['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
