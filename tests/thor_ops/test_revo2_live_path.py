"""Local-only tests for the Revo2 live path: raw_state41 and revo2.command.v3.

No host, no bundle weights, no installed md_wla package and no socket: the fake
ZMQ module records what the sender would publish, and every packet is checked
against the pinned receiver contract source in ``assets/``.
"""
import importlib.util
import json
import os
from pathlib import Path
import struct
import sys
import types

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "scripts"
PINNED_CONTRACT_SOURCE = ROOT / "assets/agx-sonic-source-20261012-r1/revo2/src"

sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(PINNED_CONTRACT_SOURCE))


def load(name):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


revo2 = load("md_wla_revo2_live")
body_control = load("md_wla_body_control")
stream_runtime = load("md_wla_stream_runtime")
launcher = load("revo2_physical_agent_launcher")

from revo2_control.sonic_contract import validate_command  # noqa: E402

SESSION = "0123456789abcdef0123456789abcdef"
CONTROLLER = "pico-revo2-physical-service-20261015T120000Z"


def staged_rows(count=4, *, left=0.25, right=0.75):
    rows = np.zeros((count, 43), np.float32)
    rows[:, 29] = 0.0
    rows[:, 36] = 0.0
    rows[:, :29] = 0.5
    rows[:, 30:36] = left
    rows[:, 37:43] = right
    return rows


class FakeSocket:
    def __init__(self, *, fail_send=False):
        self.sent = []
        self.options = {}
        self.bound = None
        self.closed = False
        self.fail_send = fail_send

    def setsockopt(self, option, value):
        self.options[option] = value

    def bind(self, endpoint):
        self.bound = endpoint

    def recv(self, flags=0):
        raise FakeZMQ.Again

    def send(self, payload, flags=0):
        if self.fail_send:
            raise FakeZMQ.Again
        self.sent.append(payload)

    def close(self, linger=None):
        self.closed = True


class FakeZMQ:
    class Again(Exception):
        pass

    XPUB = "XPUB"
    LINGER = "LINGER"
    SNDHWM = "SNDHWM"
    RCVHWM = "RCVHWM"
    SNDTIMEO = "SNDTIMEO"
    XPUB_NODROP = "XPUB_NODROP"
    DONTWAIT = "DONTWAIT"

    def __init__(self, *, fail_send=False):
        self.sock = FakeSocket(fail_send=fail_send)
        self.terminated = False

    def Context(self):  # noqa: N802 - mirrors the real zmq API
        return self

    def socket(self, kind):
        self.kind = kind
        return self.sock

    def term(self):
        self.terminated = True


def make_sender(zmq=None, **overrides):
    zmq = zmq or FakeZMQ()
    sender = revo2.Revo2HandCommandSender(
        overrides.pop("endpoint", revo2.COMMAND_ENDPOINT),
        controller_id=overrides.pop("controller_id", CONTROLLER),
        session_id=overrides.pop("session_id", SESSION),
        permit_actuation=overrides.pop("permit_actuation", True),
        permit_measured_hold=overrides.pop("permit_measured_hold", False),
        zmq_module=zmq)
    return sender.start(), zmq


def decode(payload):
    import msgpack

    return msgpack.unpackb(payload, raw=False)


def row(index, left=0.2, right=0.8):
    return dict(index=index, frame_index=index * 3, plan_id="p" * 32,
                left_radians=[left] * 6, right_radians=[right] * 6)


def test_staged_layout_conversion_moves_only_the_hand_block():
    states = staged_rows(2)
    states[1, :29] = np.arange(29, dtype=np.float32)
    converted = revo2.states_from_staged_layout(states)
    assert converted.shape == (2, 41) and converted.dtype == np.float32
    assert np.array_equal(converted[:, :29], states[:, :29])
    assert np.array_equal(converted[:, 29:35], states[:, 30:36])
    assert np.array_equal(converted[:, 35:41], states[:, 37:43])


def test_staged_layout_refuses_anything_but_the_exact_staging_shape():
    with pytest.raises(body_control.BridgeError):
        revo2.states_from_staged_layout(staged_rows().astype(np.float64))
    with pytest.raises(body_control.BridgeError):
        revo2.states_from_staged_layout(np.zeros((4, 41), np.float32))
    bad = staged_rows()
    bad[0, 29] = 1.0
    with pytest.raises(body_control.BridgeError):
        revo2.states_from_staged_layout(bad)
    nonfinite = staged_rows()
    nonfinite[0, 5] = np.nan
    with pytest.raises(body_control.BridgeError):
        revo2.states_from_staged_layout(nonfinite)


