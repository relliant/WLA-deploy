#!/usr/bin/env python3
"""Robot-side WLA session (Python >= 3.8, stdlib only).

Reuse the persistent, source-neutral hand executor by default. This session owns
only its policy source relay, which stops on exit without closing the executor's
USB ports. Explicit ``--hand-mode agent`` owns a temporary executor for maintenance;
``none`` remains a deprecated alias for reuse, while ``disabled`` is body-only.
Body startup locks, motor permissions and controller lifecycle remain in the
existing controller entry. No systemd unit is started, stopped or modified here.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shlex
import signal
import subprocess
import sys
import threading
import time

# Sibling tools: robot-side entries import each other by path, like run_entry.py.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import md_wla_robot.md_wla_robot_start as entry
from md_wla_common.md_wla_addresses import HAND_COMMAND_PORT, HAND_FEEDBACK_PORT, THOR_ADDRESS, ipv4, parse_ipv4, with_port
from md_wla_common.md_wla_site import ROOT, hand_python, settings, tool_path

HAND_PYTHON = hand_python(ROOT)
HAND_LAUNCHER = tool_path('revo2_physical_agent_launcher.py', 'g1')
HAND_UNIT = 'revo2-physical-agent.service'
HAND_SOURCE = tool_path('md_wla_hand_source.py', 'g1')
HAND_HEALTH = tool_path('md_wla_hand_health.py', 'g1')
CONTROLLER_ENTRY = tool_path('md_wla_robot_start.py', 'g1')
SOURCE_READY_MARKERS = ('HAND_SOURCE_READY:',)
CAMERA_PORT = 5555
CAMERA_SERVICE = 'composed_camera_server.service'
# This run id belongs only to the body controller, never to the hand executor.
DEFAULT_BODY_CONTROL_RUN_ID = entry.DEFAULT_BODY_CONTROL_RUN_ID
READY_MARKERS = ('revo2.physical_agent_ready.v3', 'physical_agent_ready')
ERROR_MARKERS = ('revo2.physical_agent_error.v1', 'physical_agent_error')
# The agent keeps publishing after a per-hand serial fault (motor_control_continues),
# so the run dies later at the observation lease without saying why. Surface these
# lines in the session terminal at the moment they arrive.
DEGRADED_MARKERS = ('revo2.physical_agent_status.v1',)
DEGRADED_STATE = '"state":"degraded"'
MAX_STATUS_EVENTS = 20
DEFAULT_HAND_READY_TIMEOUT_S = 90.0
DEFAULT_HAND_STOP_TIMEOUT_S = 30.0
HAND_CONNECT_ATTEMPTS = 3
HAND_CONNECT_RETRY_DELAY_S = 3.0
DEFAULT_CAMERA_FRAMES_TIMEOUT_S = 10.0

# Runs under the hand venv (pyzmq is there; the robot system python has no zmq).
# Raw-byte key checks are enough: this only has to answer "is a frame arriving, and
# does it carry the identity metadata the observation binding needs".
FRAMES_PROBE = r'''
import json, time, zmq
context = zmq.Context()
socket = context.socket(zmq.SUB)
socket.setsockopt(zmq.LINGER, 0)
socket.setsockopt(zmq.SUBSCRIBE, b"")
socket.connect("tcp://127.0.0.1:" + str(sys_argv_port))
deadline = time.monotonic() + sys_argv_timeout
frames = 0
metadata = False
try:
    while time.monotonic() < deadline:
        if not socket.poll(500, zmq.POLLIN):
            continue
        raw = socket.recv()
        frames += 1
        if b"frame_metadata" in raw and b"host_boot_id" in raw and b"stream_id" in raw:
            metadata = True
            break
finally:
    socket.close()
    context.term()
print(json.dumps({"frames": frames, "metadata": metadata}))
'''

CAMERA_COMMANDS = ('sudo systemctl reset-failed ' + CAMERA_SERVICE + '\n'
                   'sudo systemctl start ' + CAMERA_SERVICE + '\n'
                   'ss -ltn | grep ' + str(CAMERA_PORT))


def camera_listening(proc_net=Path('/proc/net')):
    """True when something holds a LISTEN socket on the camera port."""
    return bool(entry.listeners_on(CAMERA_PORT, proc_net))


def frames_probe_argv(port=CAMERA_PORT, timeout_s=DEFAULT_CAMERA_FRAMES_TIMEOUT_S):
    """argv for the frame/metadata probe, run with the hand venv interpreter."""
    program = ('sys_argv_port = ' + repr(int(port)) + '\n'
               'sys_argv_timeout = ' + repr(float(timeout_s)) + '\n' + FRAMES_PROBE)
    return [str(HAND_PYTHON), '-I', '-B', '-c', program]


def camera_frames(port=CAMERA_PORT, timeout_s=DEFAULT_CAMERA_FRAMES_TIMEOUT_S):
    """Return (frames_seen, has_metadata, error).

    A probe that cannot run at all (missing interpreter, import error, crash) is
    reported as an error instead of as a silent camera: the first version of this
    check blamed the camera for its own crash, which cost a field round.
    """
    try:
        result = subprocess.run(frames_probe_argv(port, timeout_s), capture_output=True,
                                text=True, timeout=timeout_s + 15.0)
    except (OSError, subprocess.SubprocessError) as error:
        return 0, False, ('camera probe could not run: ' + type(error).__name__ + ': '
                          + str(error))
    for line in reversed(result.stdout.splitlines()):
        line = line.strip()
        if line.startswith('{') and line.endswith('}'):
            try:
                value = json.loads(line)
            except ValueError:
                continue
            if isinstance(value, dict) and 'frames' in value:
                return int(value.get('frames', 0)), bool(value.get('metadata', False)), None
    lines = [line for line in (result.stderr or result.stdout).strip().splitlines() if line]
    detail = lines[-1] if lines else 'no output'
    return 0, False, ('camera probe failed (rc=' + str(result.returncode) + '): ' + detail)


def camera_check(port=CAMERA_PORT, *, frames_timeout_s=DEFAULT_CAMERA_FRAMES_TIMEOUT_S,
                 probe_frames=True, proc_net=Path('/proc/net'), frames_reader=camera_frames):
    """(ok, detail). A listening port alone is not enough: it must carry frames."""
    if not camera_listening(proc_net):
        return False, ('no camera listener on port ' + str(port) + '\n' + CAMERA_COMMANDS)
    if not probe_frames:
        return True, 'camera is listening on port ' + str(port) + ' (frames not probed)'
    frames, metadata, error = frames_reader(port, frames_timeout_s)
    if error:
        return False, ('camera holds port ' + str(port) + ' but the frame probe itself failed: '
                       + error + '\nthe publisher may be fine; fix the probe/interpreter first')
    if frames <= 0:
        return False, ('camera holds port ' + str(port) + ' but published no frame within '
                       + str(frames_timeout_s) + ' s\n' + CAMERA_COMMANDS)
    if not metadata:
        return False, ('camera frames carry no frame_metadata.ego_view identity '
                       '(host_boot_id/stream_id); restart the publisher\n' + CAMERA_COMMANDS)
    return True, str(frames) + ' camera frame(s) with identity metadata'


def unit_is_active(unit=HAND_UNIT, runner=subprocess.run):
    """Check both systemd managers before starting another serial owner."""
    for manager in (('systemctl',), ('systemctl', '--user')):
        try:
            result = runner(manager + ('is-active', unit), capture_output=True, text=True,
                            timeout=10.0)
        except (OSError, subprocess.SubprocessError):
            continue
        if result.returncode == 0 and (result.stdout or '').strip() == 'active':
            return True
    return False


def hand_agent_argv():
    """Exactly the same source-neutral entry as the persistent service."""
    return [str(HAND_PYTHON), '-I', '-B', str(HAND_LAUNCHER)]


def hand_source_argv(thor_address):
    host = parse_ipv4(thor_address, '--thor-address')
    return [str(HAND_PYTHON), '-I', '-B', str(HAND_SOURCE),
            '--source', 'policy', '--input-endpoint', with_port(host, HAND_COMMAND_PORT)]


def hand_service_health(timeout_s):
    """Probe fresh feedback and running executor capability, not systemd state."""
    argv = [str(HAND_PYTHON), '-I', '-B', str(HAND_HEALTH), '--timeout-s', str(timeout_s)]
    try:
        result = subprocess.run(argv, capture_output=True, text=True, timeout=timeout_s + 5)
    except (OSError, subprocess.SubprocessError) as error:
        return False, 'hand health probe failed: ' + str(error)
    detail = (result.stdout or result.stderr).strip()
    return result.returncode == 0, detail or 'hand health probe returned no detail'


class HandAgent:
    """The launcher as this session's child: tee its output, ready, stop cleanly."""
    def __init__(self, argv, log_path):
        self.ready_markers = READY_MARKERS
        self.argv = list(argv)
        self.log_path = Path(log_path)
        self.process = None
        self.ready = threading.Event()
        self.ready_line = None
        self.error_line = None
        self.status_events = []
        self._log = None
        self._reader = None

    def start(self):
        self._log = self.log_path.open('ab')
        self.process = subprocess.Popen(self.argv, stdin=subprocess.PIPE,
                                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                        bufsize=0, start_new_session=True)
        self._reader = threading.Thread(target=self._pump, name='hand-agent-log', daemon=True)
        self._reader.start()
        return self

    def _pump(self):
        carry = b''
        for block in iter(lambda: self.process.stdout.read(4096), b''):
            if self._log is not None:
                self._log.write(block)
                self._log.flush()
            sys.stdout.buffer.write(block)
            sys.stdout.buffer.flush()
            carry += block
            while b'\n' in carry:
                line, carry = carry.split(b'\n', 1)
                text = line.decode('utf-8', 'replace').strip()
                if not text:
                    continue
                if self.ready_line is None and any(m in text for m in self.ready_markers):
                    self.ready_line = text
                    self.ready.set()
                if self.error_line is None and any(m in text for m in ERROR_MARKERS):
                    self.error_line = text
                    self._note_status('error: ' + text)
                elif any(m in text for m in DEGRADED_MARKERS) and DEGRADED_STATE in text:
                    self._note_status('degraded: ' + text)
        try:
            self._log.flush()
        except (OSError, ValueError):
            pass

    def _note_status(self, text):
        """Echo one agent health line and keep it for the run's evidence."""
        self.status_events.append(text)
        del self.status_events[:-MAX_STATUS_EVENTS]
        print('[session] hand agent: ' + text, flush=True)

    def wait_ready(self, timeout_s, *, port=HAND_FEEDBACK_PORT):
        """Ready only when the agent itself says both hands are ready.

        The feedback port opens before the hand workers connect, so a listening
        port is not readiness: on 2026-10-16 an agent whose right hand then failed
        with an SDK timeout had already opened it, and the session went on to start
        the controller against dead hands. The agent's own readiness line is the
        gate; its error line or an early exit ends the wait immediately.
        """
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            if self.ready.wait(0.5):
                return True, 'agent reported readiness: ' + (self.ready_line or '')
            if self.error_line:
                return False, 'agent reported a fault: ' + self.error_line
            if self.process.poll() is not None:
                return False, ('hand agent exited early with code '
                               + str(self.process.returncode) + '; see ' + str(self.log_path))
        detail = 'hand agent not ready within ' + str(timeout_s) + ' s'
        if entry.listeners_on(port):
            detail += (' (its feedback port is listening, so the hand workers most likely never '
                       'connected)')
        return False, detail + '; see ' + str(self.log_path)

    def stop(self, timeout_s=DEFAULT_HAND_STOP_TIMEOUT_S, sleep=time.sleep):
        """SIGTERM the launcher (it closes the agent's stdin), then SIGKILL."""
        if self.process is None:
            self._close()
            return 'already_exited'
        already_exited = self.process.poll() is not None
        if not already_exited:
            try:
                self.process.terminate()
            except ProcessLookupError:
                pass
            except OSError:
                return 'terminate_failed'
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            if self.process.poll() is not None and not self._group_running():
                self._close()
                return 'already_exited' if already_exited else 'stopped_by_sigterm'
            sleep(0.2)
        try:
            # Only this launcher's new process group: do not leave an agent or
            # serial worker behind when the owner cannot complete shutdown.
            os.killpg(self.process.pid, signal.SIGKILL)
            self.process.wait(timeout=10.0)
            # An exited launcher does not prove its serial-owning children
            # exited. A process in uninterruptible USB I/O may survive SIGKILL
            # until the kernel call returns; never report it as cleaned up.
            deadline = time.monotonic() + 2.0
            while self._group_running() and time.monotonic() < deadline:
                sleep(0.05)
            outcome = 'cleanup_unconfirmed' if self._group_running() else 'killed_after_timeout'
        except ProcessLookupError:
            outcome = 'cleanup_unconfirmed' if self._group_running() else 'already_exited'
        except (OSError, subprocess.SubprocessError):
            outcome = 'kill_failed'
        self._close()
        return outcome

    def _group_running(self, proc_root=Path('/proc')):
        """Only this launcher's new session/group; zombies own no serial fd."""
        for path in proc_root.iterdir():
            if not path.name.isdigit():
                continue
            try:
                fields = (path / 'stat').read_text().rsplit(')', 1)[1].split()
                state, group, sid = fields[0], int(fields[2]), int(fields[3])
            except (OSError, ValueError, IndexError):
                continue
            if group == sid == self.process.pid and state not in ('Z', 'X'):
                return True
        return False

    def _close(self):
        try:
            if self.process is not None and self.process.stdin is not None:
                self.process.stdin.close()
        except (OSError, ValueError):
            pass
        if self._reader is not None:
            self._reader.join(timeout=2.0)
        try:
            if self._log is not None:
                self._log.close()
        except (OSError, ValueError):
            pass


