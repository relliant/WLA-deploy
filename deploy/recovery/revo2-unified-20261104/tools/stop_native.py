#!/usr/bin/env python3
"""Stop exactly one md_wla body controller by executable path, or check identity.

This is the promoted, persistent copy of the entry that stage_md_wla_native_remote.py
used to generate next to each candidate directory. The process-matching body is
identical; only the executable path moved from a baked-in constant to the required
--binary argument, so the entry no longer has to live in a throwaway experiment
directory and can be reproduced from this repository.

Usage:
  python3 stop_native.py check --binary /path/to/g1_deploy_onnx_ref
  python3 stop_native.py stop  --binary /path/to/g1_deploy_onnx_ref

'check' is a read-only identity snapshot and never stop evidence. 'stop' sends one
SIGTERM to the single matching process through a pidfd and never escalates, chases
a replacement or kills by numeric PID. Exit 3 is deliberately nonzero: physical
stopping and BrainCo hands are NOT verified by this tool. It is not an emergency stop.
"""
import argparse
import ctypes
import json
import os
import platform
import pwd
import select
import signal
import sys
from pathlib import Path

EXE = None  # set from --binary before any process lookup; never guessed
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


def parse_args(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=('check', 'stop'),
                        help='read-only identity check, or one SIGTERM request')
    parser.add_argument('--binary', required=True, type=Path,
                        help='absolute path of the controller executable to match; never guessed')
    args = parser.parse_args(argv)
    if not args.binary.is_absolute():
        parser.error('--binary must be an absolute path')
    if args.binary.is_symlink() or not args.binary.is_file():
        parser.error('--binary must be an existing regular file, not a symlink')
    return args


if __name__ == '__main__':
    try:
        args = parse_args(sys.argv[1:])
        EXE = str(args.binary)
        result = main(check_only=args.mode == 'check')
    except Exception as exc:
        report('request_failed_or_completion_unknown', error=str(exc))
        result = 7
    sys.exit(result)