def test_measured_state_staging_is_only_used_without_a_calibrated_mapping():
    states = staged_rows()
    calibrated = types.SimpleNamespace(calibrated_hand_mapping=True)
    staged = types.SimpleNamespace(calibrated_hand_mapping=False)
    assert stream_runtime.ShadowSource.measured_state(calibrated, states) is states
    converted = stream_runtime.ShadowSource.measured_state(staged, states)
    assert converted.shape == (4, 41)


@pytest.mark.parametrize("mode", ["disarm", "arm", "hold", "stop"])
def test_non_enable_modes_never_carry_a_motor_target(mode):
    packet = revo2.command_packet(mode, session_id=SESSION, controller_id=CONTROLLER, seq=0,
                                  control_frame_index=0, sender_monotonic_ns=1)
    checked = validate_command(packet)
    assert checked.mode == mode and checked.source == "policy" and checked.lease_ms == 200
    for side in ("left", "right"):
        assert packet["hands"][side]["valid"] is False
        assert packet["hands"][side]["target"] == [0.0] * 6


def test_enable_carries_both_hand_targets_in_the_pinned_wire_form():
    targets = {"left": [0.1] * 6, "right": [0.9] * 6}
    packet = revo2.command_packet("enable", session_id=SESSION, controller_id=CONTROLLER, seq=7,
                                  control_frame_index=11, sender_monotonic_ns=5, targets=targets)
    checked = validate_command(packet)
    assert checked.control_frame_index == 11 and checked.seq == 7
    assert checked.actuated_sides == ("left", "right")
    assert packet["hands"]["left"]["source_frame_index"] == 11
    assert packet["hands"]["right"]["target"] == [0.9] * 6


def test_command_packet_refuses_unsafe_or_incomplete_inputs():
    common = dict(session_id=SESSION, controller_id=CONTROLLER, seq=0,
                  control_frame_index=0, sender_monotonic_ns=1)
    with pytest.raises(body_control.BridgeError):
        revo2.command_packet("enable", **common)
    with pytest.raises(body_control.BridgeError):
        revo2.command_packet("hold", **common, targets={"left": [0.0] * 6, "right": [0.0] * 6})
    with pytest.raises(body_control.BridgeError):
        revo2.command_packet("arm", **{**common, "session_id": "not-hex"})
    with pytest.raises(body_control.BridgeError):
        revo2.command_packet("arm", **{**common, "controller_id": ""})
    with pytest.raises(body_control.BridgeError):
        revo2.command_packet("arm", **{**common, "seq": -1})
    with pytest.raises(body_control.BridgeError):
        revo2.command_packet("arm", **{**common, "controller_id": 7})


def test_pinned_receiver_contract_rejects_a_tampered_packet():
    packet = revo2.command_packet("enable", session_id=SESSION, controller_id=CONTROLLER, seq=1,
                                 control_frame_index=1, sender_monotonic_ns=1,
                                 targets={"left": [0.0] * 6, "right": [0.0] * 6})
    validate_command(packet)
    tampered = json.loads(json.dumps(packet))
    tampered["hands"]["left"]["target"] = [1.5] * 6
    with pytest.raises(Exception):
        validate_command(tampered)
    unknown = json.loads(json.dumps(packet))
    unknown["extra"] = 1
    with pytest.raises(Exception):
        validate_command(unknown)


def test_hand_targets_require_six_normalized_values():
    assert revo2.hand_targets(row(0, left=0.3), "left") == [0.3] * 6
    with pytest.raises(body_control.BridgeError):
        revo2.hand_targets({"left_radians": [0.0] * 5}, "left")
    with pytest.raises(body_control.BridgeError):
        revo2.hand_targets({"left_radians": [0.0] * 6 + [1.0]}, "left")
    with pytest.raises(body_control.BridgeError):
        revo2.hand_targets({"left_radians": [1.2] + [0.0] * 5}, "left")
    with pytest.raises(body_control.BridgeError):
        revo2.hand_targets({"left_radians": [float("nan")] * 6}, "left")


def test_sender_stays_silent_until_the_operator_requests_a_mode():
    sender, zmq = make_sender()
    sender.tick(now_ns=lambda: 0)
    sender.offer_row(row(0))
    assert zmq.sock.sent == [] and sender.mode is None
    assert sender.sent_packets == 0