class SessionHooks(entry.SessionHooks):
    """Start the hand agent before the controller and stop it afterwards."""
    def __init__(self, *, argv, ready_timeout_s, stop_timeout_s):
        self.argv = list(argv)
        self.ready_timeout_s = ready_timeout_s
        self.stop_timeout_s = stop_timeout_s
        self.agent = None

    def before_controller(self, report, out):
        attempts = []
        report['hand_agent_attempts'] = attempts
        for attempt in range(1, HAND_CONNECT_ATTEMPTS + 1):
            name = 'hand-agent.log' if attempt == 1 else 'hand-agent-attempt-%d.log' % attempt
            log_path = Path(out) / name
            agent = HandAgent(self.argv, log_path).start()
            self.agent = agent
            report.update(hand_agent_started=True, hand_agent_argv=self.argv,
                          hand_agent_pid=agent.process.pid, serial_ports_opened=True,
                          services_changed=False, hand_agent_log=str(log_path))
            ready, detail = agent.wait_ready(self.ready_timeout_s)
            report['hand_agent_ready'] = bool(ready)
            report['hand_agent_ready_detail'] = detail
            record = dict(attempt=attempt, ready=bool(ready), detail=detail, log=str(log_path))
            attempts.append(record)
            print(('hand agent ready: ' if ready else 'hand agent NOT ready: ') + detail, flush=True)
            if ready:
                return
            record['stop'] = agent.stop(self.stop_timeout_s)
            # Only the observed transient initial register-read timeout gets a
            # fresh process. Identity mismatches, busy ports and other faults
            # never get retried or bypassed. The controller is still unstarted.
            retryable = ('connect_or_identity_failed' in detail
                         and 'read_holding_registers(address: 901, count: 1)' in detail
                         and 'failed after' in detail)
            if (not retryable or attempt == HAND_CONNECT_ATTEMPTS
                    or record['stop'] not in ('already_exited', 'stopped_by_sigterm', 'killed_after_timeout')):
                break
            print('hand startup register read timed out; previous agent stopped; '
                  'retrying in %g s (%d/%d)' % (HAND_CONNECT_RETRY_DELAY_S, attempt + 1,
                                              HAND_CONNECT_ATTEMPTS), flush=True)
            time.sleep(HAND_CONNECT_RETRY_DELAY_S)
        raise ValueError('hand agent did not become ready; not starting the controller')

    def after_controller(self, report, out):
        if self.agent is None:
            return
        outcome = self.agent.stop(self.stop_timeout_s)
        report['hand_agent_stop'] = outcome
        report['hand_agent_returncode'] = self.agent.process.returncode
        events = list(getattr(self.agent, 'status_events', []) or [])
        if events:
            report['hand_agent_status_events'] = events
            print('hand agent reported ' + str(len(events))
                  + ' health event(s); see hand-agent.log', flush=True)
        print('hand agent stop: ' + outcome, flush=True)


