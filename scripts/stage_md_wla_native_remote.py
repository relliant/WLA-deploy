#!/usr/bin/env python3
"""Inspect a full native build without constructing the controller; pin its stop entry."""
from __future__ import annotations
import argparse
import base64
import json
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]

# SHA-free stop entry installed beside each candidate. It matches the controller
# by executable path, UID, start time and SIGTERM handler only; no hash is bound.
STOP_ENTRY = r'''
import ctypes
import json
import os
import platform
import pwd
import select
import signal
import sys
from pathlib import Path

EXE = '__BINARY__'
PROC = Path('/proc')


def report(status, **fields):
    fields.update(status=status, physical_stop_verified=False, brainco_hands_stopped=False)
    print(json.dumps(fields, ensure_ascii=False), flush=True)


def require_syscall_abi():
    if platform.machine() not in ('aarch64', 'x86_64') or ctypes.sizeof(ctypes.c_void_p) != 8:
        raise RuntimeError('unsupported pidfd ABI; refusing numeric-PID fallback')


def signal_api():
    if callable(getattr(signal, 'pidfd_send_signal', None)):
        return 'python_pidfd_send_signal'
    require_syscall_abi()
    if not hasattr(ctypes.CDLL(None, use_errno=True), 'syscall'):
        raise RuntimeError('libc syscall unavailable')
    return 'libc_syscall_424_unprobed'


def syscall(number, *args):
    require_syscall_abi()
    libc = ctypes.CDLL(None, use_errno=True)
    libc.syscall.restype = ctypes.c_long
    result = libc.syscall(ctypes.c_long(number), *args)
    if result == -1:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))
    return result


def open_pidfd(pid):
    if hasattr(os, 'pidfd_open'):
        return os.pidfd_open(pid, 0)
    return syscall(434, ctypes.c_int(pid), ctypes.c_uint(0))


def send_term(fd):
    if hasattr(signal, 'pidfd_send_signal'):
        signal.pidfd_send_signal(fd, signal.SIGTERM, None, 0)
    else:
        syscall(424, ctypes.c_int(fd), ctypes.c_int(signal.SIGTERM),
                ctypes.c_void_p(), ctypes.c_uint(0))


def status_fields(pid):
    return dict(line.split(':', 1) for line in (PROC / str(pid) / 'status').read_text().splitlines())


def start_time(pid):
    return (PROC / str(pid) / 'stat').read_text().rsplit(')', 1)[1].split()[19]


def target_path(pid):
    value = os.readlink(str(PROC / str(pid) / 'exe'))
    return value[:-10] if value.endswith(' (deleted)') else value


def discover(uid):
    matches = []
    for entry in PROC.iterdir():
        if not entry.name.isdigit():
            continue
        matched_path = False
        try:
            if target_path(entry.name) != EXE:
                continue
            matched_path = True
            fields = status_fields(entry.name)
            if any(int(value) != uid for value in fields['Uid'].split()):
                raise RuntimeError('controller UID mismatch: ' + entry.name)
            matches.append(int(entry.name))
        except (FileNotFoundError, ProcessLookupError):
            continue  # Process exited during discovery; not a successful stop.
        except PermissionError:
            if matched_path:
                raise RuntimeError('matched controller status unreadable: ' + entry.name)
            continue
    return sorted(matches)


def verify_status(pid, uid):
    fields = status_fields(pid)
    if any(int(value) != uid for value in fields['Uid'].split()):
        raise RuntimeError('process UID changed')
    term_bit = 1 << (signal.SIGTERM - 1)
    if not int(fields['SigCgt'], 16) & term_bit:
        raise RuntimeError('SIGTERM handler not installed; refusing default termination')
    if (int(fields['SigIgn'], 16) | int(fields['SigBlk'], 16)) & term_bit:
        raise RuntimeError('SIGTERM is ignored or blocked')


def verify(pid, uid, expected_start):
    if start_time(pid) != expected_start or target_path(pid) != EXE:
        raise RuntimeError('process identity changed')
    verify_status(pid, uid)
    # Re-read after validation to guard against replacement during the check.
    if start_time(pid) != expected_start or target_path(pid) != EXE:
        raise RuntimeError('process changed during verification')
    verify_status(pid, uid)


def main(check_only=False):
    uid = pwd.getpwnam('unitree').pw_uid
    if os.geteuid() != uid:
        raise RuntimeError('must connect as unitree; no sudo escalation')
    matches = discover(uid)
    if len(matches) != 1:
        report('target_not_unique_or_absent', matching_pids=matches)
        return 4
    pid = matches[0]
    before = start_time(pid)
    fd = open_pidfd(pid)  # Pin identity before validation; never use os.kill(pid).
    try:
        verify(pid, uid, before)
        api = signal_api()
        current = discover(uid)
        if current != [pid]:
            report('target_set_changed_before_request', matching_pids=current)
            return 4
        poller = select.poll()
        poller.register(fd, select.POLLIN)
        if poller.poll(0):
            report('target_exited_before_request', pid=pid)
            return 4
        if check_only:
            report('read_only_check_passed', pid=pid, uid=uid, start_time=before,
                   pidfd_open_verified=True, sigterm_api=api, no_signal_sent=True,
                   signal_delivery_verified=False, control_ownership_verified=False,
                   supervisor_restart_inhibited=False)
            return 0  # Compatibility/identity snapshot ONLY, never stop evidence.
        send_term(fd)
        report('sigterm_sent', pid=pid, start_time=before)
        events = poller.poll(3000)
        if not events or not events[0][1] & select.POLLIN:
            report('exit_unconfirmed_no_escalation', pid=pid)
            return 5
        remaining = discover(uid)
        report('body_process_exited', pid=pid, matching_pids_after=remaining,
               supervisor_restart_inhibited=False)
        if remaining:
            return 6  # Possible replacement/restart: never chase or kill it.
        return 3  # Deliberately nonzero: hands and physical stopping unverified.
    finally:
        os.close(fd)


if __name__ == '__main__':
    try:
        if sys.argv[1:] not in (['stop'], ['check']):
            raise RuntimeError('explicit remote mode must be stop or check')
        result = main(check_only=sys.argv[1] == 'check')
    except Exception as exc:
        report('request_failed_or_completion_unknown', error=str(exc))
        result = 7
    sys.exit(result)
'''