def test_sender_refuses_a_bind_that_is_not_its_own_explicit_endpoint():
    # A wired link changes the address, so another explicit IPv4 is legitimate;
    # the properties that must hold are: no name/wildcard, no other wire's port.
    wired = revo2.Revo2HandCommandSender("tcp://10.42.0.2:5560", controller_id=CONTROLLER,
                                         session_id=SESSION, permit_actuation=True, zmq_module=FakeZMQ())
    assert wired.endpoint == "tcp://10.42.0.2:5560"
    for endpoint in ("tcp://0.0.0.0:5560", "tcp://robot.local:5560",
                     "tcp://192.168.103.188:5556",
                     "tcp://192.168.103.188:not-a-port", "tcp://192.168.103.188:18077"):
        with pytest.raises(body_control.BridgeError):
            revo2.Revo2HandCommandSender(endpoint, controller_id=CONTROLLER, session_id=SESSION,
                                        permit_actuation=True, zmq_module=FakeZMQ())
    with pytest.raises(body_control.BridgeError):
        revo2.Revo2HandCommandSender(revo2.COMMAND_ENDPOINT, controller_id=CONTROLLER,
                                    session_id=SESSION, permit_actuation=False, zmq_module=FakeZMQ())
    with pytest.raises(body_control.BridgeError):
        revo2.Revo2HandCommandSender(revo2.COMMAND_ENDPOINT, controller_id="", session_id=SESSION,
                                    permit_actuation=True, zmq_module=FakeZMQ())


def test_sender_mode_sequence_is_pinned_and_enable_needs_a_plan_row():
    sender, zmq = make_sender()
    assert sender.request_mode("arm", now_ns=lambda: 10)
    assert sender.request_mode("hold", now_ns=lambda: 11) is not None
    with pytest.raises(body_control.BridgeError):
        sender.request_mode("enable", now_ns=lambda: 12)
    sender.offer_row(row(0))
    assert sender.request_mode("enable", now_ns=lambda: 13)
    assert sender.sent_by_mode == {"arm": 1, "hold": 1, "enable": 1}
    packets = [decode(p) for p in zmq.sock.sent]
    assert [p["mode"] for p in packets] == ["arm", "hold", "enable"]
    assert [p["seq"] for p in packets] == [0, 1, 2]
    assert packets[-1]["hands"]["left"]["target"] == [0.2] * 6
    assert packets[-1]["hands"]["right"]["target"] == [0.8] * 6
    for packet in packets:
        validate_command(packet)


def test_offer_row_publishes_targets_only_while_enabled():
    sender, zmq = make_sender()
    sender.request_mode("arm", now_ns=lambda: 0)
    assert sender.offer_row(row(1)) is None
    assert len(zmq.sock.sent) == 1  # the arm packet only
    sender.request_mode("enable", now_ns=lambda: 1)
    assert sender.offer_row(row(2, left=0.9, right=0.1)) is True
    latest = decode(zmq.sock.sent[-1])
    assert latest["mode"] == "enable" and latest["control_frame_index"] == 2
    assert latest["hands"]["left"]["target"] == [0.9] * 6
    validate_command(latest)


def test_offer_row_refuses_anything_but_an_emitted_tick():
    sender, _ = make_sender()
    for bad in (None, {}, {"index": 0}, {"index": -1, "frame_index": 0},
                {"index": 0, "frame_index": 0.5}):
        with pytest.raises(body_control.BridgeError):
            sender.offer_row(bad)


def test_heartbeat_renews_only_after_the_lease_safe_interval():
    sender, zmq = make_sender()
    sender.request_mode("arm", now_ns=lambda: 0)
    assert len(zmq.sock.sent) == 1
    assert sender.tick(now_ns=lambda: revo2.HEARTBEAT_NS - 1) is None
    assert len(zmq.sock.sent) == 1
    assert sender.tick(now_ns=lambda: revo2.HEARTBEAT_NS) == revo2.HEARTBEAT_NS
    assert len(zmq.sock.sent) == 2
    assert decode(zmq.sock.sent[-1])["mode"] == "arm"
    # A silent sender (no requested mode) never renews anything.
    silent, silent_zmq = make_sender()
    assert silent.tick(now_ns=lambda: 10 ** 12) is None
    assert silent_zmq.sock.sent == []


def test_sender_close_publishes_disarm_and_stops_the_socket():
    sender, zmq = make_sender()
    sender.request_mode("arm", now_ns=lambda: 0)
    sender.close(now_ns=lambda: 1)
    assert decode(zmq.sock.sent[-1])["mode"] == "disarm"
    assert zmq.sock.closed and zmq.terminated and sender.closed
    sender.close()
    assert len(zmq.sock.sent) == 2
    with pytest.raises(body_control.BridgeError):
        sender.request_mode("arm", now_ns=lambda: 2)
    with pytest.raises(body_control.BridgeError):
        sender.offer_row(row(0))
    assert sender.tick(now_ns=lambda: 2) is None


