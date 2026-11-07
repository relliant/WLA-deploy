#!/usr/bin/env python3
"""Versioned State44/Action76 GR00T wire adapter and offline 50 Hz scheduler."""

from __future__ import annotations

import base64
from dataclasses import dataclass
import io
import math
import time
from typing import Callable, Mapping

from md_wla_thor.md_wla_live_control import MemorySink as LegacyMemorySink, encode_v4_packet
import numpy as np


REQUEST_SCHEMA = "gr00t.g1.revo2.request.v1"
RESPONSE_SCHEMA = "gr00t.g1.revo2.response.v1"
STATE_DIMS = {"body": 29, "left_revo2": 6, "right_revo2": 6, "projected_gravity": 3}
ACTION_DIMS = {"motion_token": 64, "left_revo2": 6, "right_revo2": 6}
CONTROL_HZ = 50
HORIZON = 40
PERIOD_NS = 1_000_000_000 // CONTROL_HZ
PLAN_DURATION_NS = HORIZON * PERIOD_NS
LANGUAGE_KEY = "annotation.human.task_description"


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _finite_array(value, shape, label, *, dtype=np.float32):
    array = np.asarray(value)
    _require(array.dtype == dtype, f"{label} must have dtype {np.dtype(dtype)}")
    _require(array.shape == shape, f"{label} must have shape {shape}, got {array.shape}")
    _require(np.isfinite(array).all(), f"{label} contains NaN or Inf")
    return np.ascontiguousarray(array)


def encode_array(array):
    stream = io.BytesIO()
    np.save(stream, np.ascontiguousarray(array), allow_pickle=False)
    return base64.b64encode(stream.getvalue()).decode("ascii")


def decode_array(value, shape, label, *, dtype=np.float32):
    _require(type(value) is str and value, f"{label} encoding must be nonempty base64")
    try:
        raw = base64.b64decode(value, validate=True)
        array = np.load(io.BytesIO(raw), allow_pickle=False)
    except Exception as error:
        raise ValueError(f"Invalid encoded {label}") from error
    return _finite_array(array, shape, label, dtype=dtype)


@dataclass(frozen=True)
class Observation:
    request_id: str
    seed: int
    capture_monotonic_ns: int
    prompt: str
    state: Mapping[str, np.ndarray]
    image: np.ndarray

    def __post_init__(self):
        _require(type(self.request_id) is str and self.request_id, "request_id is required")
        _require(type(self.seed) is int and 0 <= self.seed < 2**32, "seed must be uint32")
        _require(
            type(self.capture_monotonic_ns) is int and self.capture_monotonic_ns > 0,
            "capture_monotonic_ns must be positive",
        )
        _require(type(self.prompt) is str and self.prompt.strip(), "Original prompt is required")
        _require(
            type(self.state) is dict and set(self.state) == set(STATE_DIMS),
            "Exactly four named State44 fields are required",
        )
        for key, width in STATE_DIMS.items():
            _finite_array(self.state[key], (width,), f"state.{key}")
        image = np.asarray(self.image)
        _require(
            image.dtype == np.uint8
            and image.ndim == 3
            and image.shape[-1] == 3
            and image.shape[0] > 0
            and image.shape[1] > 0,
            "image must be HxWx3 RGB uint8",
        )

    def to_request(self, source_identity):
        return {
            "schema": REQUEST_SCHEMA,
            "request_id": self.request_id,
            "seed": self.seed,
            "capture_monotonic_ns": self.capture_monotonic_ns,
            "prompt": self.prompt,
            "state": {key: encode_array(self.state[key]) for key in STATE_DIMS},
            "image_rgb": encode_array(self.image),
            "source_identity": dict(source_identity),
        }

    def to_policy_observation(self):
        return {
            "video": {"ego_view": np.asarray(self.image)[None, None, ...]},
            "state": {key: np.asarray(self.state[key])[None, None, :] for key in STATE_DIMS},
            "language": {LANGUAGE_KEY: [[self.prompt]]},
        }

    @classmethod
    def from_request(cls, payload, expected_source_identity=None):
        _require(
            type(payload) is dict and payload.get("schema") == REQUEST_SCHEMA,
            "Unsupported GR00T request schema",
        )
        expected = {
            "schema",
            "request_id",
            "seed",
            "capture_monotonic_ns",
            "prompt",
            "state",
            "image_rgb",
            "source_identity",
        }
        _require(set(payload) == expected, "Unsupported GR00T request fields")
        state = payload["state"]
        _require(
            type(state) is dict and set(state) == set(STATE_DIMS),
            "Exactly four named State44 fields are required",
        )
        source = payload["source_identity"]
        _require(type(source) is dict, "source_identity must be an object")
        if expected_source_identity is not None:
            _require(source == dict(expected_source_identity), "Request model identity mismatch")
        image = decode_array(
            payload["image_rgb"],
            _encoded_image_shape(payload["image_rgb"]),
            "image_rgb",
            dtype=np.uint8,
        )
        return cls(
            payload["request_id"],
            payload["seed"],
            payload["capture_monotonic_ns"],
            payload["prompt"],
            {
                key: decode_array(state[key], (width,), f"state.{key}")
                for key, width in STATE_DIMS.items()
            },
            image,
        )


