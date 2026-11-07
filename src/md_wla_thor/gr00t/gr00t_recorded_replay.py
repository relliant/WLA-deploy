#!/usr/bin/env python3
"""Replay exported GR00T samples through the local service into offline memory sinks."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import time
from urllib.error import HTTPError
from urllib.parse import urlparse
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
import uuid

from md_wla_thor.gr00t.gr00t_adapter import (
    ACTION_DIMS,
    HORIZON,
    STATE_DIMS,
    ActionPlan,
    HandMemorySink,
    MemorySink,
    Observation,
    dispatch_offline,
)
from md_wla_thor.gr00t.gr00t_model_selection import load_selection
import numpy as np


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise RuntimeError(f"Service redirect refused: HTTP {code}")


def _json_request(url, method="GET", payload=None, timeout=120):
    parsed = urlparse(url)
    if (
        parsed.scheme != "http"
        or parsed.hostname not in ("127.0.0.1", "::1", "localhost")
        or parsed.username is not None
        or parsed.password is not None
    ):
        raise ValueError("Service URL must be unauthenticated loopback HTTP")
    data = None if payload is None else json.dumps(payload, allow_nan=False).encode()
    request = Request(
        url, data=data, method=method, headers={"Content-Type": "application/json"} if data else {}
    )
    try:
        with build_opener(ProxyHandler({}), _NoRedirect).open(request, timeout=timeout) as response:
            return json.loads(response.read())
    except HTTPError as error:
        raise RuntimeError(
            f"Service {error.code}: {error.read().decode(errors='replace')}"
        ) from error


def load_sample(samples_dir, record, *, seed, capture_monotonic_ns):
    root = samples_dir.resolve(strict=True)
    path = (root / record["file"]).resolve(strict=True)
    if not path.is_relative_to(root):
        raise ValueError("Sample path escapes fixture root")
    if hashlib.sha256(path.read_bytes()).hexdigest() != record["sha256"]:
        raise ValueError("Recorded sample hash mismatch")
    with np.load(path, allow_pickle=False) as arrays:
        state = {key: np.asarray(arrays[f"state.{key}"]) for key in STATE_DIMS}
        image = np.asarray(arrays["video.ego_view"])
    return Observation(
        str(uuid.uuid4()), seed, capture_monotonic_ns, record["prompt"], state, image
    )


def direct_actions(path, index):
    with np.load(path, allow_pickle=False) as arrays:
        result = {}
        for key, width in ACTION_DIMS.items():
            name = f"sample_{index:02d}.{key}"
            value = np.asarray(arrays[name])
            if (
                value.dtype != np.float32
                or value.shape != (1, HORIZON, width)
                or not np.isfinite(value).all()
            ):
                raise ValueError(f"Invalid direct action {name}")
            result[key] = value[0]
        return result


def compare_actions(actual, expected, *, atol, rtol):
    comparisons = {}
    for key in ACTION_DIMS:
        delta = np.abs(actual[key].astype(np.float64) - expected[key].astype(np.float64))
        comparisons[key] = {
            "max_abs_difference": float(delta.max()),
            "equivalent": bool(np.allclose(actual[key], expected[key], atol=atol, rtol=rtol)),
        }
    if not all(item["equivalent"] for item in comparisons.values()):
        raise ValueError(f"Direct/service action mismatch: {comparisons}")
    return comparisons


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples-dir", type=Path, required=True)
    parser.add_argument(
        "--direct-actions",
        type=Path,
        required=True,
        help="actions.npz produced by examples/g1_revo2/inference_smoke.py",
    )
    parser.add_argument("--model-path", type=Path, required=True)
    parser.add_argument("--service-url", default="http://127.0.0.1:18078")
    parser.add_argument(
        "--seed",
        type=int,
        default=123,
        help="Must match direct inference seed; sample index is added",
    )
    parser.add_argument("--timeout", type=float, default=120)
    parser.add_argument("--atol", type=float, default=1e-5)
    parser.add_argument("--rtol", type=float, default=1e-5)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--skip-checkpoint-hashes", action="store_true")
    args = parser.parse_args()
    selection = load_selection(args.model_path, verify_hashes=not args.skip_checkpoint_hashes)
    ready = _json_request(args.service_url.rstrip("/") + "/ready", timeout=args.timeout)
    if not ready.get("ready") or ready.get("source_identity") != selection.source_identity:
        raise RuntimeError("Service is not ready for the selected checkpoint")
    manifest = json.loads((args.samples_dir / "samples.json").read_text())
    if (
        manifest.get("schema") != "gr00t.recorded.samples.v1"
        or manifest.get("control_hz") != 50
        or manifest.get("horizon") != 40
    ):
        raise ValueError("Unsupported samples manifest")
    report = {
        "schema": "gr00t.recorded.replay.v1",
        "ok": False,
        "source_identity": selection.source_identity,
        "decoder_identity": "unknown",
        "physical_control_ready": False,
        "robot_commands_sent": 0,
        "robot_command_sockets": 0,
        "current_robot_observations": False,
        "atol": args.atol,
        "rtol": args.rtol,
        "samples": [],
    }
    if not manifest["samples"]:
        raise ValueError("Recorded samples must not be empty")
    for index, record in enumerate(manifest["samples"]):
        anchor = time.monotonic_ns()
        observation = load_sample(
            args.samples_dir, record, seed=args.seed + index, capture_monotonic_ns=anchor
        )
        response = _json_request(
            args.service_url.rstrip("/") + "/infer",
            "POST",
            observation.to_request(selection.source_identity),
            args.timeout,
        )
        plan = ActionPlan.from_response(response, selection.source_identity)
        if plan.request_id != observation.request_id or plan.anchor_monotonic_ns != anchor:
            raise ValueError("Service changed request identity or observation anchor")
        comparisons = compare_actions(
            plan.actions, direct_actions(args.direct_actions, index), atol=args.atol, rtol=args.rtol
        )
        body_sink, hand_sink = MemorySink(), HandMemorySink()
        row = {
            "file": record["file"],
            "seed": observation.seed,
            "sample_sha256": record["sha256"],
            "prompt": record["prompt"],
            "recorded_provenance": record.get("provenance"),
            "source_dataset": record.get("source_dataset"),
            "playback_anchor_monotonic_ns": anchor,
            "inference_seconds": response["inference_seconds"],
            "comparison": comparisons,
            "comparison_ok": all(item["equivalent"] for item in comparisons.values()),
            "response": response,
            "actions": {key: value.tolist() for key, value in plan.actions.items()},
        }
        try:
            row["dispatch"] = dispatch_offline(plan, body_sink, hand_sink)
            row["timing_ok"] = True
        except TimeoutError as error:
            row["dispatch"] = {"expired": True, "error": str(error), "anchor_monotonic_ns": anchor}
            row["timing_ok"] = False
        row["body_packets"] = [
            {
                "scheduled_ns": scheduled,
                "motion_token": value.tolist(),
                "native_v4_sha256": hashlib.sha256(body_sink.packets[number]).hexdigest(),
                "native_v4_bytes": len(body_sink.packets[number]),
            }
            for number, (scheduled, value) in enumerate(body_sink.rows)
        ]
        row["hands"] = [
            {"scheduled_ns": scheduled, "left_revo2": left.tolist(), "right_revo2": right.tolist()}
            for scheduled, left, right in hand_sink.rows
        ]
        report["samples"].append(row)
    report["comparison_ok"] = all(row["comparison_ok"] for row in report["samples"])
    report["timing_ok"] = all(row["timing_ok"] for row in report["samples"])
    report["ok"] = report["comparison_ok"] and report["timing_ok"]
    text = json.dumps(report, indent=2, allow_nan=False) + "\n"
    if args.output:
        with args.output.open("x") as stream:
            stream.write(text)
    print(text, end="")


if __name__ == "__main__":
    main()
