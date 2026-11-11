"""Offline tests for additive feedback capabilities across installed core versions."""
import ast
import copy
import json
from pathlib import Path
import sys
import types

import pytest


ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"
sys.path.insert(0, str(SRC))

from md_wla_thor import feedback_contract_compat as compat  # noqa: E402
from md_wla_thor import md_wla_observations as observations  # noqa: E402
from md_wla_thor import md_wla_thor_start as thor_start  # noqa: E402


class ContractError(ValueError):
    pass


def install_contract(monkeypatch, validate, **members):
    module = types.ModuleType("revo2_control.sonic_contract")
    module.ContractError = ContractError
    module.validate_feedback = validate
    for name, value in members.items():
        setattr(module, name, value)
    package = types.ModuleType("revo2_control")
    package.__path__ = []
    package.sonic_contract = module
    monkeypatch.setitem(sys.modules, "revo2_control", package)
    monkeypatch.setitem(sys.modules, module.__name__, module)
    return module


def feedback(**changes):
    packet = {
        "schema": "revo2.feedback.v3",
        "agent_boot_id": "boot-a",
        "session_id": "none",
        "feedback_seq": 3,
        "agent_monotonic_ns": 1_000,
        "capabilities": {"direct_enable": True, "body_control_interlock": False},
    }
    packet.update(changes)
    return packet


def legacy_validator(calls, parsed_factory=lambda raw: types.SimpleNamespace(**raw)):
    def validate(raw, **kwargs):
        calls.append((raw, kwargs))
        if "capabilities" in raw:
            raise ContractError("feedback fields invalid: unknown=['capabilities']")
        return parsed_factory(raw)
    return validate


def test_legacy_core_gets_only_a_caps_free_copy_and_kwargs_are_forwarded(monkeypatch):
    calls = []
    install_contract(monkeypatch, legacy_validator(calls))
    raw = feedback()
    original = copy.deepcopy(raw)

    parsed = compat.validate_feedback(
        raw, previous_agent_boot_id="boot-a", previous_feedback_seq=2)

    assert parsed.feedback_seq == 3
    assert raw == original
    assert len(calls) == 2
    assert calls[0][0] is raw and "capabilities" in calls[0][0]
    assert calls[1][0] is not raw and "capabilities" not in calls[1][0]
    expected = {"previous_agent_boot_id": "boot-a", "previous_feedback_seq": 2}
    assert calls[0][1] == calls[1][1] == expected


def test_new_core_preserves_capabilities_packet_and_input(monkeypatch):
    calls = []

    def validate(raw, **kwargs):
        calls.append((raw, kwargs))
        return types.SimpleNamespace(**raw)

    install_contract(monkeypatch, validate)
    raw = feedback(capabilities={"future_capability": True})
    original = copy.deepcopy(raw)
    parsed = compat.validate_feedback(raw, previous_feedback_seq=1)

    assert parsed.capabilities == {"future_capability": True}
    assert raw == original
    assert calls == [(raw, {"previous_feedback_seq": 1})]
    assert calls[0][0] is raw


@pytest.mark.parametrize("capabilities", [{}, {"one": True, "two": False}])
def test_optional_capabilities_allow_empty_or_named_boolean_dictionary(
        monkeypatch, capabilities):
    calls = []
    install_contract(monkeypatch, legacy_validator(calls))
    raw = feedback(capabilities=capabilities)
    compat.validate_feedback(raw)
    assert len(calls) == 2


@pytest.mark.parametrize("capabilities", [
    None,
    [],
    {"": True},
    {1: True},
    {"one": 1},
    {"one": None},
])
def test_capabilities_reject_non_dictionary_names_or_non_boolean_values(
        monkeypatch, capabilities):
    install_contract(monkeypatch, lambda raw, **kwargs: pytest.fail("core was called"))
    with pytest.raises(ContractError, match="nonempty names to booleans"):
        compat.validate_feedback(feedback(capabilities=capabilities))