REMOTE = r'''
import datetime, json, pathlib, subprocess, sys
out = pathlib.Path(PAYLOAD['binary']).parents[3]
report_path = out / 'deployment-receipt.json'
stop_path = out / 'stop-native.py'
if report_path.exists() or stop_path.exists():
    raise RuntimeError('Deployment evidence already exists; refusing overwrite')
stop_path.write_text(PAYLOAD['stop'])
# argv has exactly one argument; main returns before installing signals,
# creating G1Deploy or initializing any communication/backend.
p = subprocess.run([PAYLOAD['binary'], '--md_wla-build-info'],
                   capture_output=True, text=True, timeout=10)
(out / 'build-info.stdout').write_text(p.stdout)
(out / 'build-info.stderr').write_text(p.stderr)
info = json.loads(p.stdout) if p.returncode == 0 else None
info_ok = (info is not None and info.get('schema') == 'md_wla.native_build_info.v1'
           and info.get('topic') == 'wla_pose' and info.get('body_token_dimensions') == 64
           and info.get('controller_constructed') is False
           and info.get('hardware_io') is False and info.get('planner_required') is False
           and info.get('encoder_required') is False
           and info.get('fixed_endpoint_supported') is True)
check = subprocess.run(['/usr/bin/python3', '-I', '-B', str(stop_path), 'check'],
                       capture_output=True, text=True, timeout=10)
(out / 'stop-check.stdout').write_text(check.stdout)
(out / 'stop-check.stderr').write_text(check.stderr)
check_record = json.loads(check.stdout) if check.stdout.strip() else None
# Absence is expected. It is NOT a passed live stop qualification.
absent = (check.returncode == 4 and check_record is not None
          and check_record.get('status') == 'target_not_unique_or_absent'
          and check_record.get('matching_pids') == [])
report = {
    'schema': 'md_wla.native_candidate_deployment.v1',
    'created_at': datetime.datetime.now(datetime.timezone.utc).isoformat(),
    'binary': PAYLOAD['binary'],
    'files_deployed': True, 'full_controller_built': True,
    'build_info_returncode': p.returncode, 'build_info': info,
    'build_info_passed': info_ok,
    'stop_entry': str(stop_path),
    'stop_check_returncode': check.returncode, 'stop_check_result': check_record,
    'candidate_process_absent': absent,
    'controller_constructed': False, 'controller_started': False,
    'robot_commands_sent': 0, 'physical_stop_verified': False,
    'physical_control_ready': False,
    'activation_blockers': [
        'on-site explicit startup authorization and first-token handover not physically qualified',
        'live source timestamps and physical hand calibration unresolved',
        'physical body/hand stop acceptance pending',
    ],
}
report['deployment_passed'] = info_ok and absent
report_path.write_text(json.dumps(report, indent=2) + '\n')
print(json.dumps(report))
sys.exit(0 if report['deployment_passed'] else 1)
'''


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--candidate', type=Path, required=True)
    args = parser.parse_args()
    out = args.candidate.resolve()
    if out.parent != ROOT / 'experiments' or not re.fullmatch(r'md_wla-native-[a-zA-Z0-9-]+', out.name):
        parser.error('candidate must be a direct experiments/md_wla-native-* directory')
    if not (out / 'robot-build-receipt.json').is_file():
        parser.error('candidate requires a completed full robot build receipt')
    if (out / 'robot-deployment-receipt.json').exists():
        parser.error('stage evidence already exists; refusing overwrite')
    receipt = json.loads((out / 'robot-build-receipt.json').read_text())
    if not receipt.get('passed') or not receipt.get('controller_built'):
        parser.error('candidate requires a passed full robot build receipt')
    binary = receipt['binary']
    stop = STOP_ENTRY.replace('__BINARY__', binary)
    compile(stop, 'stop-native.py', 'exec')
    (out / 'stop-native.py').write_text(stop + '\n')
    compile(REMOTE, 'stage_remote.py', 'exec')
    payload = {'binary': binary, 'stop': stop + '\n'}
    encoded = base64.b64encode(json.dumps(payload).encode()).decode()
    program = 'import base64,json\nPAYLOAD=json.loads(base64.b64decode(' + repr(encoded) + '))\n' + REMOTE
    argv = ['ssh', '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=yes',
            '-o', 'ConnectTimeout=8', '-o', 'ConnectionAttempts=1',
            '-J', 'mondo-thor', 'unitree@192.168.103.74', '/usr/bin/python3 -I -B -']
    p = subprocess.run(argv, input=program, capture_output=True, text=True, timeout=45)
    (out / 'stage.stdout').write_text(p.stdout)
    (out / 'stage.stderr').write_text(p.stderr)
    print(p.stdout, end='')
    print(p.stderr, end='', file=sys.stderr)
    if p.stdout.strip():
        result = json.loads(p.stdout)
        (out / 'robot-deployment-receipt.json').write_text(json.dumps(result, indent=2) + '\n')
    sys.exit(p.returncode)


if __name__ == '__main__':
    sys.exit(main())
