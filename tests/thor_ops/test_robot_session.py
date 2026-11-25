"""Local tests for the operator session entry: orchestration, not hardware.

The session entry starts the hand agent and then hands over to the controller entry
with hooks. These tests use fakes for every external effect (processes, systemd, the
camera probe), so they pin the decisions that matter off-host:

* the camera is checked before anything is started, and a listening port without
  frames with identity metadata is refused;
* the two hand ports keep one owner: an active systemd unit refuses the session;
* the agent is started with the pinned run id and the configured Thor address;
* a controller run is always followed by stopping the agent;
* the run's evidence says the session opened the hand ports.
"""
import importlib.util
import io
import os
import signal
import subprocess
from pathlib import Path
import sys
import types
import time

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

session = importlib.import_module("md_wla_robot.md_wla_robot_session")
entry = importlib.import_module("md_wla_robot.md_wla_robot_start")


def write_proc_net(root, port=None):
    header = "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n"
    body = ""
    if port is not None:
        body = ("   0: 00000000:%04X 00000000:0000 0A 00000000:00000000 00:00000000 00000000"
                "  1000        0 1 1 0000\n" % port)
    root.mkdir(exist_ok=True)
    (root / "tcp").write_text(header + body)
    return root


def test_camera_listen_check_reads_the_listen_state_only(tmp_path):
    assert session.camera_listening(write_proc_net(tmp_path / "a", 5555)) is True
    assert session.camera_listening(write_proc_net(tmp_path / "b", None)) is False
    # A closed connection on the camera port is not a publisher.
    root = write_proc_net(tmp_path / "c", None)
    with (root / "tcp").open("a") as handle:
        handle.write("   1: 0100007F:15B3 0100007F:9C40 06 00000000:00000000 03:00000833"
                     " 00000000  1000        0 2 1 0000\n")
    assert session.camera_listening(root) is False


def test_camera_check_refuses_a_silent_or_anonymous_stream(tmp_path):
    listening = write_proc_net(tmp_path / "listen", 5555)
    ok, detail = session.camera_check(proc_net=write_proc_net(tmp_path / "silent", None))
    assert ok is False and "no camera listener" in detail and "systemctl start" in detail

    ok, detail = session.camera_check(proc_net=listening,
                                     frames_reader=lambda port, t: (0, False, None))
    assert ok is False and "published no frame" in detail

    ok, detail = session.camera_check(proc_net=listening,
                                     frames_reader=lambda port, t: (7, False, None))
    assert ok is False and "frame_metadata" in detail

    ok, detail = session.camera_check(proc_net=listening,
                                     frames_reader=lambda port, t: (3, True, None))
    assert ok is True and "3 camera frame" in detail


def test_a_broken_probe_is_not_reported_as_a_silent_camera(tmp_path):
    """The probe's own crash must not masquerade as an absent publisher."""
    listening = write_proc_net(tmp_path / "listen", 5555)
    ok, detail = session.camera_check(
        proc_net=listening,
        frames_reader=lambda port, t: (0, False, "TypeError: can only concatenate str"))
    assert ok is False
    assert "frame probe itself failed" in detail
    assert "systemctl" not in detail          # restarting the camera would not help


def test_an_active_systemd_unit_keeps_the_single_owner_rule(monkeypatch):
    monkeypatch.setattr(session, "unit_is_active", lambda *a, **k: True)
    with pytest.raises(ValueError, match="one owner at a time"):
        session.check_session_preconditions(hand_mode="agent", expect_controller=True)
    # Body-only mode needs neither a hand interpreter nor a unit.
    session.check_session_preconditions(hand_mode='disabled', expect_controller=True)


def test_unit_is_active_reads_systemd_status_only(monkeypatch):
    calls = []

    def runner(argv, **kwargs):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, "active\n", "")

    assert session.unit_is_active(runner=runner) is True
    assert calls == [("systemctl", "is-active", session.HAND_UNIT)]

    def inactive(argv, **kwargs):
        return subprocess.CompletedProcess(argv, 3, "inactive\n", "")

    assert session.unit_is_active(runner=inactive) is False


