"""Local-only tests for the Revo2 live path: raw_state41 and revo2.command.v3.

No host, bundle weights or socket: the fake ZMQ module records what the sender
would publish, and packets use the pinned receiver contract in ``assets/``.
The stopped-service integration test additionally requires the md_wla runtime.
"""
import ast
import importlib.util
import inspect
import json
import os
from pathlib import Path
import struct
import sys
import types

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"
SCRIPTS = SRC / "md_wla_thor"
PINNED_CONTRACT_SOURCE = ROOT / "assets/agx-sonic-source-20261012-r1/revo2/src"

sys.path[:0] = [str(SRC), str(SCRIPTS), str(SRC / "md_wla_robot"),
                str(PINNED_CONTRACT_SOURCE)]


def load(name):
    path = (SRC / "md_wla_robot" / f"{name}.py"
            if name == "revo2_physical_agent_launcher" else SCRIPTS / f"{name}.py")
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


revo2 = load("md_wla_revo2_live")
body_control = load("md_wla_body_control")
stream_runtime = load("md_wla_stream_runtime")
launcher = load("revo2_physical_agent_launcher")

from revo2_control.sonic_agent_state import DualHandAgentState, MotorMeasurement  # noqa: E402
from revo2_control.sonic_contract import validate_command  # noqa: E402

SESSION = "0123456789abcdef0123456789abcdef"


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


def test_native_observation_descriptor_is_exact_and_stable():
    assert revo2.native_observation_contract() == {
        "schema": "md_wla.revo2.native_observation.v1",
        "contract": "revo2",
        "sides": ["left", "right"],
        "channels": ["thumb_flex", "thumb_opposition", "index", "middle", "ring", "pinky"],
        "units": "normalized_0_1",
        "state_field": "raw_state41",
    }


def test_native_identity_mapping_preserves_values_shape_side_and_read_only_result():
    mapping = revo2.NativeRevo2IdentityMapping(revo2.native_observation_contract())
    for side in ("left", "right"):
        values = [0.0, 0.125, 0.25, 0.5, 0.875, 1.0]
        result = mapping.map_feedback(side, values)
        assert result.shape == (6,) and result.dtype == np.float32
        np.testing.assert_array_equal(result, np.asarray(values, dtype=np.float32))
        assert result.flags.writeable is False
    assert mapping.observation_ready is True
    assert mapping.hand_commands_supported is False
    assert mapping.status == "sdk_normalized_identity"


@pytest.mark.parametrize("values", [
    [False, 0, 0, 0, 0, 0],
    [0, 0, 0, 0, 0, True],
    [0, 0, float("nan"), 0, 0, 0],
    [0, 0, float("inf"), 0, 0, 0],
    [-0.001, 0, 0, 0, 0, 0],
    [0, 0, 0, 0, 0, 1.001],
    [0, 0, 0, 0, 0],
])
def test_native_identity_mapping_rejects_bool_nonfinite_range_and_shape(values):
    mapping = revo2.NativeRevo2IdentityMapping(revo2.native_observation_contract())
    with pytest.raises(body_control.BridgeError):
        mapping.map_feedback("left", values)


def test_native_identity_mapping_rejects_wrong_side_schema_and_action_use():
    descriptor = revo2.native_observation_contract()
    tampered = dict(descriptor, units="radians")
    with pytest.raises(body_control.BridgeError, match="contract mismatch"):
        revo2.NativeRevo2IdentityMapping(tampered)
    mapping = revo2.NativeRevo2IdentityMapping(descriptor)
    with pytest.raises(body_control.BridgeError, match="invalid hand side"):
        mapping.map_feedback("both", [0.5] * 6)
    with pytest.raises(body_control.BridgeError, match="does not own hand commands"):
        mapping.map_action("left", [0.5] * 6)


