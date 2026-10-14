#!/usr/bin/env bash
# G1 Job61877 software stop REQUEST. This is NOT a hardware emergency stop.
# Offline preview: bash estop.sh --dry-run
# Read-only check: bash estop.sh --check (SSH, no signal syscall)
# Request stop:    bash estop.sh
# Scope: the single unitree-owned, hash-pinned SONIC body controller only.
# BrainCo hands, command publishers, supervisors and Thor model are NOT stopped.
# Never run unattended as a safety interlock. See docs/job61877_software_stop.md.
set -euo pipefail

usage() {
    cat <<'USAGE'
用法：bash estop.sh [--dry-run | --check] [--wired]
  无参数       立即通过 SSH 请求身体控制器停止，无二次确认。
  --wired      使用 unitree@192.168.123.164（默认 Wi-Fi：192.168.103.74）。
  --dry-run    仅本地显示目标和行为；不连接、不发送信号。
  --check      通过 SSH 只读检查当前进程身份/处理器/pidfd；不发送任何信号。
  --help       显示帮助。

这是身体软件停止请求，不是硬件急停，也不覆盖 BrainCo 双手。
紧急情况优先执行现场硬件急停流程；阻尼可能失去站立支撑。
只对唯一、归属和运行中二进制 SHA-256 均匹配、已安装 SIGTERM
处理器的 SONIC 进程发送一次 SIGTERM。不强杀、不重启、不发送零动作。
退出码：0=帮助/预览或 --check 只读检查通过（并非停止/控制权确认）；
        3=身体进程已退出但整体/物理停止未验证；
        其他非零=检查/请求失败或完成情况不确定。
--check 不验证信号实际投递权限、内核信号 syscall 或阻尼/双手停止行为。
永远不报告“整机急停成功”。
USAGE
}

host=unitree@192.168.103.74
dry_run=0
mode=stop
for arg in "$@"; do
    case "$arg" in
        --dry-run) dry_run=1 ;;
        --check) mode=check ;;
        --wired) host=unitree@192.168.123.164 ;;
        -h|--help) usage; exit 0 ;;
        *) printf '未知参数：%s\n' "$arg" >&2; usage >&2; exit 2 ;;
    esac
done
if (( dry_run )) && [[ "$mode" == check ]]; then
    printf '%s\n' '--check 与 --dry-run 不可同时使用。' >&2
    exit 2
fi

printf '%s\n' \
    '警告：仅针对身体软件停止入口；BrainCo 双手不会被此脚本停止。' \
    '硬件急停优先。阻尼不保证站立，进程退出不等于物理停止。' >&2
if [[ "$mode" == check ]]; then
    printf '目标：%s；CHECK：只读检查，不发送任何信号；SSH 总时限约 15 秒。\n' "$host"
else
    printf '目标：%s；SIGTERM；最多观察退出 3 秒；SSH 总时限约 15 秒。\n' "$host"
fi
if (( dry_run )); then
    printf '%s\n' 'DRY RUN：未连接机器人，未发送任何信号。'
    exit 0
fi
for tool in ssh timeout; do
    command -v "$tool" >/dev/null || { printf '缺少命令：%s\n' "$tool" >&2; exit 2; }
done

# Timeouts apply ONLY to this SSH client and its remote inspection helper.
# They never force-kill the native controller. No tty/password prompt/retry.
rc=0
timeout --signal=TERM --kill-after=1s 15s ssh \
    -F "$HOME/.ssh/config" -i "$HOME/.ssh/id_ed25519" \
    -o "UserKnownHostsFile=$HOME/.ssh/known_hosts" \
    -o BatchMode=yes -o StrictHostKeyChecking=yes \
    -o ConnectTimeout=3 -o ConnectionAttempts=1 \
    -o ServerAliveInterval=2 -o ServerAliveCountMax=1 \
    -o ControlMaster=no -o ControlPath=none -o ClearAllForwardings=yes \
    -T "$host" "/usr/bin/timeout --signal=TERM --kill-after=1s 10s /usr/bin/python3 -I -B - $mode" <<'PY_REMOTE' || rc=$?