def test_saturated_queue_drops_a_packet_instead_of_blocking():
    sender, zmq = make_sender(FakeZMQ(fail_send=True))
    assert sender.request_mode("arm", now_ns=lambda: 0) is False
    assert sender.sent_packets == 0 and sender.sent_by_mode == {}
    assert sender.dropped_packets == 1 and sender.last_send_error
    # A dropped attempt still paces the heartbeat: no busy retry against a
    # saturated subscriber queue.
    sender.tick(now_ns=lambda: 0)
    assert sender.dropped_packets == 1
    sender.tick(now_ns=lambda: revo2.HEARTBEAT_NS)
    assert sender.dropped_packets == 2
    assert sender.seq == 0  # a dropped packet never advances the wire sequence


def test_hand_mode_requests_wait_for_the_agent_acknowledgement():
    class Sensors:
        def __init__(self, packet):
            self.latest_feedback = None if packet is None else (packet, 0)

    class Hands:
        def __init__(self):
            self.modes = []

        def request_mode(self, mode, *, now_ns):
            self.modes.append(mode)

    agent_packet = types.SimpleNamespace(accepted_mode="disarm", global_fault=False)
    source = types.SimpleNamespace(sensors=Sensors(agent_packet))
    hands = Hands()
    accepted, detail = body_control.request_hand_mode(hands, source, "enable", now_ns=lambda: 0)
    assert accepted is False and "wait" in detail and hands.modes == []
    agent_packet.accepted_mode = "arm"
    accepted, detail = body_control.request_hand_mode(hands, source, "enable", now_ns=lambda: 0)
    assert accepted is True and hands.modes == ["enable"]
    accepted, _ = body_control.request_hand_mode(hands, source, "hold", now_ns=lambda: 0)
    assert accepted is False and hands.modes == ["enable"]
    agent_packet.accepted_mode = "enable"
    accepted, _ = body_control.request_hand_mode(hands, source, "hold", now_ns=lambda: 0)
    assert accepted is True and hands.modes == ["enable", "hold"]
    agent_packet.global_fault = True
    with pytest.raises(body_control.BridgeError):
        body_control.request_hand_mode(hands, source, "stop", now_ns=lambda: 0)
    assert hands.modes == ["enable", "hold"]


def test_console_accepts_only_the_named_commands():
    read_fd, write_fd = os.pipe()
    stream = os.fdopen(read_fd, "r")
    try:
        commands = body_control.ConsoleCommands(stream)
        os.write(write_fd, b"arm\nnonsense\nENABLE\n")
        # One write can deliver several lines: only accepted words are returned,
        # in order, and the unknown word is reported instead of acted on.
        assert commands.poll() == "arm"
        assert commands.poll() == "enable"
        assert commands.poll() is None
        os.close(write_fd)
        assert commands.poll() is None and commands.closed
    finally:
        stream.close()


CONTROLLER_RUN_ID = "000003432c4800b1000000000000253e"


def test_robot_launcher_keeps_glove_by_default_and_switches_to_policy_explicitly():
    glove = launcher.build_argv()
    assert "--expected-command-source" in glove and glove[glove.index("--expected-command-source") + 1] == "glove"
    assert "--command-source" not in glove
    assert "--native-sonic-body" in glove
    assert glove[glove.index("--command-endpoint") + 1] == launcher.GLOVE_COMMAND_ENDPOINT
    assert glove[glove.index("--controller-id") + 1].startswith("pico-revo2-physical-service-")

    policy = launcher.build_argv("policy", controller_id=CONTROLLER,
                                 body_control_run_id=CONTROLLER_RUN_ID, stamp="20261015T160000Z")
    assert policy[policy.index("--command-source") + 1] == "policy"
    assert policy[policy.index("--expected-command-source") + 1] == "policy"
    assert policy[policy.index("--command-endpoint") + 1] == launcher.POLICY_COMMAND_ENDPOINT
    assert policy[policy.index("--body-control-endpoint") + 1] == launcher.POLICY_BODY_CONTROL_ENDPOINT
    assert policy[policy.index("--controller-id") + 1] == CONTROLLER
    assert "--native-sonic-body" not in policy
    assert policy[policy.index("--expected-body-control-source") + 1] == "sonic_deploy"
    assert "--permit-actuation" in policy and "--owner-stdin" in policy
    # The child must finish the SDK's one-second close settle and bounded
    # stop/close operations before the parent terminates it (old default: 1 s).
    assert policy[policy.index("--shutdown-timeout-ms") + 1] == "5000"
    assert policy[policy.index("--expected-command-lease-ms") + 1] == "200"
    # The agent's own run id is the body controller's, and the run directory stays
    # this workspace's, so a restart never rewrites another launch's evidence.
    assert policy[policy.index("--run-id") + 1] == CONTROLLER_RUN_ID
    assert policy[policy.index("--run-dir") + 1] == launcher.RUN_ROOT + "/physical-service-20261015T160000Z"
    assert policy[policy.index("--checkout-root") + 1] == launcher.CHECKOUT
    assert policy[0] == launcher.VENV_PYTHON