def native_shadow_files(tmp_path, *, contract="revo2"):
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    calibration = tmp_path / "native.json"
    calibration.write_text(json.dumps(revo2.native_observation_contract()))
    profile = {
        "mode": "live_shadow",
        "policy": {"url": stream_runtime.MODEL_URL, "argv": None},
        "bundle": str(bundle),
        "calibration": str(calibration),
    }
    site = tmp_path / "site.json"
    site.write_text(json.dumps(profile))
    selection = types.SimpleNamespace(
        bundle_path=bundle.resolve(),
        contract=types.SimpleNamespace(name=contract, hand_mapping_module=None),
    )
    return site, selection


def install_shadow_runtime_stubs(monkeypatch):
    packages = ["md_wla", "md_wla.deploy", "md_wla.deploy.brainco"]
    for name in packages:
        module = types.ModuleType(name)
        module.__path__ = []
        monkeypatch.setitem(sys.modules, name, module)
    hand_mapping = types.ModuleType("md_wla.deploy.brainco.hand_mapping")
    hand_mapping.HandMapping = object
    live = types.ModuleType("md_wla.deploy.brainco.live")
    live.LiveSensors = object
    site = types.ModuleType("md_wla.deploy.brainco.site")
    site.validate_site_profile = lambda *_args, **_kwargs: None
    monkeypatch.setitem(sys.modules, hand_mapping.__name__, hand_mapping)
    monkeypatch.setitem(sys.modules, live.__name__, live)
    monkeypatch.setitem(sys.modules, site.__name__, site)
    return site


def test_shadow_source_dispatches_native_schema_only_to_revo2_with_binding(monkeypatch, tmp_path):
    install_shadow_runtime_stubs(monkeypatch)
    import md_wla_thor.md_wla_observations as md_wla_observations

    site, selection = native_shadow_files(tmp_path)
    captured = {}

    class Sensors:
        def start(self):
            captured["started"] = True

        def close(self):
            captured["closed"] = True

    def make_sensors(profile, mapping, binding, clock, **kwargs):
        captured.update(profile=profile, mapping=mapping, binding=binding, clock=clock,
                        kwargs=kwargs)
        return Sensors()

    monkeypatch.setattr(md_wla_observations, "make_r3_sensors", make_sensors)
    binding, clock = {"schema": "binding"}, object()
    source = stream_runtime.ShadowSource(
        site, selection=selection, observation_binding=binding, clock=clock)
    try:
        assert type(captured["mapping"]).__name__ == "NativeRevo2IdentityMapping"
        np.testing.assert_array_equal(
            captured["mapping"].map_feedback("left", [0.25] * 6),
            np.asarray([0.25] * 6, dtype=np.float32))
        assert captured["binding"] is binding and captured["clock"] is clock
        assert captured["started"] is True
        assert source.hand_mapping_status == "sdk_normalized_identity"
    finally:
        source.close()
    assert captured["closed"] is True


def test_shadow_source_native_schema_rejects_non_revo2_and_missing_binding(monkeypatch, tmp_path):
    install_shadow_runtime_stubs(monkeypatch)
    site, revo2_selection = native_shadow_files(tmp_path)
    with pytest.raises(body_control.BridgeError, match="explicit r3 binding"):
        stream_runtime.ShadowSource(site, selection=revo2_selection)
    brainco = types.SimpleNamespace(
        bundle_path=revo2_selection.bundle_path,
        contract=types.SimpleNamespace(name="brainco", hand_mapping_module="legacy"),
    )
    with pytest.raises(body_control.BridgeError, match="require the Revo2 model contract"):
        stream_runtime.ShadowSource(
            site, selection=brainco, observation_binding={}, clock=object())


@pytest.mark.parametrize("mode", ["disarm", "arm", "hold", "stop"])
def test_non_enable_modes_never_carry_a_motor_target(mode):
    packet = revo2.command_packet(mode, session_id=SESSION, seq=0,
                                  control_frame_index=0, sender_monotonic_ns=1)
    checked = validate_command(packet)
    assert checked.mode == mode and checked.source == "policy" and checked.lease_ms == 200
    for side in ("left", "right"):
        assert packet["hands"][side]["valid"] is False
        assert packet["hands"][side]["target"] == [0.0] * 6