import ctypes
import hashlib
import json
import os
import platform
import pwd
import select
import signal
import sys
from pathlib import Path

EXE = '/home/unitree/lsy/md_wla_deploy/sonic-controller/target/release/g1_deploy_onnx_ref'
SHA256 = '9142430b8cb0fc5d5a6394d7c49af2fc0d6a6cc29a54de7265f89097121f1bf2'
PROC = Path('/proc')


def report(status, **fields):
    fields.update(status=status, physical_stop_verified=False, brainco_hands_stopped=False)
    print(json.dumps(fields, ensure_ascii=False), flush=True)


def require_syscall_abi():
    # Ubuntu 20.04 Python 3.8 lacks the Python pidfd wrappers. These syscall
    # numbers are shared by Linux aarch64 and x86_64 (64-bit only).
    if platform.machine() not in ('aarch64', 'x86_64') or ctypes.sizeof(ctypes.c_void_p) != 8:
        raise RuntimeError('unsupported pidfd ABI; refusing numeric-PID fallback')


def signal_api():
    # Inspection only: do NOT use signal 0 to probe permissions in --check.
    # API presence cannot prove kernel/seccomp/LSM permission to deliver SIGTERM.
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
    # /proc stat comm may contain spaces and parentheses; field 22 is starttime.
    return (PROC / str(pid) / 'stat').read_text().rsplit(')', 1)[1].split()[19]


def target_path(pid):
    value = os.readlink(str(PROC / str(pid) / 'exe'))
    # Hash the running inode even if deployment replaced/unlinked the pathname.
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
            # Unreadable executable links are outside this user's scope.
            # Thus uniqueness here is NOT proof of exclusive robot control.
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
    with (PROC / str(pid) / 'exe').open('rb') as stream:
        inode = os.fstat(stream.fileno())
        digest = hashlib.sha256()
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    if digest.hexdigest() != SHA256:
        raise RuntimeError('running executable SHA-256 mismatch')
    after = (PROC / str(pid) / 'exe').stat()
    if (start_time(pid) != expected_start or target_path(pid) != EXE
            or (inode.st_dev, inode.st_ino) != (after.st_dev, after.st_ino)):
        raise RuntimeError('process changed during verification')
    verify_status(pid, uid)  # Recheck handler/UID after hashing, not just before.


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
        # Hashing may take time; do not act if another matching process appeared.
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
                   executable_sha256=SHA256, pidfd_open_verified=True,
                   sigterm_api=api, no_signal_sent=True,
                   signal_delivery_verified=False, control_ownership_verified=False,
                   supervisor_restart_inhibited=False)
            return 0  # Compatibility/identity snapshot ONLY, never stop evidence.
        send_term(fd)
        report('sigterm_sent', pid=pid, start_time=before, executable_sha256=SHA256)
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
PY_REMOTE

if [[ "$mode" == check ]]; then
    if (( rc == 0 )); then
        printf '%s\n' '只读检查通过；未发送信号。这不是控制权、信号投递或身体/双手停止验收。' >&2
    else
        printf '只读检查失败或结果不确定（退出码 %s）；未请求发送信号，不能据此继续动作。\n' "$rc" >&2
        # Stop-only exit codes are unexpected for a read-only helper.
        if (( rc == 3 || rc == 5 || rc == 6 )); then rc=7; fi
    fi
    exit "$rc"
fi
if (( rc == 3 )); then
    printf '%s\n' '身体进程已退出；双手、执行器停止和后续自动重启情况仍需现场确认。' >&2
else
    printf '停止请求失败或完成情况不确定（退出码 %s）。不要等待本脚本代替硬件急停。\n' "$rc" >&2
fi
# Unexpected remote exit 0 is NOT evidence of a successful stop.
if (( rc == 0 )); then rc=7; fi
exit "$rc"