def _encoded_image_shape(value):
    _require(type(value) is str and value, "image_rgb encoding must be nonempty base64")
    try:
        array = np.load(io.BytesIO(base64.b64decode(value, validate=True)), allow_pickle=False)
    except Exception as error:
        raise ValueError("Invalid encoded image_rgb") from error
    _require(array.ndim == 3, "image_rgb must be rank 3")
    return array.shape


@dataclass(frozen=True)
class ActionPlan:
    request_id: str
    anchor_monotonic_ns: int
    actions: Mapping[str, np.ndarray]

    def __post_init__(self):
        _require(type(self.request_id) is str and self.request_id, "request_id is required")
        _require(
            type(self.anchor_monotonic_ns) is int and self.anchor_monotonic_ns > 0,
            "Action anchor must be positive",
        )
        _require(
            type(self.actions) is dict and set(self.actions) == set(ACTION_DIMS),
            "Exactly three named Action76 fields are required",
        )
        for key, width in ACTION_DIMS.items():
            value = _finite_array(self.actions[key], (HORIZON, width), f"action.{key}")
            if key != "motion_token":
                _require(np.all((value >= 0) & (value <= 1)), f"action.{key} outside [0,1]")

    def to_response(self, source_identity, inference_seconds):
        _require(
            type(inference_seconds) in (int, float)
            and math.isfinite(inference_seconds)
            and inference_seconds >= 0,
            "Invalid inference timing",
        )
        return {
            "schema": RESPONSE_SCHEMA,
            "request_id": self.request_id,
            "anchor_monotonic_ns": self.anchor_monotonic_ns,
            "control_hz": CONTROL_HZ,
            "horizon": HORIZON,
            "actions": {key: encode_array(self.actions[key]) for key in ACTION_DIMS},
            "inference_seconds": float(inference_seconds),
            "source_identity": dict(source_identity),
            "decoder_identity": "unknown",
            "physical_control_ready": False,
        }

    @classmethod
    def from_response(cls, payload, expected_source_identity=None):
        _require(
            type(payload) is dict and payload.get("schema") == RESPONSE_SCHEMA,
            "Unsupported GR00T response schema",
        )
        expected = {
            "schema",
            "request_id",
            "anchor_monotonic_ns",
            "control_hz",
            "horizon",
            "actions",
            "inference_seconds",
            "source_identity",
            "decoder_identity",
            "physical_control_ready",
        }
        _require(set(payload) == expected, "Unsupported GR00T response fields")
        _require(
            payload["control_hz"] == CONTROL_HZ and payload["horizon"] == HORIZON,
            "Unsupported action timing",
        )
        _require(
            payload["decoder_identity"] == "unknown" and payload["physical_control_ready"] is False,
            "Response makes unsupported physical-control claim",
        )
        source = payload["source_identity"]
        _require(type(source) is dict, "source_identity must be an object")
        if expected_source_identity is not None:
            _require(source == dict(expected_source_identity), "Response model identity mismatch")
        actions = payload["actions"]
        _require(
            type(actions) is dict and set(actions) == set(ACTION_DIMS),
            "Exactly three named Action76 fields are required",
        )
        return cls(
            payload["request_id"],
            payload["anchor_monotonic_ns"],
            {
                key: decode_array(actions[key], (HORIZON, width), f"action.{key}")
                for key, width in ACTION_DIMS.items()
            },
        )

    def first_live_row(self, now_monotonic_ns):
        _require(type(now_monotonic_ns) is int, "Clock value must be integer nanoseconds")
        if now_monotonic_ns >= self.anchor_monotonic_ns + PLAN_DURATION_NS:
            raise TimeoutError("Action plan expired before dispatch")
        lateness = max(0, now_monotonic_ns - self.anchor_monotonic_ns)
        return lateness // PERIOD_NS

    def iter_live_rows(self, now_monotonic_ns):
        start = self.first_live_row(now_monotonic_ns)
        for index in range(start, HORIZON):
            yield (
                index,
                self.anchor_monotonic_ns + index * PERIOD_NS,
                {key: value[index] for key, value in self.actions.items()},
            )