@pytest.mark.parametrize("message,kwargs", [
    ("feedback fields invalid: missing=['hands'] unknown=['capabilities']", {}),
    ("feedback agent_monotonic_ns must be finite", {}),
    ("feedback position_norm outside [0,1]", {}),
    ("feedback fields invalid: unknown=['capabilities', 'future']", {}),
    ("feedback sequence did not advance", {
        "previous_agent_boot_id": "boot-a", "previous_feedback_seq": 3}),
])
def test_non_caps_core_errors_are_never_swallowed(monkeypatch, message, kwargs):
    calls = []

    def reject(raw, **received_kwargs):
        calls.append((raw, received_kwargs))
        raise ContractError(message)

    install_contract(monkeypatch, reject)
    with pytest.raises(ContractError, match=".*") as caught:
        compat.validate_feedback(feedback(future=True), **kwargs)
    assert str(caught.value) == message
    assert len(calls) == 1 and calls[0][1] == kwargs


def test_feedback_without_capabilities_uses_original_core_packet(monkeypatch):
    raw = feedback()
    del raw['capabilities']
    parsed = object()
    calls = []

    def validate(envelope, **kwargs):
        calls.append(envelope)
        return parsed

    install_contract(monkeypatch, validate)
    assert compat.validate_feedback(raw) is parsed
    assert len(calls) == 1 and calls[0] is raw


@pytest.mark.parametrize('message', [
    "feedback fields invalid: missing=['hands']",
    'feedback position_norm outside [0,1]',
    'feedback sequence did not advance',
    "hand fields invalid: unknown=['future']",
])
def test_fallback_still_propagates_core_validation_failure(monkeypatch, message):
    calls = []

    def validate(raw, **kwargs):
        calls.append(raw)
        if 'capabilities' in raw:
            raise ContractError("feedback fields invalid: unknown=['capabilities']")
        raise ContractError(message)

    install_contract(monkeypatch, validate)
    raw = feedback()
    with pytest.raises(ContractError) as caught:
        compat.validate_feedback(raw)
    assert str(caught.value) == message
    assert len(calls) == 2
    assert 'capabilities' in raw


def test_startup_discovery_accepts_capabilities_through_the_actual_route(monkeypatch):
    class Packet:
        def __init__(self, raw):
            self.__dict__.update(raw)

    calls = []
    hand = types.SimpleNamespace(measured_agent_monotonic_ns=999)
    install_contract(
        monkeypatch,
        legacy_validator(calls, Packet),
        TopologyFeedbackPacket=Packet,
        feedback_hand=lambda packet, side: hand,
    )
    raw = feedback()

    assert thor_start.checked_hands(raw) == {
        "hand_session_id": "none", "hand_agent_boot_id": "boot-a"}
    assert len(calls) == 2
    assert raw["capabilities"]["direct_enable"] is True


def test_bound_polling_and_cache_accept_parsed_caps_packet_without_accept_wire(
        monkeypatch):
    class Packet:
        def __init__(self, raw):
            self.__dict__.update(raw)

    class Cache:
        instances = []

        def __init__(self, session_id, agent_boot_id):
            self.session_id = session_id
            self.agent_boot_id = agent_boot_id
            self.accepted = []
            Cache.instances.append(self)

        def accept(self, packet, *, received_ns):
            assert isinstance(packet, Packet)
            self.accepted.append((packet, received_ns))
            return True

    calls = []
    install_contract(
        monkeypatch,
        legacy_validator(calls, Packet),
        TopologyFeedbackPacket=Packet,
        feedback_hand=lambda packet, side: types.SimpleNamespace(
            measured_agent_monotonic_ns=packet.agent_monotonic_ns - 1),
    )
    monkeypatch.setitem(
        sys.modules, "gear_sonic.camera.sensor_server",
        types.SimpleNamespace(ImageMessageSchema=object))
    monkeypatch.setitem(
        sys.modules, "md_wla.deploy.brainco.live",
        types.SimpleNamespace(raw_state_from_feedback=None))
    monkeypatch.setitem(
        sys.modules, "md_wla.deploy.brainco.transport",
        types.SimpleNamespace(FeedbackCache=Cache))

    raw = feedback()
    received_ns = 2_000
    feedback_subscriber = types.SimpleNamespace(
        poll=lambda: raw, last_received_ns=received_ns)
    silent = types.SimpleNamespace(poll=lambda: None, last_received_ns=0)
    sensors = observations.R3SensorMixin()
    sensors.binding = {"robot_boot_id": "robot"}
    sensors.clock_map = types.SimpleNamespace(require=lambda *_args: None)
    sensors._time = lambda stamp, *_args: stamp
    sensors.feedback_cache = None
    sensors.hands = []
    sensors.subscribers = {
        "feedback": feedback_subscriber, "body": silent, "camera": silent}

    sensors.poll()

    cache = Cache.instances[-1]
    assert cache.accepted == [(sensors.latest_feedback[0], received_ns)]
    assert sensors.latest_feedback[0].feedback_seq == raw["feedback_seq"]
    assert len(sensors.hands) == 1
    assert not hasattr(cache, "accept_wire")
    assert raw["capabilities"] == {
        "direct_enable": True, "body_control_interlock": False}