def test_hand_serial_node_names_the_adapter_the_agent_is_told_to_verify():
    """The node this launcher opens and the identity the agent checks must agree.

    A kernel or hub change can rename a by-path node, adding or dropping a
    "-portN" suffix. While the node was hardcoded, that rename only surfaced at
    runtime: the agent's preflight refused to start with "left adapter path does
    not exist", and the body controller was never attempted. Deriving the node
    from the identity path keeps both sides on one physical port, and site.json
    stays the documented override for hosts whose udev naming differs.
    """
    argv = launcher.build_argv("policy", controller_id=CONTROLLER,
                               body_control_run_id=CONTROLLER_RUN_ID,
                               stamp="20261015T160000Z")
    derived = {
        "left": launcher.SERIAL_BY_PATH + "/" + launcher.LEFT_ADAPTER_ID_PATH,
        "right": launcher.SERIAL_BY_PATH + "/" + launcher.RIGHT_ADAPTER_ID_PATH,
    }
    for side in ("left", "right"):
        port = argv[argv.index("--" + side + "-port") + 1]
        identity = argv[argv.index("--" + side + "-adapter-id-path") + 1]
        assert identity == derived[side].rpartition("/")[2]
        assert port == derived[side] == launcher.SERIAL_BY_PATH + "/" + identity
        # The agent verifies the bridge chip before it opens a hand, so the pin
        # has to name the adapter that is actually plugged in.
        assert argv[argv.index("--" + side + "-adapter-vid") + 1] == launcher.ADAPTER_VID
        assert argv[argv.index("--" + side + "-adapter-pid") + 1] == launcher.ADAPTER_PID


def test_archived_site_selects_confirmed_adapter_ports_and_preserves_hand_identity(monkeypatch):
    """Site overrides must reach both the opened node and its identity check."""
    site = json.loads((ROOT / "deploy/g1/deploy/site.json").read_text())
    monkeypatch.setattr(launcher, "settings", lambda: site)
    argv = launcher.build_argv("policy", controller_id=CONTROLLER,
                               body_control_run_id=CONTROLLER_RUN_ID,
                               stamp="20261029T170000Z")
    # Read-only SDK device-info queries established the physical handedness.
    expected_paths = {
        "left": "platform-3610000.xhci-usb-0:2.3.2:1.0",
        "right": "platform-3610000.xhci-usb-0:2.3.1:1.0",
    }
    expected_serials = {"left": "BCXTL1357J2500013", "right": "BCXTR1357J2500010"}
    for side, adapter_path in expected_paths.items():
        assert site[side + "_adapter_id_path"] == adapter_path
        assert site[side + "_port"] == launcher.SERIAL_BY_PATH + "/" + adapter_path
        for field in ("port", "adapter-id-path", "hand-serial"):
            assert argv[argv.index("--" + side + "-" + field) + 1] == site[
                side + "_" + field.replace("-", "_")]
        assert argv[argv.index("--" + side + "-hand-serial") + 1] == expected_serials[side]
        assert argv[argv.index("--" + side + "-adapter-vid") + 1] == "1a86"
        assert argv[argv.index("--" + side + "-adapter-pid") + 1] == "55d3"
        assert argv[argv.index("--" + side + "-slave-id") + 1] == (
            "126" if side == "left" else "127")


def test_robot_launcher_requires_the_shared_controller_id_in_policy_mode():
    with pytest.raises(ValueError):
        launcher.build_argv("policy")
    with pytest.raises(ValueError):
        launcher.build_argv("glove", controller_id=CONTROLLER)
    with pytest.raises(ValueError):
        launcher.build_argv("manual_test")


