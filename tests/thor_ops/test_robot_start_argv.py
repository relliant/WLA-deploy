"""Local-only argv tests for the robot body-controller start entry.

Stdlib only: the entry never opens hardware while compiling argv, so the pinned
flags, the fixed default and the shared run id are all testable off-host.
"""
import importlib.util
import errno
from pathlib import Path
import socket
import sys

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "md_wla_robot_start.py"
spec = importlib.util.spec_from_file_location("md_wla_robot_start", SCRIPT)
robot_start = importlib.util.module_from_spec(spec)
sys.modules["md_wla_robot_start"] = robot_start
spec.loader.exec_module(robot_start)

RUN_ID = "000004298cfc9bdf0000000000002b6f"
SESSION = "0123456789abcdef0123456789abcdef"
OUT = Path("/home/unitree/lsy/md_wla_deploy/experiments/probe")


def test_fixed_endpoint_is_the_default_and_lets_the_controller_generate_the_run_id():
    argv = robot_start.native_argv(None, OUT)
    assert "--wla-fixed-endpoint" in argv
    assert "--body-control-run-id" not in argv
    assert "--wla-session" not in argv
    assert argv[argv.index("--hand-backend") + 1] == "none"


def test_cli_pins_the_shared_run_id_by_default():
    # The controller and the hand agent must present the same run id; the field
    # pairing is now a default so the operator does not retype it every session.
    args = robot_start.build_parser().parse_args([])
    assert args.body_control_run_id == robot_start.DEFAULT_BODY_CONTROL_RUN_ID
    argv = robot_start.native_argv(args.session, OUT, args.body_control_run_id)
    assert argv[argv.index("--body-control-run-id") + 1] == robot_start.DEFAULT_BODY_CONTROL_RUN_ID
    # --thor-address keeps its own default (the WiFi data path), independent of this.
    assert args.thor_address is None


def test_cli_still_accepts_an_explicit_run_id():
    args = robot_start.build_parser().parse_args(["--body-control-run-id", RUN_ID])
    assert args.body_control_run_id == RUN_ID
    argv = robot_start.native_argv(args.session, OUT, args.body_control_run_id)
    assert argv[argv.index("--body-control-run-id") + 1] == RUN_ID


def test_default_binary_is_the_promoted_r13_and_keys_describe_measured_handover():
    assert robot_start.BINARY == robot_start.ROOT / 'assets/native-controller-20261019-r13/g1_deploy_onnx_ref'
    assert 'measured joint' in robot_start.KEYS
    assert 'NOT proof of balance' in robot_start.KEYS


def test_fixed_endpoint_accepts_one_explicit_run_id_shared_with_the_hand_agent():
    argv = robot_start.native_argv(None, OUT, RUN_ID)
    assert "--wla-fixed-endpoint" in argv
    assert argv[argv.index("--body-control-run-id") + 1] == RUN_ID


def test_bound_session_keeps_its_own_run_id_and_rejects_both():
    argv = robot_start.native_argv(SESSION, OUT)
    assert argv[argv.index("--wla-session") + 1] == SESSION
    assert argv[argv.index("--body-control-run-id") + 1] == SESSION
    with pytest.raises(ValueError):
        robot_start.native_argv(SESSION, OUT, RUN_ID)


def test_run_id_must_be_the_same_32_hex_shape_the_agent_accepts():
    assert robot_start.session_id(RUN_ID) == RUN_ID
    for bad in ("", "xyz", "0123456789abcdef0123456789abcde", "0" * 33, "A" * 32):
        with pytest.raises(Exception):
            robot_start.session_id(bad)


def test_omitting_the_observation_wait_keeps_the_controller_default():
    for argv in (robot_start.native_argv(None, OUT), robot_start.native_argv(None, OUT, RUN_ID)):
        assert "--wla-initial-observation-wait-s" not in argv


def test_an_explicit_observation_wait_is_passed_verbatim_including_zero():
    argv = robot_start.native_argv(None, OUT, RUN_ID, 0)
    assert argv[argv.index("--wla-initial-observation-wait-s") + 1] == "0"
    assert robot_start.native_argv(SESSION, OUT, None, 600)[-6:-4] == ["--wla-initial-observation-wait-s", "600"]
    for bad in (-1, 1.5, "60", True):
        with pytest.raises(ValueError):
            robot_start.native_argv(None, OUT, RUN_ID, bad)


def test_the_wait_flag_accepts_no_sign_and_no_separator():
    assert robot_start.nonnegative_seconds("0") == 0
    assert robot_start.nonnegative_seconds("3600") == 3600
    for bad in ("-1", "+1", "1.5", "1e3", " 60", "60 ", "", "999999999"):
        with pytest.raises(Exception):
            robot_start.nonnegative_seconds(bad)


# /proc/net/tcp rows: sl, local_address, rem_address, st, ...  (0A is LISTEN).
TCP = "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n"
LISTEN_5557 = "   0: 00000000:15B5 00000000:0000 0A 00000000:00000000 00:00000000 00000000  1000        0 1 1 0000\n"
TIME_WAIT_5557 = "   1: 0100007F:15B5 0100007F:9C40 06 00000000:00000000 03:00000833 00000000  1000        0 2 1 0000\n"
LISTEN_5555 = "   2: 00000000:15B3 00000000:0000 0A 00000000:00000000 00:00000000 00000000  1000        0 3 1 0000\n"


def proc_net(tmp_path, *rows):
    root = tmp_path / "proc-net"
    root.mkdir(exist_ok=True)
    (root / "tcp").write_text(TCP + "".join(rows))
    return root


def test_a_listener_on_the_output_port_is_refused(tmp_path):
    net = proc_net(tmp_path, LISTEN_5557, LISTEN_5555)
    assert len(robot_start.listeners_on(5557, net)) == 1
    with pytest.raises(ValueError, match="already occupied"):
        robot_start.require_free_endpoint(net)


def test_a_closed_connection_is_not_a_listener(tmp_path):
    """A stopped controller leaves TIME_WAIT on 5557; that must not block a restart."""
    net = proc_net(tmp_path, TIME_WAIT_5557, LISTEN_5555)
    assert robot_start.listeners_on(5557, net) == []
    assert len(robot_start.listeners_on(5555, net)) == 1


def test_endpoint_probe_accepts_real_time_wait_after_controller_exit():
    """Exercise a real closed TCP connection, not just fabricated /proc rows."""
    with socket.socket() as server:
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server.bind(('127.0.0.1', 0))
        port = server.getsockname()[1]
        server.listen(1)
        with socket.create_connection(('127.0.0.1', port), timeout=2) as client:
            accepted, _ = server.accept()
            with accepted:
                accepted.shutdown(socket.SHUT_WR)
                assert client.recv(1) == b''
    # The old probe fails even though the controller has exited completely.
    with socket.socket() as old_probe:
        with pytest.raises(OSError) as failure:
            old_probe.bind(('0.0.0.0', port))
        assert failure.value.errno == errno.EADDRINUSE
    robot_start.require_free_endpoint(port=port)


def test_endpoint_probe_still_rejects_a_real_listener_with_stale_proc_snapshot(tmp_path):
    with socket.socket() as server:
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server.bind(('127.0.0.1', 0))
        port = server.getsockname()[1]
        server.listen(1)
        with pytest.raises(ValueError, match='unavailable'):
            robot_start.require_free_endpoint(proc_net(tmp_path), port=port)


def test_malformed_proc_rows_are_skipped_not_crashed(tmp_path):
    net = proc_net(tmp_path, "broken row\n", "   3: 00000000:ZZZZ 0 0A\n")
    assert robot_start.listeners_on(5557, net) == []