def test_unbound_live_sensor_factory_adapts_envelope_and_delegates_subscriber(
        monkeypatch):
    raw = feedback()
    calls = []
    install_contract(monkeypatch, legacy_validator(calls))

    class Subscriber:
        def __init__(self):
            self.last_received_ns = 777
            self.closed = False

        def poll(self):
            return raw

        def alive(self):
            return "live"

        def close(self):
            self.closed = True

    subscriber = Subscriber()

    class LiveSensors:
        def __init__(self, profile, mapping):
            self.profile = profile
            self.mapping = mapping
            self.subscribers = {"feedback": subscriber}
            self.started = False

        def start(self):
            self.started = True
            return "started"

        def poll(self):
            self.seen_feedback = self.subscribers["feedback"].poll()
            return self.seen_feedback

        def close(self):
            self.subscribers["feedback"].close()

    live = types.ModuleType("md_wla.deploy.brainco.live")
    live.LiveSensors = LiveSensors
    monkeypatch.setitem(sys.modules, live.__name__, live)

    profile, mapping = {"mode": "live_shadow"}, object()
    sensors = compat.make_compatible_live_sensors(profile, mapping)
    assert isinstance(sensors, LiveSensors)
    assert sensors.profile is profile and sensors.mapping is mapping
    assert sensors.start() == "started"
    adapted = sensors.subscribers["feedback"]
    assert adapted.last_received_ns == 777
    assert adapted.alive() == "live"

    envelope = sensors.poll()
    assert envelope == {key: value for key, value in raw.items()
                        if key != "capabilities"}
    assert raw["capabilities"]["direct_enable"] is True
    sensors.close()
    assert subscriber.closed is True


def test_passive_probe_imports_compat_validator_and_keeps_sequence_kwargs():
    path = SRC / "md_wla_thor" / "md_wla_passive_sensors_r1.py"
    tree = ast.parse(path.read_text())
    imports = {
        node.module: {alias.name for alias in node.names}
        for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)
    }
    assert "validate_feedback" in imports["md_wla_thor.feedback_contract_compat"]
    assert "validate_feedback" not in imports["revo2_control.sonic_contract"]
    calls = [node for node in ast.walk(tree)
             if isinstance(node, ast.Call)
             and isinstance(node.func, ast.Name)
             and node.func.id == "validate_feedback"]
    assert len(calls) == 1
    assert {keyword.arg for keyword in calls[0].keywords} == {
        "previous_agent_boot_id", "previous_feedback_seq"}


def test_thor_delivery_manifest_packages_feedback_compat_runtime():
    manifest = json.loads((ROOT / "deploy" / "manifests" / "thor.json").read_text())
    records = [entry for entry in manifest["entries"]
               if entry["source"] == "src/md_wla_thor/feedback_contract_compat.py"]
    assert records == [{
        "destination": "lib/md_wla_thor/feedback_contract_compat.py",
        "required": True,
        "role": "runtime",
        "source": "src/md_wla_thor/feedback_contract_compat.py",
    }]
    assert (ROOT / records[0]["source"]).is_file()