def test_enable_carries_both_hand_targets_in_the_pinned_wire_form():
    targets = {"left": [0.1] * 6, "right": [0.9] * 6}
    packet = revo2.command_packet("enable", session_id=SESSION, seq=7,
                                  control_frame_index=11, sender_monotonic_ns=5, targets=targets)
    checked = validate_command(packet)
    assert checked.control_frame_index == 11 and checked.seq == 7
    assert checked.actuated_sides == ("left", "right")
    assert "controller_id" not in packet
    assert packet["hands"]["left"]["source_frame_index"] == 11
    assert packet["hands"]["right"]["target"] == [0.9] * 6


def test_command_packet_refuses_unsafe_or_incomplete_inputs():
    common = dict(session_id=SESSION, seq=0,
                  control_frame_index=0, sender_monotonic_ns=1)
    with pytest.raises(body_control.BridgeError):
        revo2.command_packet("enable", **common)
    with pytest.raises(body_control.BridgeError):
        revo2.command_packet("hold", **common, targets={"left": [0.0] * 6, "right": [0.0] * 6})
    with pytest.raises(body_control.BridgeError):
        revo2.command_packet("arm", **{**common, "session_id": "not-hex"})
    with pytest.raises(body_control.BridgeError):
        revo2.command_packet("arm", **{**common, "seq": -1})
    assert "controller_id" not in inspect.signature(revo2.command_packet).parameters
    assert "controller_id" not in inspect.signature(
        revo2.Revo2HandCommandSender
    ).parameters