class SourceSessionHooks(SessionHooks):
    """Own the selected input, not the persistent executor or its serial ports."""
    def __init__(self, *, source_argv, reuse, **kwargs):
        super().__init__(**kwargs)
        self.source_argv = list(source_argv)
        self.reuse = reuse
        self.source = None

    def before_controller(self, report, out):
        try:
            if self.reuse:
                report.update(hand_agent_started=False, serial_ports_opened=False,
                              services_changed=False, hand_agent_reused=True)
            else:
                super().before_controller(report, out)
            ok, detail = hand_service_health(self.ready_timeout_s)
            report.update(hand_service_healthy=ok, hand_service_health=detail)
            if not ok:
                raise ValueError('unified hand service is not healthy: ' + detail)
            self.source = HandAgent(self.source_argv, Path(out) / 'hand-source.log')
            self.source.ready_markers = SOURCE_READY_MARKERS
            self.source.start()
            ok, detail = self.source.wait_ready(self.ready_timeout_s)
            report.update(hand_source_started=True, hand_source_argv=self.source_argv,
                          hand_source_pid=self.source.process.pid, hand_source_ready=ok)
            if not ok:
                raise ValueError('hand source relay not ready: ' + detail)
        except BaseException:
            # The controller entry calls before_controller outside its run/finally.
            self.after_controller(report, out)
            raise

    def after_controller(self, report, out):
        try:
            if self.source is not None:
                report['hand_source_stop'] = self.source.stop(self.stop_timeout_s)
                self.source = None
        finally:
            if not self.reuse:
                super().after_controller(report, out)