@pytest.mark.parametrize('system_unavailable', [False, True])
def test_user_service_also_prevents_a_second_serial_owner(system_unavailable):
    calls = []

    def runner(argv, **kwargs):
        calls.append(argv)
        if '--user' in argv:
            return subprocess.CompletedProcess(argv, 0, 'active\n', '')
        if system_unavailable:
            raise subprocess.TimeoutExpired(argv, 10)
        return subprocess.CompletedProcess(argv, 3, 'inactive\n', '')

    assert session.unit_is_active(runner=runner) is True
    assert calls == [('systemctl', 'is-active', session.HAND_UNIT),
                     ('systemctl', '--user', 'is-active', session.HAND_UNIT)]


def test_agent_argv_is_neutral_and_source_address_belongs_to_relay():
    argv = session.hand_agent_argv()
    assert argv == [str(session.HAND_PYTHON), '-I', '-B', str(session.HAND_LAUNCHER)]
    source = session.hand_source_argv('192.168.123.222')
    assert source[source.index('--source') + 1] == 'policy'
    assert source[source.index('--input-endpoint') + 1] == 'tcp://192.168.123.222:5560'
    with pytest.raises(ValueError):
        session.hand_source_argv('thor.local')


def test_source_uses_session_python_without_resolving_venv_or_using_hand_runtime(
        monkeypatch, tmp_path):
    system_python = tmp_path / '.venv-md-wla-g1-system/bin/python'
    system_python.parent.mkdir(parents=True)
    system_python.symlink_to(sys.executable)
    missing_hand_python = tmp_path / 'missing-hand-runtime/bin/python'
    monkeypatch.setattr(session.sys, 'executable', str(system_python))
    monkeypatch.setattr(session, 'HAND_PYTHON', missing_hand_python)

    source = session.hand_source_argv('192.168.123.222')
    assert source[:4] == [str(system_python), '-I', '-B', str(session.HAND_SOURCE)]
    assert session.hand_agent_argv()[0] == str(missing_hand_python)


def test_frames_probe_runs_under_the_hand_venv_and_parses_json(monkeypatch, tmp_path):
    calls = []

    def runner(argv, **kwargs):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, '{"frames": 4, "metadata": true}\n', "")

    monkeypatch.setattr(session.subprocess, "run", runner)
    frames, metadata, error = session.camera_frames(5555, 1.0)
    assert (frames, metadata, error) == (4, True, None)
    assert calls[0][0] == str(session.HAND_PYTHON)
    assert "sys_argv_port = 5555" in calls[0][-1]
    # The generated probe must not concatenate a str with an int port.
    assert 'str(sys_argv_port)' in calls[0][-1]

    monkeypatch.setattr(session.subprocess, "run",
                        lambda argv, **kwargs: subprocess.CompletedProcess(argv, 0, "noise\n", ""))
    frames, metadata, error = session.camera_frames()
    assert frames == 0 and metadata is False and "probe failed (rc=0)" in error

    monkeypatch.setattr(session.subprocess, "run",
                        lambda argv, **kwargs: subprocess.CompletedProcess(
                            argv, 1, "", "Traceback\nTypeError: boom"))
    frames, metadata, error = session.camera_frames()
    assert "TypeError: boom" in error


def test_the_hand_interpreter_keeps_the_venv_path_it_will_run_from(tmp_path, monkeypatch):
    """A venv's bin/python is a symlink; resolving it starts the base CPython.

    CPython finds pyvenv.cfg beside the path it was invoked with, so the resolved
    base interpreter loses the hand venv's pyzmq/msgpack. The selected argv must
    stay the venv path -- this is the 2026-11-11 camera-probe failure.
    """
    base = tmp_path / 'runtimes/cpython-3.10/bin/python3.10'
    base.parent.mkdir(parents=True)
    base.write_text('')
    deployed = tmp_path / 'runtime/hand/venv/bin/python'
    deployed.parent.mkdir(parents=True)
    deployed.symlink_to(base)
    assert session.hand_python(tmp_path) == deployed

    # A checkout-local hand venv wins over the deployed runtime, as documented.
    checkout = tmp_path / '.venv-md-wla-g1-hand/bin/python'
    checkout.parent.mkdir(parents=True)
    checkout.write_text('')
    assert session.hand_python(tmp_path) == checkout

    monkeypatch.setenv('MD_WLA_G1_HAND_PYTHON', str(deployed))
    assert session.hand_python(tmp_path) == deployed
    monkeypatch.setenv('MD_WLA_G1_HAND_PYTHON', 'runtime/hand/venv/bin/python')
    with pytest.raises(ValueError, match='absolute'):
        session.hand_python(tmp_path)