def test_robot_launcher_requires_the_body_controller_run_id_in_policy_mode():
    # Without the controller's own run id the agent would fault every heartbeat,
    # so the launcher must refuse instead of starting a chain that cannot arm.
    with pytest.raises(ValueError):
        launcher.build_argv("policy", controller_id=CONTROLLER)
    with pytest.raises(ValueError):
        launcher.build_argv("glove", body_control_run_id=CONTROLLER_RUN_ID)
    policy = launcher.build_argv("policy", controller_id=CONTROLLER, run_id=CONTROLLER_RUN_ID,
                                 body_control_run_id=CONTROLLER_RUN_ID)
    assert policy[policy.index("--run-id") + 1] == CONTROLLER_RUN_ID


def test_launcher_workspace_layout_is_self_contained():
    workspace = str(launcher.ROOT)
    assert launcher.WORKSPACE == workspace
    for path in (launcher.HAND_ROOT, launcher.VENV_PYTHON, launcher.CHECKOUT, launcher.RUN_ROOT):
        assert path.startswith(workspace + "/")
    assert launcher.VENV_PYTHON.endswith("/runtime/hand/venv/bin/python")
    assert launcher.CHECKOUT.endswith("/runtime/hand/revo2-sonic-integration")
    assert launcher.RUN_ROOT.endswith("/runtime/hand/runs")


def test_history_not_ready_tolerance_covers_the_contract_and_the_sensors():
    """Revo2 and the installed sensors raise different HistoryNotReady classes."""
    class ContractHistoryNotReady(Exception):
        pass

    class SensorHistoryNotReady(Exception):
        pass

    selection = types.SimpleNamespace(
        observation_module=lambda: types.SimpleNamespace(HistoryNotReady=ContractHistoryNotReady))
    both = stream_runtime.history_not_ready_types(selection, SensorHistoryNotReady)
    assert set(both) == {ContractHistoryNotReady, SensorHistoryNotReady}

    shared = types.SimpleNamespace(
        observation_module=lambda: types.SimpleNamespace(HistoryNotReady=SensorHistoryNotReady))
    assert stream_runtime.history_not_ready_types(shared, SensorHistoryNotReady) == (SensorHistoryNotReady,)
    # A stale-observation wait must be able to catch what the sensors raise.
    try:
        raise SensorHistoryNotReady("live measurements are not fresh")
    except both as caught:
        assert isinstance(caught, SensorHistoryNotReady)
    try:
        raise ContractHistoryNotReady("live history needs a full 1.5 seconds")
    except both as caught:
        assert isinstance(caught, ContractHistoryNotReady)


def test_staleness_tolerance_uses_the_receivers_row_hold_not_a_local_timer():
    """A stalled feed must not abort a run that the receiver still holds."""
    from md_wla_live_control import PACKET_LEASE_NS
    # The sender emits on a 50 Hz grid and the receiver holds the last row for 1 s
    # (kRowHoldSlack) within a 500 ms transport lease (kTransport); the body loop
    # therefore only stops building requests while stale, and lets plan expiry end
    # a run that is genuinely lost. No local staleness timer may abort earlier.
    assert PACKET_LEASE_NS == 500_000_000
    assert not hasattr(body_control, 'MAX_OBSERVATION_STALE_NS')
    assert not hasattr(body_control, 'stale_pause_allows')


def test_auto_hand_sequence_advances_arm_then_enable_without_typing():
    """--permit-hand-actuation is the consent; the interlock then runs itself."""
    class Sensors:
        def __init__(self, packet):
            self.latest_feedback = None if packet is None else (packet, 0)

    class Hands:
        def __init__(self):
            self.modes, self.mode = [], None

        def request_mode(self, mode, *, now_ns):
            # Mirror the real sender, which samples the clock itself: passing an
            # already-evaluated integer here is a TypeError on hardware, not a
            # harmless difference a permissive fake may hide.
            assert callable(now_ns), "now_ns must be a clock callable"
            now_ns()
            self.modes.append(mode)
            self.mode = mode

    agent = types.SimpleNamespace(accepted_mode="disarm", global_fault=False)
    source = types.SimpleNamespace(sensors=Sensors(agent))
    hands = Hands()
    assert body_control.auto_hand_sequence(hands, source, row_available=False) is None
    assert hands.modes == []
    assert body_control.auto_hand_sequence(hands, source, row_available=True) == "arm"
    # No second arm while the agent has not acknowledged, and no enable before it does.
    assert body_control.auto_hand_sequence(hands, source, row_available=True) is None
    agent.accepted_mode = "arm"
    assert body_control.auto_hand_sequence(hands, source, row_available=True) == "enable"
    assert hands.modes == ["arm", "enable"]
    assert body_control.auto_hand_sequence(hands, source, row_available=True) is None
    agent.global_fault = True
    with pytest.raises(body_control.BridgeError):
        body_control.auto_hand_sequence(hands, source, row_available=True)
    assert hands.modes == ["arm", "enable"]