INTERPRETER_CHECK = ('import sys; import zmq, msgpack; print(sys.prefix)')


def hand_interpreter_imports(python=None, runner=subprocess.run):
    """(ok, detail): the selected interpreter must carry zmq and msgpack itself.

    Every hand probe runs with -I, so a base interpreter that merely happens to be
    found first cannot borrow another environment's packages. Naming the path and
    prefix here keeps that failure from resurfacing as a camera or hand-service
    fault several checks later.
    """
    python = HAND_PYTHON if python is None else Path(python)
    argv = [str(python), '-I', '-B', '-c', INTERPRETER_CHECK]
    try:
        result = runner(argv, capture_output=True, text=True, timeout=30.0)
    except (OSError, subprocess.SubprocessError) as error:
        return False, ('hand interpreter could not run: ' + str(python) + ': '
                       + type(error).__name__ + ': ' + str(error))
    if result.returncode != 0:
        lines = [line for line in (result.stderr or result.stdout).strip().splitlines() if line]
        return False, ('hand interpreter ' + str(python) + ' cannot import zmq/msgpack: '
                       + (lines[-1] if lines else 'rc=' + str(result.returncode))
                       + '\nrun the hand venv interpreter by its own path (a resolved symlink '
                         'starts the base CPython without the venv site-packages); set '
                         'MD_WLA_G1_HAND_PYTHON to override')
    prefix = (result.stdout or '').strip()
    return True, 'hand interpreter ' + str(python) + ' (prefix ' + prefix + ')'


