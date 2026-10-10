"""Recorded protocol smoke: HTTP 200 alone is never considered success."""
import copy
import json
import math
import time
import uuid
from urllib.request import Request, urlopen

from .adapters.brainco import validate_receipt
from .errors import Code, require
from .io import atomic_json, read_json


def post(snapshot, packet):
    request = Request(f"http://127.0.0.1:{snapshot['port']}/infer", data=json.dumps(packet, allow_nan=False).encode(),
                      headers={"Content-Type": "application/json"})
    with urlopen(request, timeout=600) as response:
        return json.loads(response.read())


def validate_inference_response(snapshot, packet, response):
    """Check each response, not merely the HTTP code or aggregate successes."""
    require(type(response) is dict and response.get("status") == "ok",
            "Inference response is not a successful object", Code.INFERENCE)
    require(response.get("schema") == "brainco.g1.response.v1" and response.get("bundle_id") == packet["bundle_id"]
            and response.get("session_id") == packet["session_id"] and response.get("plan_id") == packet["request_id"]
            and response.get("anchor_ns") == packet["anchor_ns"]
            and response.get("history_id") == packet["history_id"]
            and response.get("valid_until_ns") == packet["anchor_ns"] + 1_000_000_000,
            "Response identity/timing mismatch", Code.INTEGRITY)
    validate_receipt(response.get("receipt"), snapshot)
    for key, width in (("motion", 64), ("left_radians", 6), ("right_radians", 6)):
        values = response.get(key)
        require(type(values) is list and len(values) == 30 and all(
            type(row) is list and len(row) == width and all(
                type(x) in (int, float) and math.isfinite(x) for x in row) for row in values),
            f"Response {key} has invalid shape/nonfinite values", Code.INFERENCE)
    require(type(response.get("duration_ns")) is int and response["duration_ns"] >= 0
            and type(response.get("timing_ns")) is dict, "Response timing missing", Code.INFERENCE)


def recorded_warm_smoke(request_path, snapshot, output, *, requests=20):
    """Run >=20 warm requests with independent replay sessions and full checks.

    Each session resets because a fixed recorded anchor cannot be advanced into
    a fabricated live history. This measures model-warm HTTP requests, not a
    continuous robot session, live sensor latency, or a control-cycle budget.
    """
    from .errors import DeployError
    from .io import sha256
    from pathlib import Path
    require(type(requests) is int and requests >= 20, "D2 warm smoke requires at least 20 requests")
    output = Path(output)
    require(not output.exists(), "Warm evidence output already exists")
    original = read_json(request_path)
    require(original.get("schema") == "brainco.g1.request.v1"
            and original.get("bundle_id") == snapshot["checkpoint"]["bundle_id"],
            "Warm input must be captured for the selected bundle", Code.INTEGRITY)
    report = {"schema": "wla.deploy.warm_http.v1", "passed": False,
              "request_count": requests, "completed_requests": 0,
              "input_sha256": sha256(request_path), "session_policy": "independent_recorded_reset",
              "percentile_method": "nearest_rank", "physical_control": False, "responses": []}
    output.mkdir(parents=True)
    try:
        for index in range(requests):
            packet = copy.deepcopy(original)
            packet.update(session_id=f"warm-{uuid.uuid4().hex}", request_id=uuid.uuid4().hex, seq=0, reset=True)
            started = time.monotonic_ns()
            response = post(snapshot, packet)
            elapsed = time.monotonic_ns() - started
            row = {"index": index, "elapsed_ns": elapsed, "passed": False,
                   "session_id": packet["session_id"], "request_id": packet["request_id"]}
            atomic_json(output / f"response-{index:03d}.json", response, exclusive=True)
            row["response_sha256"] = sha256(output / f"response-{index:03d}.json")
            report["responses"].append(row)
            validate_inference_response(snapshot, packet, response)
            row["passed"] = True
            report["completed_requests"] += 1
        ordered = sorted(r["elapsed_ns"] for r in report["responses"])
        report["latency_ns"] = {f"p{percent}": ordered[math.ceil(len(ordered)*percent/100)-1]
                                for percent in (50, 95, 99)}
        report["passed"] = True
    except DeployError as exc:
        report["error"] = str(exc)
        raise
    finally:
        atomic_json(output / "report.json", report, exclusive=True)
    return report


def recorded_smoke(request_path):
    original = read_json(request_path)
    def smoke(snapshot, attempt):
        packet = copy.deepcopy(original)
        require(packet.get("schema") == "brainco.g1.request.v1"
                and packet.get("bundle_id") == snapshot["checkpoint"]["bundle_id"],
                "Smoke input must be captured for the selected bundle", Code.INTEGRITY)
        packet.update(session_id=f"deploy-smoke-{uuid.uuid4().hex}", request_id=uuid.uuid4().hex, seq=0, reset=True)
        results = []
        start = time.monotonic_ns()
        response = post(snapshot, packet)
        validate_inference_response(snapshot, packet, response)
        results.append({"case": "complete_infer", "passed": True, "elapsed_ns": time.monotonic_ns() - start})
        invalid = []
        old_bundle = copy.deepcopy(packet); old_bundle["bundle_id"] = "0" * 64
        invalid.append(("old_bundle", old_bundle))
        invalid.append(("duplicate", copy.deepcopy(packet)))
        wrong_session = copy.deepcopy(packet); wrong_session.update(session_id=uuid.uuid4().hex, reset=False, seq=1)
        invalid.append(("wrong_session", wrong_session))
        history = copy.deepcopy(packet); history.update(request_id=uuid.uuid4().hex, seq=1, reset=False, history_valid=[False] * 4)
        invalid.append(("missing_history", history))
        contract = copy.deepcopy(packet); contract.update(request_id=uuid.uuid4().hex, seq=1, reset=False, action_width=66)
        invalid.append(("wrong_contract", contract))
        for name, bad in invalid:
            result = post(snapshot, bad)
            accepted = result.get("status") == "rejected" or name == "missing_history" and result.get("status") == "warming_up"
            require(accepted, f"Worker accepted invalid {name} request", Code.INFERENCE)
            results.append({"case": name, "passed": True, "status": result["status"]})
        atomic_json(attempt / "protocol-smoke.json", {"passed": True, "results": results}, exclusive=True)
        return {"passed": True, "results": results}
    return smoke