def test_preconditions_do_not_require_health_script_or_probe_interpreter(monkeypatch, tmp_path):
    source = tmp_path / 'md_wla_hand_source.py'
    source.write_text('')
    monkeypatch.setattr(session, 'HAND_SOURCE', source)
    monkeypatch.setattr(session, 'HAND_PYTHON', tmp_path / 'missing-python')
    monkeypatch.setattr(session, 'unit_is_active', lambda *a, **k: False)
    session.check_session_preconditions(hand_mode='reuse', expect_controller=True)


@pytest.mark.skipif(not hasattr(os, 'fork'), reason='POSIX process-group ownership')
def test_hand_shutdown_timeout_cleans_its_child_group(tmp_path):
    """A wedged launcher must not leave its serial-worker analogue running."""
    marker = tmp_path / 'child-pid'
    program = (
        'import os,signal,time,pathlib; '
        'signal.signal(signal.SIGTERM,signal.SIG_IGN); '
        'child=os.fork(); '
        f'pathlib.Path({str(marker)!r}).write_text(str(child)) if child else None; '
        'time.sleep(60)'
    )
    agent = session.HandAgent([sys.executable, '-c', program], tmp_path / 'agent.log').start()
    try:
        deadline = time.monotonic() + 5
        while not marker.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        child = int(marker.read_text())
        assert os.getpgid(agent.process.pid) == agent.process.pid
        assert os.getpgid(child) == agent.process.pid
        assert agent.stop(timeout_s=0) == 'killed_after_timeout'
        assert agent.process.poll() is not None
        state = Path('/proc') / str(child) / 'stat'
        # An orphan may briefly remain as a zombie, which owns no serial fd.
        assert not state.exists() or state.read_text().split()[2] == 'Z'
    finally:
        try:
            os.killpg(agent.process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        agent.process.wait(timeout=5)
        agent._close()


class FakeAgent:
    """Stands in for the launcher child so the hook ordering is testable."""
    def __init__(self, argv, log_path):
        self.argv, self.log_path = argv, log_path
        self.process = types.SimpleNamespace(pid=4242, returncode=0,
                                             poll=lambda: None, stdin=None)
        self.ready = True
        self.stopped = None

    def start(self):
        return self

    def wait_ready(self, timeout_s):
        return self.ready, "agent reported readiness"

    def stop(self, timeout_s):
        self.stopped = timeout_s
        return "stopped_by_sigterm"


def test_group_check_includes_usb_wait_and_ignores_zombies_and_other_sessions(tmp_path):
    agent = session.HandAgent([], tmp_path / 'unused.log')
    agent.process = types.SimpleNamespace(pid=123)
    for pid, state, group, sid in ((124, 'Z', 123, 123), (125, 'S', 123, 999)):
        (tmp_path / str(pid)).mkdir()
        (tmp_path / str(pid) / 'stat').write_text(f'{pid} (worker name) {state} 1 {group} {sid} 0')
    assert not agent._group_running(tmp_path)
    (tmp_path / '126').mkdir()
    (tmp_path / '126' / 'stat').write_text('126 (usb worker) D 1 123 123 0')
    assert agent._group_running(tmp_path)


@pytest.mark.skipif(not hasattr(os, 'fork'), reason='requires Linux process groups')
def test_exited_launcher_does_not_leave_its_serial_worker(tmp_path):
    marker = tmp_path / 'child.pid'
    program = '''
import os, time, signal
pid = os.fork()
if pid == 0:
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    while True: time.sleep(1)
else:
    with open(%r, 'w') as f: f.write(str(pid))
    os._exit(0)
''' % str(marker)
    agent = session.HandAgent([sys.executable, '-c', program], tmp_path / 'log').start()
    try:
        agent.process.wait(timeout=5)
        assert agent._group_running()
        assert agent.stop(timeout_s=0) == 'killed_after_timeout'
        assert not agent._group_running()
    finally:
        try:
            os.killpg(agent.process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        agent._close()


def test_startup_retries_only_the_observed_register_timeout(monkeypatch, tmp_path):
    created = []
    def factory(argv, path):
        agent = FakeAgent(argv, path)
        if not created:
            agent.wait_ready = lambda _: (False, 'right_worker_fault:connect_or_identity_failed: '
                'read_holding_registers(address: 901, count: 1) failed after 2 attempts')
        created.append(agent)
        return agent
    pauses = []
    monkeypatch.setattr(session, 'HandAgent', factory)
    monkeypatch.setattr(session.time, 'sleep', pauses.append)
    hooks = session.SessionHooks(argv=['hand'], ready_timeout_s=1, stop_timeout_s=2)
    report = {}
    hooks.before_controller(report, tmp_path)
    assert len(created) == 2 and created[0].stopped == 2
    assert created[1].stopped is None
    assert pauses == [3.0]
    assert report['hand_agent_ready'] and len(report['hand_agent_attempts']) == 2
    assert created[0].log_path != created[1].log_path


def test_identity_mismatch_is_not_retried(monkeypatch, tmp_path):
    created = []
    def factory(argv, path):
        agent = FakeAgent(argv, path)
        agent.wait_ready = lambda _: (False, 'connect_or_identity_failed: hand serial mismatch')
        created.append(agent)
        return agent
    monkeypatch.setattr(session, 'HandAgent', factory)
    hooks = session.SessionHooks(argv=['hand'], ready_timeout_s=1, stop_timeout_s=2)
    with pytest.raises(ValueError, match='not starting the controller'):
        hooks.before_controller({}, tmp_path)
    assert len(created) == 1 and created[0].stopped == 2


def test_hooks_start_then_stop_the_agent_and_report_the_ports(monkeypatch, tmp_path):
    created = []

    def factory(argv, log_path):
        agent = FakeAgent(list(argv), log_path)
        created.append(agent)
        return agent

    monkeypatch.setattr(session, "HandAgent", factory)
    hooks = session.SessionHooks(argv=["hand", "argv"], ready_timeout_s=5.0, stop_timeout_s=7.0)
    report = {}
    hooks.before_controller(report, tmp_path)
    assert report["hand_agent_started"] is True
    assert report["hand_agent_ready"] is True
    assert report["serial_ports_opened"] is True
    assert report["services_changed"] is False
    assert report["hand_agent_argv"] == ["hand", "argv"]
    assert report["hand_agent_pid"] == 4242
    assert created and created[0].stopped is None
    hooks.after_controller(report, tmp_path)
    assert report["hand_agent_stop"] == "stopped_by_sigterm"
    assert created[0].stopped == 7.0


def test_hooks_stop_the_agent_when_it_never_becomes_ready(monkeypatch, tmp_path):
    created = []

    def factory(argv, log_path):
        agent = FakeAgent(list(argv), log_path)
        agent.ready = False
        created.append(agent)
        return agent

    monkeypatch.setattr(session, "HandAgent", factory)
    hooks = session.SessionHooks(argv=["hand"], ready_timeout_s=1.0, stop_timeout_s=3.0)
    with pytest.raises(ValueError, match="did not become ready"):
        hooks.before_controller({}, tmp_path)
    assert created[0].stopped == 3.0


def test_reuse_hooks_own_only_source_relay(monkeypatch, tmp_path):
    created = []

    def factory(argv, log_path):
        agent = FakeAgent(list(argv), log_path)
        created.append(agent)
        return agent

    monkeypatch.setattr(session, 'HandAgent', factory)
    hooks = session.SourceSessionHooks(
        argv=['executor'], source_argv=['source'], reuse=True,
        ready_timeout_s=2.0, stop_timeout_s=3.0)
    report = {}
    hooks.before_controller(report, tmp_path)

    assert [agent.argv for agent in created] == [['source']]
    assert hooks.agent is None
    assert report['hand_agent_started'] is False
    assert report['hand_agent_reused'] is True
    assert report['serial_ports_opened'] is False
    assert 'hand_service_healthy' not in report
    assert report['hand_source_started'] is True

    hooks.after_controller(report, tmp_path)
    assert created[0].stopped == 3.0
    assert report['hand_source_stop'] == 'stopped_by_sigterm'
    assert 'hand_agent_stop' not in report


def test_temporary_executor_ready_then_source_starts_and_both_are_cleaned(monkeypatch, tmp_path):
    created = []

    def factory(argv, log_path):
        agent = FakeAgent(list(argv), log_path)
        created.append(agent)
        return agent

    monkeypatch.setattr(session, 'HandAgent', factory)
    hooks = session.SourceSessionHooks(
        argv=['executor'], source_argv=['source'], reuse=False,
        ready_timeout_s=2.0, stop_timeout_s=5.0)
    report = {}
    hooks.before_controller(report, tmp_path)
    assert [agent.argv for agent in created] == [['executor'], ['source']]
    hooks.after_controller(report, tmp_path)
    assert all(agent.stopped == 5.0 for agent in created)


def test_relay_readiness_failure_is_cleaned_without_stopping_reused_executor(monkeypatch, tmp_path):
    created = []

    def factory(argv, log_path):
        agent = FakeAgent(list(argv), log_path)
        agent.ready = False
        created.append(agent)
        return agent

    monkeypatch.setattr(session, 'HandAgent', factory)
    hooks = session.SourceSessionHooks(
        argv=['executor'], source_argv=['source'], reuse=True,
        ready_timeout_s=2.0, stop_timeout_s=4.0)
    report = {}

    with pytest.raises(ValueError, match='source relay not ready'):
        hooks.before_controller(report, tmp_path)
    assert len(created) == 1 and created[0].argv == ['source']
    assert created[0].stopped == 4.0
    assert hooks.source is None and hooks.agent is None
    assert report['hand_source_stop'] == 'stopped_by_sigterm'
    assert 'hand_agent_stop' not in report


def test_forwarded_argv_only_names_the_controller_entry_flags():
    args = types.SimpleNamespace(body_control_run_id="a" * 32, thor_address="192.168.123.222",
                                 initial_observation_wait_s=0, session=None)
    argv = session.forwarded_argv(args)
    assert argv[0] == "--permit-controller-start"
    assert argv[argv.index("--body-control-run-id") + 1] == "a" * 32
    assert argv[argv.index("--thor-address") + 1] == "192.168.123.222"
    assert argv[argv.index("--initial-observation-wait-s") + 1] == "0"
    assert "--session" not in argv


def test_dry_run_prints_both_argv_sets_and_starts_nothing(monkeypatch, capsys):
    started = []
    monkeypatch.setattr(session, "check_session_preconditions",
                        lambda **kwargs: started.append("preconditions"))
    monkeypatch.setattr(session, "camera_check",
                        lambda **kwargs: pytest.fail('dry-run must not probe camera'))
    monkeypatch.setattr(session, "HandAgent", lambda *a, **k: started.append("agent"))
    monkeypatch.setattr(entry, "main", lambda argv, hooks=None: started.append(("controller", argv)) or 0)
    code = session.main(["--dry-run", "--body-control-run-id", "a" * 32,
                         "--thor-address", "192.168.123.222"])
    out = capsys.readouterr().out
    assert code == 0
    assert "camera check:" not in out
    assert 'would reuse persistent unified hand executor' in out
    assert 'would start hand source:' in out
    assert '--input-endpoint tcp://192.168.123.222:5560' in out
    assert '--body-control-run-id ' + 'a' * 32 in out
    assert "would run controller entry:" in out
    assert len(started) == 1 and started[0][0] == 'controller'
    assert '--dry-run' in started[0][1]


def test_dry_run_uses_the_shared_run_id_when_none_is_given(monkeypatch, capsys):
    monkeypatch.setattr(entry, 'main', lambda argv, hooks=None: 0)
    monkeypatch.setattr(session, "check_session_preconditions", lambda **kwargs: None)
    monkeypatch.setattr(session, "camera_check",
                        lambda **kwargs: pytest.fail('dry-run must not probe camera'))
    code = session.main(["--dry-run"])
    out = capsys.readouterr().out
    assert code == 0
    assert session.DEFAULT_BODY_CONTROL_RUN_ID == "20261015000000000000000000000000"
    assert "--body-control-run-id " + session.DEFAULT_BODY_CONTROL_RUN_ID in out
    assert "--body-control-run-id " + session.DEFAULT_BODY_CONTROL_RUN_ID in out.split("would run controller entry:", 1)[1]


def test_camera_preflight_failure_does_not_block_session(monkeypatch):
    started = []
    monkeypatch.setattr(session, "check_session_preconditions", lambda **kwargs: None)
    monkeypatch.setattr(session, "camera_check",
                        lambda **kwargs: pytest.fail('session must not probe camera'))
    monkeypatch.setattr(entry, "main", lambda argv, hooks=None: started.append("controller") or 0)
    code = session.main(["--permit-controller-start", "--body-control-run-id", "a" * 32])
    assert code == 0
    assert started == ["controller"]


def test_session_passes_hooks_to_the_controller_entry(monkeypatch):
    seen = {}

    def fake_entry_main(argv, hooks=None):
        seen["argv"] = argv
        seen["hooks"] = hooks
        return 0

    monkeypatch.setattr(session, "check_session_preconditions", lambda **kwargs: None)
    monkeypatch.setattr(session, "camera_check", lambda **kwargs: (True, "ok"))
    monkeypatch.setattr(entry, "main", fake_entry_main)
    code = session.main(["--permit-controller-start", "--body-control-run-id", "a" * 32,
                         "--hand-mode", "none"])
    assert code == 0
    assert isinstance(seen["hooks"], session.SourceSessionHooks)
    assert seen["hooks"].reuse is True       # none is the deprecated reuse alias
    assert "--permit-controller-start" in seen["argv"]

    code = session.main(["--permit-controller-start", "--body-control-run-id", "a" * 32])
    assert code == 0
    assert isinstance(seen["hooks"], session.SourceSessionHooks)
    assert seen["hooks"].reuse is True


def test_session_starts_without_the_permit_flag_and_still_forwards_it(monkeypatch):
    """The short command has no permit flag; the controller gate stays satisfied."""
    seen = {}

    def fake_entry_main(argv, hooks=None):
        seen["argv"] = argv
        return 0

    monkeypatch.setattr(session, "check_session_preconditions", lambda **kwargs: None)
    monkeypatch.setattr(session, "camera_check", lambda **kwargs: (True, "ok"))
    monkeypatch.setattr(entry, "main", fake_entry_main)
    code = session.main(["--hand-mode", "none"])
    assert code == 0
    assert seen["argv"][0] == "--permit-controller-start"
    assert "--body-control-run-id" in seen["argv"]


class FakeProcess:
    """A launcher child that never really spawns, for the readiness gate tests."""
    def __init__(self, returncode=None):
        self.pid = 5150
        self.returncode = returncode
        self.stdin = None

    def poll(self):
        return self.returncode


def real_agent(tmp_path, *, returncode=None):
    agent = session.HandAgent(["hand"], tmp_path / "hand-agent.log")
    agent.process = FakeProcess(returncode)
    return agent


def test_readiness_requires_the_agents_own_line_not_a_listening_port(monkeypatch, tmp_path):
    """A listening feedback port is not readiness: the hand workers may still fail."""
    agent = real_agent(tmp_path)
    monkeypatch.setattr(entry, "listeners_on", lambda port: True)
    ready, detail = agent.wait_ready(0.3)
    assert ready is False
    assert "never connected" in detail
    # The agent's own readiness line is what counts.
    agent2 = real_agent(tmp_path)
    agent2.ready_line = '{"schema":"revo2.physical_agent_ready.v3"}'
    agent2.ready.set()
    ready, detail = agent2.wait_ready(1.0)
    assert ready is True and "agent reported readiness" in detail


def test_an_agent_fault_or_early_exit_ends_the_wait_immediately(tmp_path):
    agent = real_agent(tmp_path)
    agent.error_line = '{"error":"right_worker_fault:connect_or_identity_failed"}'
    ready, detail = agent.wait_ready(5.0)
    assert ready is False and "right_worker_fault" in detail

    exited = real_agent(tmp_path, returncode=1)
    ready, detail = exited.wait_ready(5.0)
    assert ready is False and "exited early with code 1" in detail


def test_pump_classifies_ready_and_error_lines(tmp_path):
    agent = session.HandAgent(["hand"], tmp_path / "agent.log")
    agent._log = (tmp_path / "agent.log").open("ab")
    agent.process = types.SimpleNamespace(
        stdout=io.BytesIO(b"noise\n"
                          b'{"schema":"revo2.physical_agent_preflight.v3"}\n'
                          b'{"error":"left_worker_fault:x","schema":"revo2.physical_agent_error.v1"}\n'))
    agent._pump()
    assert agent.ready_line is None
    assert "left_worker_fault" in agent.error_line
    assert agent.ready.is_set() is False


def test_a_mid_run_hand_fault_is_echoed_and_recorded(tmp_path, capsys):
    """A per-hand serial fault must be visible at once, not inferred from staleness."""
    agent = session.HandAgent(["hand"], tmp_path / "agent.log")
    agent._log = (tmp_path / "agent.log").open("ab")
    degraded = (b'{"domain":"tactile","motor_control_continues":true,"reason":"transport_recovering",'
                b'"schema":"revo2.physical_agent_status.v1","side":"right","state":"degraded"}\n')
    agent.process = types.SimpleNamespace(stdout=io.BytesIO(degraded))
    agent._pump()
    assert len(agent.status_events) == 1 and "right" in agent.status_events[0]
    assert "[session] hand agent: degraded:" in capsys.readouterr().out