def check_session_preconditions(*, hand_mode, expect_controller):
    """Everything the controller entry does not already check for itself."""
    if hand_mode == 'agent' and unit_is_active():
        raise ValueError('systemd already runs ' + HAND_UNIT + ': the hand ports have one '
                         'owner at a time; reuse that agent with --hand-mode reuse '
                         '(the controller session will not stop the service)')
    if hand_mode != 'disabled':
        for path in (HAND_PYTHON, HAND_SOURCE, HAND_HEALTH):
            if not path.is_file():
                raise ValueError('missing hand tool ' + str(path))
        ok, detail = hand_interpreter_imports()
        if not ok:
            raise ValueError(detail)
    if hand_mode == 'agent' and not HAND_LAUNCHER.is_file():
        raise ValueError('missing hand launcher ' + str(HAND_LAUNCHER))


def forwarded_argv(args):
    """The controller entry's own CLI, so its gates and behavior stay authoritative."""
    argv = ['--permit-controller-start', '--body-control-run-id', args.body_control_run_id,
            '--thor-address', args.thor_address]
    if args.initial_observation_wait_s is not None:
        argv += ['--initial-observation-wait-s', str(args.initial_observation_wait_s)]
    if args.session is not None:
        argv += ['--session', args.session]
    return argv


def main(argv=None, *, controller_profile='continuous'):
    attributes = ('ROOT', 'BINARY', 'DECODER', 'MOTIONS', 'LOCK', 'KEYS', 'native_argv')
    original = {name: getattr(entry, name) for name in attributes}
    try:
        return _main(argv, controller_profile=controller_profile)
    finally:
        for name, value in original.items():
            setattr(entry, name, value)