def test_pinned_receiver_contract_rejects_a_tampered_packet():
    packet = revo2.command_packet("enable", session_id=SESSION, seq=1,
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
    legacy_id = json.loads(json.dumps(packet))
    legacy_id["controller_id"] = "sender-a"
    with pytest.raises(Exception):
        validate_command(legacy_id)


def test_receiver_tracks_session_without_controller_identity_state():
    state = DualHandAgentState(
        command_schema="revo2.command.v3",
        expected_command_lease_ms=200,
        expected_source="policy",
    )
    arm = revo2.command_packet(
        "arm",
        session_id=SESSION,
        seq=0,
        control_frame_index=0,
        sender_monotonic_ns=1,
    )
    state.ingest(arm, received_monotonic_ns=1)
    assert state.accepted_mode == "arm"

    enable = revo2.command_packet(
        "enable",
        session_id=SESSION,
        seq=1,
        control_frame_index=3,
        sender_monotonic_ns=2,
        targets={"left": [0.25] * 6, "right": [0.75] * 6},
    )
    state.ingest(enable, received_monotonic_ns=2)
    assert state.accepted_mode == "enable"
    assert state.session_id == SESSION
    assert not hasattr(state, "controller_id")
    assert state.left.pending_seq == state.right.pending_seq == 1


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


def test_sender_publishes_a_fresh_row_without_an_operator_mode_handshake():
    sender, zmq = make_sender()
    sender.tick(now_ns=lambda: 0)
    assert sender.offer_row(row(0), now_ns=lambda: 0) is True
    packet = decode(zmq.sock.sent[-1])
    assert packet["mode"] == "enable" and sender.mode == "enable"
    assert packet["hands"]["left"]["target"] == [0.2] * 6
    assert sender.sent_packets == 1


def test_sender_refuses_a_bind_that_is_not_its_own_explicit_endpoint():
    # A wired link changes the address, so another explicit IPv4 is legitimate;
    # the properties that must hold are: no name/wildcard, no other wire's port.
    wired = revo2.Revo2HandCommandSender(
        "tcp://10.42.0.2:5560",
        session_id=SESSION,
        permit_actuation=True,
        zmq_module=FakeZMQ(),
    )
    assert wired.endpoint == "tcp://10.42.0.2:5560"
    for endpoint in ("tcp://0.0.0.0:5560", "tcp://robot.local:5560",
                     "tcp://192.168.103.188:5556",
                     "tcp://192.168.103.188:not-a-port", "tcp://192.168.103.188:18077"):
        with pytest.raises(body_control.BridgeError):
            revo2.Revo2HandCommandSender(
                endpoint,
                session_id=SESSION,
                permit_actuation=True,
                zmq_module=FakeZMQ(),
            )
    with pytest.raises(body_control.BridgeError):
        revo2.Revo2HandCommandSender(
            revo2.COMMAND_ENDPOINT,
            session_id=SESSION,
            permit_actuation=False,
            zmq_module=FakeZMQ(),
        )
    with pytest.raises(body_control.BridgeError):
        revo2.Revo2HandCommandSender(
            revo2.COMMAND_ENDPOINT,
            session_id="",
            permit_actuation=True,
            zmq_module=FakeZMQ(),
        )


def test_compatibility_modes_do_not_authorize_or_restore_model_targets():
    sender, zmq = make_sender()
    assert sender.request_mode("arm", now_ns=lambda: 10)
    assert sender.request_mode("hold", now_ns=lambda: 11) is not None
    with pytest.raises(body_control.BridgeError):
        sender.request_mode("enable", now_ns=lambda: 12)
    assert sender.offer_row(row(0), now_ns=lambda: 13) is True
    assert sender.sent_by_mode == {"arm": 1, "hold": 1, "enable": 1}
    packets = [decode(p) for p in zmq.sock.sent]
    assert [p["mode"] for p in packets] == ["arm", "hold", "enable"]
    assert [p["seq"] for p in packets] == [0, 1, 2]
    assert packets[-1]["hands"]["left"]["target"] == [0.2] * 6
    assert packets[-1]["hands"]["right"]["target"] == [0.8] * 6
    for packet in packets:
        validate_command(packet)


def test_offer_row_publishes_each_new_target_directly_and_only_once():
    sender, zmq = make_sender()
    sender.request_mode("arm", now_ns=lambda: 0)
    first = row(1)
    assert sender.offer_row(first, now_ns=lambda: 1) is True
    assert sender.offer_row(first, now_ns=lambda: 2) is None
    assert len(zmq.sock.sent) == 2  # compatibility arm plus one model row
    assert sender.offer_row(row(2, left=0.9, right=0.1), now_ns=lambda: 3) is True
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


def test_tick_never_renews_arm_or_model_targets_as_fresh_commands():
    sender, zmq = make_sender()
    sender.request_mode("arm", now_ns=lambda: 0)
    assert len(zmq.sock.sent) == 1
    assert sender.tick(now_ns=lambda: revo2.HEARTBEAT_NS) is None
    assert len(zmq.sock.sent) == 1
    sender.offer_row(row(0), now_ns=lambda: revo2.HEARTBEAT_NS + 1)
    before = len(zmq.sock.sent)
    assert sender.tick(now_ns=lambda: revo2.HEARTBEAT_NS * 2) is None
    assert len(zmq.sock.sent) == before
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


def test_saturated_queue_drops_a_packet_without_tick_retrying_it():
    sender, zmq = make_sender(FakeZMQ(fail_send=True))
    assert sender.request_mode("arm", now_ns=lambda: 0) is False
    assert sender.sent_packets == 0 and sender.sent_by_mode == {}
    assert sender.dropped_packets == 1 and sender.last_send_error
    sender.tick(now_ns=lambda: 0)
    sender.tick(now_ns=lambda: revo2.HEARTBEAT_NS)
    assert sender.dropped_packets == 1
    assert sender.seq == 0  # a dropped packet never advances the wire sequence


def test_hand_mode_requests_do_not_use_agent_feedback_as_authorization():
    class Sensors:
        def __init__(self, packet):
            self.latest_feedback = None if packet is None else (packet, 0)

    class Hands:
        def __init__(self):
            self.modes = []

        def request_mode(self, mode, *, now_ns):
            assert callable(now_ns)
            self.modes.append(mode)

    agent_packet = types.SimpleNamespace(accepted_mode="disarm", global_fault=False)
    source = types.SimpleNamespace(sensors=Sensors(agent_packet))
    hands = Hands()
    accepted, detail = body_control.request_hand_mode(hands, source, "enable", now_ns=lambda: 0)
    assert accepted is True and "accepted_mode=disarm" in detail
    agent_packet.global_fault = True
    accepted, detail = body_control.request_hand_mode(hands, source, "stop", now_ns=lambda: 0)
    assert accepted is True and "fault=True" in detail
    assert hands.modes == ["enable", "stop"]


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


def test_robot_launcher_is_source_neutral_and_body_independent():
    argv = launcher.build_argv(stamp="20261015T160000Z")
    for removed in ('--command-source', '--expected-command-source', '--native-sonic-body',
                    '--body-control-endpoint', '--expected-body-control-source', '--controller-id'):
        assert removed not in argv
    assert argv[argv.index('--command-endpoint') + 1] == 'tcp://127.0.0.1:5560'
    assert '--permit-actuation' in argv and '--owner-stdin' in argv
    assert argv[argv.index('--shutdown-timeout-ms') + 1] == '5000'
    assert argv[argv.index('--expected-command-lease-ms') + 1] == '200'
    assert argv[argv.index('--run-id') + 1] == 'physical-service-20261015T160000Z'
    assert argv[argv.index('--run-dir') + 1] == launcher.RUN_ROOT + '/physical-service-20261015T160000Z'
    assert '--checkout-root' not in argv and '--expected-checkout-commit' not in argv
    assert launcher.CHECKOUT in argv and argv[0] == launcher.VENV_PYTHON
    assert 'UNIFIED_EXECUTOR_VERSION' in launcher.BOOTSTRAP


def test_hand_serial_node_names_the_adapter_the_agent_is_told_to_verify():
    """The node this launcher opens and the identity the agent checks must agree.

    A kernel or hub change can rename a by-path node, adding or dropping a
    "-portN" suffix. While the node was hardcoded, that rename only surfaced at
    runtime: the agent's preflight refused to start with "left adapter path does
    not exist", and the body controller was never attempted. Deriving the node
    from the identity path keeps both sides on one physical port, and site.json
    stays the documented override for hosts whose udev naming differs.
    """
    argv = launcher.build_argv(stamp="20261015T160000Z")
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
    argv = launcher.build_argv(stamp="20261029T170000Z")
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


def test_robot_launcher_has_no_controller_id_configuration_surface():
    assert "controller_id" not in inspect.signature(launcher.build_argv).parameters
    assert '--controller-id' not in launcher.build_argv()
    with pytest.raises(TypeError):
        launcher.build_argv('glove')


def test_physical_agent_has_no_controller_id_configuration_surface():
    source_path = (
        PINNED_CONTRACT_SOURCE
        / "revo2_control"
        / "sonic_physical_agent.py"
    )
    source = source_path.read_text()
    module = ast.parse(source)
    config = next(
        node
        for node in module.body
        if isinstance(node, ast.ClassDef) and node.name == "PhysicalAgentConfig"
    )
    fields = {
        node.target.id
        for node in config.body
        if isinstance(node, ast.AnnAssign)
        and isinstance(node.target, ast.Name)
    }
    assert "controller_id" not in fields
    assert "--controller-id" not in source
    assert "controller_id" not in source


def test_robot_launcher_rejects_old_body_pairing_and_nonlocal_input():
    with pytest.raises(TypeError):
        launcher.build_argv(body_control_run_id=CONTROLLER_RUN_ID)
    with pytest.raises(ValueError):
        launcher.build_argv(command_endpoint_value='tcp://192.168.123.79:5560')
    argv = launcher.build_argv(run_id='independent-hand-run')
    assert argv[argv.index('--run-id') + 1] == 'independent-hand-run'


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


def test_body_control_has_no_automatic_arm_enable_handshake():
    assert not hasattr(body_control, "auto_hand_sequence")
    sender, zmq = make_sender()
    assert sender.offer_row(row(0), now_ns=lambda: 0) is True
    assert [decode(packet)["mode"] for packet in zmq.sock.sent] == ["enable"]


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



def test_startup_hand_discovery_does_not_require_measurements_ready(monkeypatch):
    import sys
    start = load("md_wla_thor_start")

    class Packet:
        session_id = "relay"
        agent_boot_id = "boot"
        agent_monotonic_ns = 100

    packet = Packet()
    hand = types.SimpleNamespace(measured_agent_monotonic_ns=99,
                                 measurement_valid=False, fault="not-ready")
    monkeypatch.setitem(sys.modules, "revo2_control.sonic_contract", types.SimpleNamespace(
        ContractError=ValueError, TopologyFeedbackPacket=Packet,
        validate_feedback=lambda raw: raw,
        feedback_hand=lambda packet, side: hand))
    assert start.checked_hands(packet) == {
        "hand_session_id": "relay", "hand_agent_boot_id": "boot"}
    with pytest.raises(start.BridgeError, match="must be a topology packet"):
        start.checked_hands(object())
    hand.measured_agent_monotonic_ns = packet.agent_monotonic_ns - start.MAX_AGE_NS
    with pytest.raises(start.BridgeError, match="stale at its source"):
        start.checked_hands(packet)


def test_feedback_poll_accepts_new_session_and_boot(monkeypatch):
    observations = load("md_wla_observations")

    class Packet:
        def __init__(self, session, boot):
            self.session_id, self.agent_boot_id = session, boot

    class Cache:
        def __init__(self, session, boot):
            self.session_id, self.agent_boot_id = session, boot

        def accept(self, packet, *, received_ns):
            return True

    import sys
    modules = {
        "gear_sonic.camera.sensor_server": types.SimpleNamespace(ImageMessageSchema=object),
        "md_wla.deploy.brainco.live": types.SimpleNamespace(raw_state_from_feedback=None),
        "md_wla.deploy.brainco.transport": types.SimpleNamespace(FeedbackCache=Cache),
        "revo2_control.sonic_contract": types.SimpleNamespace(
            ContractError=ValueError, TopologyFeedbackPacket=Packet,
            validate_feedback=lambda raw: raw,
            feedback_hand=lambda packet, side: types.SimpleNamespace(measured_agent_monotonic_ns=1)),
    }
    for name, module in modules.items():
        monkeypatch.setitem(sys.modules, name, module)
    sensors = observations.R3SensorMixin()
    sensors.binding = {"robot_boot_id": "robot", "hand_agent_boot_id": "old-boot"}
    sensors.accepted_hand_sessions = frozenset({"none"})
    sensors.clock_map = types.SimpleNamespace(require=lambda *args: None)
    sensors._time = lambda stamp, *args: stamp
    sensors.hands = []
    sensors.feedback_cache = None
    silent = types.SimpleNamespace(poll=lambda: None, last_received_ns=1)
    sensors.subscribers = {"body": silent, "camera": silent}
    previous_cache = None
    for packet in (Packet("relay-a", "old-boot"), Packet("relay-b", "old-boot"),
                   Packet("relay-b", "new-boot")):
        sensors.subscribers["feedback"] = types.SimpleNamespace(
            poll=lambda: packet, last_received_ns=1)
        sensors.poll()
        assert sensors.feedback_cache is not previous_cache
        assert sensors.feedback_cache.session_id == packet.session_id
        assert sensors.feedback_cache.agent_boot_id == packet.agent_boot_id
        previous_cache = sensors.feedback_cache
    assert len(sensors.hands) == 3
    sensors.subscribers["feedback"] = types.SimpleNamespace(
        poll=lambda: object(), last_received_ns=1)
    with pytest.raises(observations.BridgeError, match="must be a topology packet"):
        sensors.poll()


def test_stopped_service_feedback_uses_real_runtime_cache(monkeypatch):
    transport = pytest.importorskip("md_wla.deploy.brainco.transport")
    from md_wla.deploy.brainco.hand_mapping import hand_state_from_feedback
    from revo2_control.sonic_contract import validate_feedback

    observations = load("md_wla_observations")
    monkeypatch.setitem(sys.modules, "gear_sonic.camera.sensor_server",
                        types.SimpleNamespace(ImageMessageSchema=object))
    monkeypatch.setitem(sys.modules, "md_wla.deploy.brainco.live",
                        types.SimpleNamespace(raw_state_from_feedback=None))

    def wire(session, boot, seq, stamp):
        hands = {}
        for side, value in (("left", 0.2), ("right", 0.7)):
            hands[side] = dict(
                state="stopped", last_received_seq=0, last_applied_seq=0,
                last_applied_control_frame_index=0, received_agent_monotonic_ns=stamp-2,
                applied_agent_monotonic_ns=stamp-2, requested=[0.9]*6, applied=[0.8]*6,
                clipped_mask=[False]*6, position_raw=[int(value*1000)]*6,
                position_norm=[value]*6, speed_raw=[0]*6, current_raw=[0]*6,
                motor_state=[0]*6, measured_agent_monotonic_ns=stamp-1,
                valid=False, fault="", reject_reason="command_lease_expired")
        return dict(schema="revo2.feedback.v3", session_id=session, agent_boot_id=boot,
                    feedback_seq=seq, agent_monotonic_ns=stamp, accepted_mode="stop",
                    last_mode_seq=0, lease_valid=False, lease_remaining_ms=0,
                    mode_reject_reason="command_lease_expired", global_fault="",
                    actuated_sides=["left", "right"], hands=hands)

    sensors = observations.R3SensorMixin()
    sensors.binding = {"robot_boot_id": "robot", "hand_agent_boot_id": "initial"}
    sensors.clock_map = types.SimpleNamespace(require=lambda *args: None)
    sensors._time = lambda stamp, *args: stamp
    sensors.hands = []
    sensors.feedback_cache = None
    silent = types.SimpleNamespace(poll=lambda: None, last_received_ns=1)
    sensors.subscribers = {"body": silent, "camera": silent}
    for index, (session, boot) in enumerate((("relay-a", "boot-a"),
                                            ("relay-b", "boot-a"),
                                            ("relay-b", "boot-b"))):
        raw = wire(session, boot, 0, 1_000_000_000 + index*20_000_000)
        received = raw["agent_monotonic_ns"] + 1
        sensors.subscribers["feedback"] = types.SimpleNamespace(
            poll=lambda: raw, last_received_ns=received)
        sensors.poll()
        assert isinstance(sensors.feedback_cache, transport.FeedbackCache)
        assert sensors.feedback_cache.read(received) == validate_feedback(raw)
        assert len(sensors.hands) == index+1
        assert sensors.hands[-1][2] == (raw["agent_monotonic_ns"]-1,)*2
        mapping = types.SimpleNamespace(map_feedback=lambda side, values: np.asarray(values))
        left, right = hand_state_from_feedback(sensors.hands[-1][1], mapping)
        np.testing.assert_allclose(left, [0.2]*6)
        np.testing.assert_allclose(right, [0.7]*6)
        # A duplicate cannot append another measurement or renew the cache.
        sensors.subscribers["feedback"].last_received_ns += 1
        sensors.poll()
        assert len(sensors.hands) == index+1
        assert sensors.feedback_cache.received_ns == received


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


def test_tick_stops_once_after_the_last_model_row_expires():
    row_valid = 300_000_000
    sender, zmq = make_sender()
    sender.offer_row(row(0, left=0.2, right=0.8), now_ns=lambda: 0,
                     valid_for_ns=row_valid)
    assert sender.target_source == "plan_row"
    assert sender.tick(now_ns=lambda: row_valid - 1) is None
    assert [decode(packet)["mode"] for packet in zmq.sock.sent] == ["enable"]
    assert sender.tick(now_ns=lambda: row_valid) == row_valid
    assert [decode(packet)["mode"] for packet in zmq.sock.sent] == ["enable", "stop"]
    assert sender.last_row is None and sender.held_targets is None
    assert sender.target_source is None and sender.row_deadline_ns is None
    assert sender.tick(now_ns=lambda: row_valid * 2) is None
    assert len(zmq.sock.sent) == 2


def test_tick_stops_renewing_when_no_hold_target_exists():
    sender, zmq = make_sender()
    sender.request_mode("arm", now_ns=lambda: 0)
    before = len(zmq.sock.sent)
    sender.mode = "enable"  # forced: an enable with neither row nor measured hold
    assert sender.tick(now_ns=lambda: 1_000_000) is None
    assert len(zmq.sock.sent) == before