class MemorySink(LegacyMemorySink):
    """Legacy capture sink populated with native-v4 body-token packets only."""

    physical = False

    def __init__(self):
        super().__init__()
        self.rows = []

    def write(self, scheduled_ns, body_token):
        value = _finite_array(body_token, (64,), "body_token")
        frame_index = len(self.rows)
        self.send(
            encode_v4_packet(
                value.tolist(),
                frame_index,
                wla={"scheduled_ns": scheduled_ns, "source": "gr00t-offline"},
            )
        )
        self.rows.append((scheduled_ns, value.copy()))


class HandMemorySink:
    physical = False

    def __init__(self):
        self.rows = []

    def write(self, scheduled_ns, left_revo2, right_revo2):
        left = _finite_array(left_revo2, (6,), "left_revo2")
        right = _finite_array(right_revo2, (6,), "right_revo2")
        self.rows.append((scheduled_ns, left.copy(), right.copy()))


def dispatch_offline(
    plan,
    body_sink,
    hand_sink,
    *,
    now_ns: Callable[[], int] = time.monotonic_ns,
    sleep: Callable[[float], None] = time.sleep,
):
    _require(
        type(body_sink) is MemorySink and type(hand_sink) is HandMemorySink,
        "GR00T dispatch is restricted to exact offline MemorySink implementations",
    )
    initial = now_ns()
    first = plan.first_live_row(initial)
    dispatched = 0
    for index in range(first, HORIZON):
        scheduled_ns = plan.anchor_monotonic_ns + index * PERIOD_NS
        remaining = scheduled_ns - now_ns()
        if remaining > 0:
            sleep(remaining / 1_000_000_000)
        actual = now_ns()
        if actual >= scheduled_ns + PERIOD_NS:
            continue
        row = {key: value[index] for key, value in plan.actions.items()}
        body_sink.write(scheduled_ns, row["motion_token"])
        hand_sink.write(scheduled_ns, row["left_revo2"], row["right_revo2"])
        dispatched += 1
    dropped = HORIZON - dispatched
    if dispatched == 0:
        raise TimeoutError("Action plan expired before dispatch")
    return {
        "dropped_prefix_rows": dropped,
        "dispatched_rows": dispatched,
        "anchor_monotonic_ns": plan.anchor_monotonic_ns,
    }
