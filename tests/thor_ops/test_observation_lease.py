"""Local-only: the configurable observation lease.

The installed LiveSensors hard-codes a 200 ms lease on camera, body, hands and
hand feedback. This deployment makes that limit explicit because the robot-Thor
link delivers the same packets in bursts (measured 2026-10-19: identical counts on
both wires, arrival gaps up to 387 ms), and a burst ended the run with
``active plan expired`` instead of a measurement fault. These tests pin that the
default is unchanged and that a relaxed limit never skips a wire.

No host, socket, model or serial device is touched.
"""
import importlib.util
from pathlib import Path
import sys
import time

import pytest


ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))


def load(name):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


observations = load("md_wla_observations")


class Clock:
    def require(self, now_ns, boot_id):
        return None


class Stub(observations.R3SensorMixin):
    pass


def build(limit_ms, *, camera_ms=10, body_ms=10, hands_ms=10, feedback_ms=10, hold_ms=0):
    now = time.monotonic_ns()
    stub = Stub()
    stub.observation_limit_ns = limit_ms * 1_000_000
    stub.hand_hold_ns = hold_ms * 1_000_000
    stub.clock_map = Clock()
    stub.binding = {"robot_boot_id": "x"}
    stub.last_camera_ns = now - camera_ms * 1_000_000
    stub.body = [(now - body_ms * 1_000_000, None)]
    hand_stamp = now - hands_ms * 1_000_000
    stub.hands = [(hand_stamp, None, (hand_stamp, hand_stamp))]

    class Cache:
        packet = object()

    stub.feedback_cache = Cache()
    stub.feedback_cache.received_ns = now - feedback_ms * 1_000_000
    return stub, now


def test_legacy_body_packet_without_gravity_keeps_state41_path():
    stub = Stub()
    stub.binding = {"schema": observations.BINDING_SCHEMA, "session_id": "s",
                    "controller_boot_id": "boot"}
    stub.config = {"body_joint_names": [f"j{i}" for i in range(29)]}
    stub.clock_map = Clock()
    stub.clock_map.robot_boot_id = "x"
    stub.clock_map.offset_ns = 0
    stub.clock_map.uncertainty_ns = 0
    stub.body = []
    stub.body_index = -1
    raw = {"schema": observations.BODY_SCHEMA, "session_id": "s",
           "controller_boot_id": "boot", "index": 0,
           "timestamp_semantics": "robot_monotonic_dds_receive",
           "sensor_capture_time_verified": False,
           "body_joint_names": stub.config["body_joint_names"],
           "body_q_unit": "radian", "body_dq_unit": "radian_per_second",
           "source_monotonic_ns": 1, "published_monotonic_ns": 2,
           "body_q": [0.0] * 29, "body_dq": [0.0] * 29}
    stub._body(raw, 3)
    assert len(stub.body) == 1
    assert not hasattr(stub, "latest_body_state44")


def test_deployment_default_is_500_and_200_restores_the_contract():
    # The receiver contract is 200 ms per wire; the field default is 500 ms so a
    # measured 387 ms burst does not end the run. Both are one flag apart.
    assert observations.DEFAULT_OBSERVATION_LEASE_MS == 500
    assert observations.observation_lease_from_ms(None) == 500_000_000
    assert observations.observation_lease_from_ms(200) == 200_000_000


@pytest.mark.parametrize("value", [0, -1, 1001, 200.0, "500", True])
def test_out_of_range_limit_is_refused(value):
    with pytest.raises(observations.BridgeError, match="observation lease"):
        observations.observation_lease_from_ms(value)


def test_contract_value_rejects_a_300ms_old_wire():
    # 300 ms is what a bursty link produces; the original 200 ms contract still
    # refuses it, which is the behaviour every earlier run depended on.
    stub, now = build(200, camera_ms=300)
    with pytest.raises(Exception, match="not fresh"):
        stub.require_fresh(now)


def test_deployment_default_rides_out_a_measured_burst():
    # 387 ms was the measured maximum arrival gap; 300 ms old state must be usable.
    stub, now = build(observations.DEFAULT_OBSERVATION_LEASE_MS,
                      camera_ms=300, body_ms=300, hands_ms=300, feedback_ms=300)
    stub.require_fresh(now)  # must not raise


@pytest.mark.parametrize("wire", ["camera_ms", "body_ms", "hands_ms", "feedback_ms"])
def test_every_wire_still_gates_a_relaxed_run(wire):
    stub, now = build(500, **{wire: 600})
    with pytest.raises(Exception, match="not fresh"):
        stub.require_fresh(now)


def test_hand_state_hold_validates_its_range():
    assert observations.hand_state_hold_from_ms(None) == 0
    assert observations.hand_state_hold_from_ms(1500) == 1_500_000_000
    for value in (-1, 5001, 1.5, "1000", True):
        with pytest.raises(observations.BridgeError, match="hand state hold"):
            observations.hand_state_hold_from_ms(value)


def test_a_hand_fault_without_hold_still_fails_closed():
    # 0 is the original behaviour: a stale hand sample blocks a new plan.
    stub, now = build(500, hands_ms=600, hold_ms=0)
    with pytest.raises(Exception, match="not fresh"):
        stub.require_fresh(now)


def test_hand_state_hold_keeps_the_stream_alive_through_a_fault():
    # One degraded hand cannot be accepted, so the last sample is reused for the
    # hold window instead of freezing the camera pairing and ending the run.
    stub, now = build(500, hands_ms=600, hold_ms=1500)
    stub.require_fresh(now)  # must not raise
    stub, now = build(500, hands_ms=2100, hold_ms=1500)
    with pytest.raises(Exception, match="not fresh"):
        stub.require_fresh(now)


def test_hand_state_hold_never_relaxes_camera_or_body():
    stub, now = build(500, body_ms=900, hold_ms=1500)
    with pytest.raises(Exception, match="not fresh"):
        stub.require_fresh(now)
    stub, now = build(500, camera_ms=900, hold_ms=1500)
    with pytest.raises(Exception, match="not fresh"):
        stub.require_fresh(now)


def test_freshness_reports_the_hand_hold_and_uses_it_for_hands():
    stub, now = build(500, hands_ms=600, hold_ms=1500)
    stub.subscribers = {}
    report = stub.freshness(now)
    assert report["hand_state_hold_ms"] == 1500.0
    assert report["blocking"] == "none"
    stub, now = build(500, hands_ms=2100, hold_ms=1500)
    stub.subscribers = {}
    assert stub.freshness(now)["blocking"] == "hands"


def test_freshness_reports_the_configured_limit_and_names_the_wire():
    stub, now = build(500, camera_ms=600)
    stub.subscribers = {}
    report = stub.freshness(now)
    assert report["observation_lease_ms"] == 500.0
    assert report["blocking"] == "camera"
    stub, now = build(500, camera_ms=10, body_ms=10, hands_ms=600)
    stub.subscribers = {}
    assert stub.freshness(now)["blocking"] == "hands"
    stub, now = build(200, camera_ms=10, body_ms=10, hands_ms=10)
    stub.subscribers = {}
    assert stub.freshness(now)["blocking"] == "none"