def test_hand_command_session_is_not_a_sensor_identity():
    """Arming starts a command session; it must not look like a new hand source."""
    observations = load("md_wla_observations")

    def binding(recorded_session):
        return {"hand_session_id": recorded_session, "hand_agent_boot_id": "boot-1"}

    assert observations.accepted_hand_sessions(binding("none")) == frozenset({"none"})
    assert observations.accepted_hand_sessions(binding("none"), "a" * 32) == frozenset({"none", "a" * 32})
    # "none" is the agent's no-command-session state, not a different sensor, so it
    # stays accepted while this run's own command session is added to the recorded one.
    assert observations.accepted_hand_sessions(binding("b" * 32), "a" * 32) == frozenset({"b" * 32, "a" * 32, "none"})
    assert observations.accepted_hand_sessions(binding("b" * 32), "") == frozenset({"b" * 32, "none"})



def test_staleness_names_only_the_wires_that_delivered():
    """A run that ends on a stall must say which wire stalled, not just how long."""
    observations = load("md_wla_observations")

    class StubSensors(observations.R3SensorMixin):
        pass

    now = 10_000_000_000
    sensors = StubSensors()
    sensors.body = [(now - 12_000_000, None)]
    sensors.hands = [(now - 4_000_000, None, (now - 4_000_000, now - 9_000_000))]
    sensors.last_camera_ns = now - 2_500_000
    # Each age comes from that wire's own newest accepted sample; the hand age is
    # the newer of the two hands, matching how the camera anchor filter reads them.
    assert sensors.staleness(now) == {"camera_ms": 2.5, "body_ms": 12.0, "hands_ms": 4.0}

    silent = StubSensors()
    silent.body, silent.hands, silent.last_camera_ns = [], [], None
    assert silent.staleness(now) == {}


def test_observation_ages_is_optional_and_never_raises():
    """Reporting must never be the reason a body publisher fails."""
    now = 1

    class Named:
        def staleness(self, now_ns):
            assert now_ns == now
            return {"hands_ms": 2686.3}

    class Raising:
        def staleness(self, now_ns):
            raise RuntimeError("sensor unavailable")

    assert body_control.observation_ages(types.SimpleNamespace(sensors=Named()), now) == {"hands_ms": 2686.3}
    assert body_control.observation_ages(types.SimpleNamespace(), now) is None
    assert body_control.observation_ages(types.SimpleNamespace(sensors=object()), now) is None
    assert body_control.observation_ages(types.SimpleNamespace(sensors=Raising()), now) is None


def test_freshness_separates_a_silent_wire_from_a_busy_reader():
    """Receipts and accepted samples are different questions, so report both."""
    observations = load("md_wla_observations")

    class StubSensors(observations.R3SensorMixin):
        pass

    class Cache:
        packet = object()

        def __init__(self, received_ns):
            self.received_ns = received_ns

        def read(self, now_ns):
            return object()

    now = 5_000_000_000
    sensors = StubSensors()
    sensors.subscribers = {
        "camera": types.SimpleNamespace(last_received_ns=now - 30_000_000),
        "body": types.SimpleNamespace(last_received_ns=now - 40_000_000),
        "feedback": types.SimpleNamespace(last_received_ns=now - 50_000_000),
    }
    sensors.last_camera_ns = now - 10_000_000
    sensors.body = [(now - 20_000_000, None)]
    sensors.hands = [(now - 25_000_000, None, (now - 25_000_000, now - 26_000_000))]
    sensors.feedback_cache = Cache(now - 20_000_000)

    report = sensors.freshness(now)
    assert report["blocking"] == "none"
    assert report["camera_receipt_ms"] == 30.0 and report["camera_accepted_ms"] == 10.0
    assert report["hand_feedback_lease_ok"] is True

    # The same wire, twice: stale because we stopped accepting, then because the
    # hand command lease lapsed before the hand samples themselves aged out.
    sensors.last_camera_ns = now - 250_000_000
    assert sensors.freshness(now)["blocking"] == "camera"
    sensors.last_camera_ns = now - 10_000_000
    sensors.feedback_cache = None
    assert sensors.freshness(now)["blocking"] == "hand_feedback_lease"
    sensors.feedback_cache = Cache(now - 20_000_000)
    sensors.hands = []
    assert sensors.freshness(now)["blocking"] == "hands"


