import copy
from unittest.mock import patch

import pytest

from md_wla_deploy.errors import Code, DeployError
from md_wla_deploy.io import atomic_json, read_json
from md_wla_deploy.protocol import recorded_smoke, recorded_warm_smoke
from md_wla_deploy.schemas import identity as validate_identity


@pytest.fixture
def protocol(tmp_path):
    snapshot = {"checkpoint": {"bundle_id": "a" * 64, "training_source": "b" * 40}, "port": 8766}
    request = {"schema": "brainco.g1.request.v1", "bundle_id": "a" * 64, "anchor_ns": 2_000_000_000,
               "history_id": "causal-input-identity", "frames_rgb": "placeholder", "raw_state43": []}
    path = tmp_path / "captured-request.json"
    atomic_json(path, request)
    receipt = {"bundle_id": "a" * 64, "training_source": "b" * 40, "belief": "baseline",
               "sampling_steps": 4, "noise_dtype": "float32", "robot_command_sockets": 0, "mode": "no_robot"}
    def success(snapshot, packet):
        return {"schema": "brainco.g1.response.v1", "status": "ok", "bundle_id": packet["bundle_id"],
                "session_id": packet["session_id"], "plan_id": packet["request_id"],
                "anchor_ns": packet["anchor_ns"], "history_id": packet["history_id"],
                "valid_until_ns": packet["anchor_ns"] + 1_000_000_000, "receipt": receipt,
                "motion": [[0.0] * 64 for _ in range(30)], "left_radians": [[0.0] * 6 for _ in range(30)],
                "right_radians": [[0.0] * 6 for _ in range(30)], "duration_ns": 1, "timing_ns": {}}
    return snapshot, path, success


def test_valid_smoke_checks_negative_requests_and_new_session(tmp_path, protocol):
    snapshot, request_path, success = protocol
    packets = []
    def fake(snapshot, packet):
        packets.append(copy.deepcopy(packet))
        return success(snapshot, packet) if len(packets) == 1 else {"status": "rejected"}
    with patch("md_wla_deploy.protocol.post", side_effect=fake):
        report = recorded_smoke(request_path)(snapshot, tmp_path)
    assert report["passed"] and len(packets) == 6
    assert packets[0]["reset"] is True and packets[0]["seq"] == 0
    assert read_json(tmp_path / "protocol-smoke.json")["passed"] is True


@pytest.mark.parametrize("field,value", [("status", "inference_error"), ("motion", []), ("bundle_id", "old"),
                                         ("duration_ns", -1), ("left_radians", [[float("nan")] * 6] * 30)])
def test_http200_invalid_business_response_fails(tmp_path, protocol, field, value):
    snapshot, request_path, success = protocol
    def fake(snapshot, packet):
        response = success(snapshot, packet)
        response[field] = value
        return response
    with patch("md_wla_deploy.protocol.post", side_effect=fake), pytest.raises(DeployError):
        recorded_smoke(request_path)(snapshot, tmp_path)
    assert not (tmp_path / "protocol-smoke.json").exists()


def test_invalid_requests_must_be_refused(tmp_path, protocol):
    snapshot, request_path, success = protocol
    with patch("md_wla_deploy.protocol.post", side_effect=success), pytest.raises(DeployError) as error:
        recorded_smoke(request_path)(snapshot, tmp_path)
    assert error.value.code == Code.INFERENCE


def test_claimed_verified_status_is_not_evidence_ingestion(identity):
    identity["provenance"] = {"status": "verified", "evidence": [{"scope": "unverified assertion", "sha256": "a" * 64}]}
    with pytest.raises(DeployError) as error:
        validate_identity(identity)
    assert error.value.code == Code.UNSUPPORTED


def test_warm_checks_twenty_independent_responses(tmp_path, protocol):
    snapshot, path, success = protocol
    packets = []
    def fake(snapshot, packet):
        packets.append(copy.deepcopy(packet))
        return success(snapshot, packet)
    with patch("md_wla_deploy.protocol.post", side_effect=fake):
        report = recorded_warm_smoke(path, snapshot, tmp_path / "warm")
    assert report["passed"] and report["completed_requests"] == 20
    assert len({p["session_id"] for p in packets}) == 20
    assert all(p["seq"] == 0 and p["reset"] is True for p in packets)
    assert len(list((tmp_path / "warm").glob("response-*.json"))) == 20
    assert set(report["latency_ns"]) == {"p50", "p95", "p99"}


@pytest.mark.parametrize("field", ["bundle_id", "session_id", "plan_id", "history_id", "anchor_ns", "valid_until_ns"])
def test_warm_detects_identity_corruption_on_last_response(tmp_path, protocol, field):
    snapshot, path, success = protocol
    seen = 0
    def fake(snapshot, packet):
        nonlocal seen
        seen += 1
        response = success(snapshot, packet)
        if seen == 20:
            response[field] = "incorrect"
        return response
    with patch("md_wla_deploy.protocol.post", side_effect=fake), pytest.raises(DeployError):
        recorded_warm_smoke(path, snapshot, tmp_path / "warm")
    report = read_json(tmp_path / "warm/report.json")
    assert report["passed"] is False and report["completed_requests"] == 19
    assert report["responses"][-1]["passed"] is False
    assert (tmp_path / "warm/response-019.json").exists()


@pytest.mark.parametrize("count", [0, 19, True, 20.0])
def test_warm_minimum_and_type_are_strict(tmp_path, protocol, count):
    snapshot, path, _ = protocol
    with pytest.raises(DeployError):
        recorded_warm_smoke(path, snapshot, tmp_path / "warm", requests=count)
    assert not (tmp_path / "warm").exists()