def _main(argv=None, *, controller_profile='continuous'):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--permit-controller-start', action='store_true',
                        help='accepted for compatibility only: this session entry is itself the '
                             'explicit start action, so the flag is no longer required; it is '
                             'still forwarded to the controller entry, whose own gate stays')
    parser.add_argument('--enable-hands', action='store_true',
                        help='legacy compatibility flag; hands no longer use body authorization')
    parser.add_argument('--body-control-run-id', default=DEFAULT_BODY_CONTROL_RUN_ID,
                        help='body controller run id only '
                             '(default: ' + DEFAULT_BODY_CONTROL_RUN_ID + ')')
    parser.add_argument('--thor-address', type=ipv4,
                        help='explicit IPv4 of the Thor host (default: ' + THOR_ADDRESS + ')')
    parser.add_argument('--hand-mode', choices=('reuse', 'agent', 'none', 'disabled'), default='reuse',
                        help='reuse (default): probe persistent executor and own only policy relay; '
                             'agent: temporary executor for maintenance; none: old alias for reuse; '
                             'disabled: body only, no hand probe or relay')
    parser.add_argument('--initial-observation-wait-s', type=int,
                        help='forwarded to the controller entry (0 = wait indefinitely)')
    parser.add_argument('--session',
                        help='legacy bound-session mode; forwarded to the controller entry')
    parser.add_argument('--no-camera-frames-check', action='store_true',
                        help='only require the camera port to listen, do not require frames')
    parser.add_argument('--frames-timeout-s', type=float, default=DEFAULT_CAMERA_FRAMES_TIMEOUT_S)
    parser.add_argument('--hand-ready-timeout-s', type=float, default=DEFAULT_HAND_READY_TIMEOUT_S)
    parser.add_argument('--hand-stop-timeout-s', type=float, default=DEFAULT_HAND_STOP_TIMEOUT_S)
    parser.add_argument('--dry-run', action='store_true',
                        help='print both argv sets and the checks; start nothing')
    args = parser.parse_args(argv)
    if args.hand_mode == 'none':
        print('--hand-mode none is deprecated; using reuse (not body-only)', file=sys.stderr)
        args.hand_mode = 'reuse'
    for name in ('frames_timeout_s', 'hand_ready_timeout_s', 'hand_stop_timeout_s'):
        value = getattr(args, name)
        if not 0 < value < float('inf'):
            parser.error(name.replace('_', '-') + ' must be positive and finite')
    thor_address = parse_ipv4(args.thor_address or settings().get('thor_address', THOR_ADDRESS), '--thor-address')
    args.thor_address = thor_address
    if controller_profile == 'continuous':
        from md_wla_robot.md_wla_controller import configure
        configure(False, target_entry=entry)

    if args.dry_run:
        # The camera probe runs under the hand interpreter, so say which one was
        # chosen before its result can be mistaken for a publisher fault.
        if args.hand_mode != 'disabled':
            interpreter_ok, interpreter_detail = hand_interpreter_imports()
            print('hand interpreter: ' + ('ok - ' if interpreter_ok else 'FAILED - ')
                  + interpreter_detail, flush=True)
            if not interpreter_ok:
                return 1
        ok, detail = camera_check(frames_timeout_s=args.frames_timeout_s,
                                  probe_frames=not args.no_camera_frames_check)
        print('camera check: ' + ('ok - ' if ok else 'FAILED - ') + detail, flush=True)
        if args.hand_mode == 'agent':
            print('would start hand agent: ' + shlex.join(hand_agent_argv()), flush=True)
        elif args.hand_mode == 'reuse':
            print('would reuse and probe persistent unified hand service', flush=True)
        if args.hand_mode != 'disabled':
            print('would start hand source: ' + shlex.join(hand_source_argv(thor_address)), flush=True)
        print('would run controller entry: python ' + str(CONTROLLER_ENTRY) + ' ' +
              shlex.join(forwarded_argv(args)), flush=True)
        if ok and controller_profile == 'continuous':
            return entry.main(forwarded_argv(args) + ['--dry-run'])
        return 0 if ok else 1

    # The session entry is the operator's explicit start action; the controller
    # entry still requires its own permit, and this entry always forwards one.
    # Motion stays gated downstream: the controller writes no motor command until
    # the operator presses ] on the robot TTY with a current Thor row, and Thor
    # publishes nothing without its own --permit-body-actuation.
    try:
        check_session_preconditions(hand_mode=args.hand_mode, expect_controller=True)
        ok, detail = camera_check(frames_timeout_s=args.frames_timeout_s,
                                  probe_frames=not args.no_camera_frames_check)
        print('camera check: ' + ('ok - ' if ok else 'FAILED - ') + detail, flush=True)
        if not ok:
            return 1
        hooks = None
        if args.hand_mode != 'disabled':
            hooks = SourceSessionHooks(
                argv=hand_agent_argv(), source_argv=hand_source_argv(thor_address),
                reuse=args.hand_mode == 'reuse',
                ready_timeout_s=args.hand_ready_timeout_s,
                stop_timeout_s=args.hand_stop_timeout_s)
            print('hand executor: ' + ('reuse persistent service' if hooks.reuse else
                                      shlex.join(hooks.argv)), flush=True)
            print('hand source argv: ' + shlex.join(hooks.source_argv), flush=True)
        else:
            print('hands disabled for this session; no probe or source relay', flush=True)
        code = entry.main(forwarded_argv(args), hooks=hooks)
        return code
    except ValueError as error:
        print('session refused: ' + str(error), file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