def test_the_richer_freshness_view_is_preferred_over_ages_alone():
    seen = []

    class Sensors:
        def freshness(self, now_ns):
            seen.append("freshness")
            return {"blocking": "body"}

        def staleness(self, now_ns):
            seen.append("staleness")
            return {"body_ms": 1.0}

    assert body_control.observation_ages(types.SimpleNamespace(sensors=Sensors()), 1) == {"blocking": "body"}
    assert seen == ["freshness"]


def test_enable_refuses_an_expired_row_unless_measured_hold_is_permitted():
    """An expired plan row must not be presented as a fresh hand command."""
    sender, _ = make_sender()
    sender.offer_row(row(0), now_ns=lambda: 1_000, valid_for_ns=100)
    with pytest.raises(body_control.BridgeError):
        sender.request_mode("enable", now_ns=lambda: 5_000)
    sender_hold, _ = make_sender(permit_measured_hold=True)
    sender_hold.offer_row(row(0), now_ns=lambda: 1_000, valid_for_ns=100)
    sender_hold.set_measured_hold_target(
        {"left": [0.4] * 6, "right": [0.6] * 6}, now_ns=lambda: 5_000)
    assert sender_hold.request_mode("enable", now_ns=lambda: 5_000)
    assert sender_hold.target_source == "measured_hold"


def test_measured_hold_enable_publishes_the_measured_positions():
    sender, zmq = make_sender(permit_measured_hold=True)
    sender.set_measured_hold_target({"left": [0.3] * 6, "right": [0.7] * 6},
                                    now_ns=lambda: 0)
    assert sender.request_mode("enable", now_ns=lambda: 0)
    packet = decode(zmq.sock.sent[-1])
    assert packet["mode"] == "enable"
    assert packet["hands"]["left"]["target"] == [0.3] * 6
    assert packet["hands"]["right"]["target"] == [0.7] * 6
    validate_command(packet)


def test_measured_hold_enable_needs_the_explicit_opt_in_and_normalized_values():
    sender, _ = make_sender()
    with pytest.raises(body_control.BridgeError):
        sender.set_measured_hold_target({"left": [0.3] * 6, "right": [0.7] * 6},
                                        now_ns=lambda: 0)
    sender, _ = make_sender(permit_measured_hold=True)
    for bad in ({"left": [0.3] * 6}, {"left": [0.3] * 6, "right": [0.7] * 5},
                {"left": [1.4] * 6, "right": [0.7] * 6},
                {"left": [float("nan")] * 6, "right": [0.7] * 6}):
        with pytest.raises(body_control.BridgeError):
            sender.set_measured_hold_target(bad, now_ns=lambda: 0)


def test_tick_holds_the_last_published_target_after_the_row_expires():
    """A missing Thor action stops the hands where they were; it does not replay."""
    heartbeat = 50_000_000
    row_valid = 300_000_000
    sender, zmq = make_sender()
    sender.offer_row(row(0, left=0.2, right=0.8), now_ns=lambda: 0, valid_for_ns=row_valid)
    assert sender.request_mode("enable", now_ns=lambda: 1)
    assert sender.target_source == "plan_row"
    # While the row is current the row values are renewed.
    sender.tick(now_ns=lambda: heartbeat)
    assert decode(zmq.sock.sent[-1])["hands"]["left"]["target"] == [0.2] * 6
    # After the row expires the held target is renewed instead, and it is
    # labelled as a hold rather than as a fresh model command.
    after_expiry = row_valid + heartbeat
    sender.tick(now_ns=lambda: after_expiry)
    packet = decode(zmq.sock.sent[-1])
    assert sender.target_source == "hold_last_target"
    assert packet["mode"] == "enable"
    assert packet["hands"]["left"]["target"] == [0.2] * 6
    assert packet["hands"]["right"]["target"] == [0.8] * 6
    # No row was re-offered, so nothing was invented.
    assert sender.last_row["index"] == 0


def test_tick_stops_renewing_when_no_hold_target_exists():
    sender, zmq = make_sender()
    sender.request_mode("arm", now_ns=lambda: 0)
    before = len(zmq.sock.sent)
    sender.mode = "enable"  # forced: an enable with neither row nor measured hold
    assert sender.tick(now_ns=lambda: 1_000_000) is None
    assert len(zmq.sock.sent) == before
