#!/usr/bin/env python3
"""md_wla request-bound plan clock and NO-ACTUATION body packet capture.

`offline` replays a saved response on a simulated clock. `recorded-smoke` uses
Thor's existing loopback model service and the local monotonic clock. Neither
mode creates a command socket, opens a device, or runs a robot controller.
Legacy v4 packets carry no expiry/session metadata: this tool intentionally has
NO live publisher. Packet captures are decoder-test inputs, not motion approval.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import hashlib
import json
import math
from pathlib import Path
import struct
import time
import uuid
import sys

# Isolated Python excludes the script directory; only add these shared tools.
sys.path.append(str(Path(__file__).resolve().parent))
from md_wla_thor.wla.wla_model_selection import DEFAULT_MODEL_URL, ModelSelection, load_selection
SECOND_NS = 1_000_000_000
CONTROL_PERIOD_NS = 20_000_000
INT64_MAX = (1 << 63) - 1
MAX_JSON_BYTES = 32 * 1024 * 1024
MODEL_URL = DEFAULT_MODEL_URL


class BridgeError(ValueError):
    pass


def integer(value, name, maximum=INT64_MAX):
    if type(value) is not int or not 0 <= value <= maximum:
        raise BridgeError(f"{name} must be a nonnegative bounded integer")
    return value


def identity(value, name, digest=False):
    if not isinstance(value, str) or not value or len(value) > 256:
        raise BridgeError(f"invalid {name}")
    if digest and (len(value) != 64 or any(c not in "0123456789abcdef" for c in value)):
        raise BridgeError(f"{name} must be a SHA-256")
    return value


def finite_f32(value):
    if type(value) not in (int, float):
        raise BridgeError("plan elements must be numeric, not strings or booleans")
    try:
        if not math.isfinite(value):
            raise BridgeError("nonfinite plan element")
        result = struct.unpack("<f", struct.pack("<f", value))[0]
    except (OverflowError, struct.error) as error:
        raise BridgeError("plan element exceeds float32 range") from error
    if not math.isfinite(result):
        raise BridgeError("plan element exceeds float32 range")
    return result


def matrix(value, rows, cols, name):
    if (not isinstance(value, list) or len(value) != rows
            or any(not isinstance(row, list) or len(row) != cols for row in value)):
        raise BridgeError(f"{name} must have shape [{rows},{cols}]")
    return tuple(tuple(finite_f32(v) for v in row) for row in value)


def validate_receipt(value, selection: ModelSelection):
    try:
        selection.validate_receipt(value)
    except ValueError as error:
        raise BridgeError(str(error)) from error


@dataclass(frozen=True)
class RequestBinding:
    session_id: str
    request_id: str
    seq: int
    anchor_ns: int
    history_id: str

    @classmethod
    def from_request(cls, request, selection: ModelSelection):
        if (not isinstance(request, dict)
                or request.get("schema") != selection.contract.request_schema):
            raise BridgeError("invalid request schema")
        if request.get("bundle_id") != selection.bundle_id:
            raise BridgeError("request bundle differs from selected model")
        anchor = integer(request.get("anchor_ns"), "anchor_ns", INT64_MAX - SECOND_NS)
        times = request.get("history_times_ns")
        valid = request.get("history_valid")
        if not isinstance(times, list) or len(times) != 4:
            raise BridgeError("four oldest-first history timestamps required")
        for value in times:
            integer(value, "history timestamp")
        if times != sorted(times) or times[-1] != anchor:
            raise BridgeError("history must be oldest-first and end at anchor")
        if (not isinstance(valid, list) or len(valid) != 4
                or any(type(v) is not bool or not v for v in valid)):
            raise BridgeError("four valid history entries required; no fabricated padding")
        if request.get("history_order", "oldest_first") != "oldest_first":
            raise BridgeError("history order differs from oldest_first")
        if type(request.get("reset")) is not bool:
            raise BridgeError("reset must be boolean")
        return cls(identity(request.get("session_id"), "session_id"),
                   identity(request.get("request_id"), "request_id"),
                   integer(request.get("seq"), "seq"), anchor,
                   identity(request.get("history_id"), "history_id", digest=True))


@dataclass(frozen=True)
class BoundPlan:
    binding: RequestBinding
    valid_until_ns: int
    motion: tuple
    left_radians: tuple
    right_radians: tuple


@dataclass(frozen=True)
class Tick:
    plan_id: str
    index: int
    motion: tuple
    left_radians: tuple
    right_radians: tuple


class PlanSession:
    """Single-threaded causal state, in ONE explicit local/simulated clock domain.

    begin() reserves a request before HTTP I/O. Any failed response or backwards
    clock permanently aborts this session; a new session is required to recover.
    This is local plan invalidation, NOT a physical stop or receiver lease.
    """
    def __init__(self, session_id, *, selection: ModelSelection, continuous=False):
        self.continuous = continuous
        self.selection = selection
        self.session_id = identity(session_id, "session_id")
        self.pending = None
        self.active_plan = None
        self.last_seq = -1
        self.last_anchor_ns = -1
        self.last_now_ns = -1
        self.seen_requests = set()
        self.closed = False
        self.stop_reason = None
        self.next_frame_index = 0
        # Rows dropped because their plan's own window had already elapsed. A
        # non-zero count is expected during inference gaps and is not a fault.
        self.expired_rows = 0

    def abort(self, reason):
        self.pending = self.active_plan = None
        self.closed = True
        self.stop_reason = str(reason)

    def close(self):
        self.abort("closed")

    def _now(self, value):
        if self.closed:
            raise BridgeError("session is closed; create a fresh session")
        value = integer(value, "now_ns")
        if value < self.last_now_ns:
            raise BridgeError("plan clock moved backwards")
        self.last_now_ns = value
        return value

    def begin(self, request, *, now_ns):
        try:
            now = self._now(now_ns)
            binding = RequestBinding.from_request(request, self.selection)
            if self.pending is not None:
                raise BridgeError("only one outstanding request is supported")
            if (binding.session_id != self.session_id or binding.seq <= self.last_seq
                    or binding.anchor_ns <= self.last_anchor_ns
                    or binding.request_id in self.seen_requests):
                raise BridgeError("request session/sequence/anchor rollback or duplicate")
            if request["reset"] != (self.last_seq == -1):
                raise BridgeError("reset is required only on the first request")
            if not binding.anchor_ns <= now < binding.anchor_ns + SECOND_NS:
                raise BridgeError("request anchor is future or expired in this clock domain")
            self.last_seq, self.last_anchor_ns = binding.seq, binding.anchor_ns
            self.seen_requests.add(binding.request_id)
            # Keep the previous, still time-bounded plan while the next HTTP
            # request is in flight. begin() never changes that plan's anchor or
            # deadline. accept() replaces it atomically only after validation;
            # a failed request still aborts the entire session.
            self.pending = binding
        except (BridgeError, TypeError, KeyError) as error:
            self.abort(error)
            raise BridgeError(str(error)) from error

    def accept(self, response, *, now_ns):
        try:
            now = self._now(now_ns)
            binding = self.pending
            if binding is None:
                raise BridgeError("response has no outstanding request")
            if not isinstance(response, dict) or response.get("status") != "ok":
                raise BridgeError("model rejected or failed the request")
            # The response is matched on request identity and wire schema only. The
            # model identity check lives on the service side; mirroring it here
            # refused every run whose sender bundle did not name the served release
            # and duplicated a decision the service already owns.
            expected = dict(schema=self.selection.contract.response_schema,
                            session_id=binding.session_id, plan_id=binding.request_id,
                            history_id=binding.history_id, anchor_ns=binding.anchor_ns)
            if any(type(response.get(k)) is not type(v) or response[k] != v
                   for k, v in expected.items()):
                raise BridgeError("response does not match the outstanding request")
            deadline = integer(response.get("valid_until_ns"), "valid_until_ns")
            if deadline != binding.anchor_ns + SECOND_NS:
                raise BridgeError("plan must preserve the original one-second window")
            if not binding.anchor_ns <= now < deadline:
                raise BridgeError("response plan is future or expired")
            validate_receipt(response.get("receipt"), self.selection)
            # Validate/copy ALL rows and both hands before making any row selectable.
            steps = self.selection.contract.valid_steps
            plan = BoundPlan(binding, deadline,
                             matrix(response.get("motion"), steps, 64, "motion"),
                             matrix(response.get("left_radians"), steps, 6, "left_radians"),
                             matrix(response.get("right_radians"), steps, 6, "right_radians"))
            self.pending, self.active_plan = None, plan
            return plan
        except (BridgeError, TypeError, KeyError) as error:
            self.abort(error)
            raise BridgeError(str(error)) from error

    def select(self, now_ns):
        if self.closed:
            return None
        try:
            now = self._now(now_ns)
            plan = self.active_plan
            if plan is None:
                return None
            # The plan is exactly its own one-second window of rows: 30 at the
            # native 30 Hz, 50 for the tail-hands recipe. A tick past the last row
            # has nothing legitimate to send, so it yields no row instead of
            # replaying the final one. The controller keeps standing on its local
            # reference while it waits for a newer plan.
            contract = self.selection.contract
            index = (now - plan.binding.anchor_ns) * contract.control_hz // SECOND_NS
            if index < 0:
                raise BridgeError("tick precedes plan anchor")
            if index >= contract.valid_steps:
                self.expired_rows += 1
                return None
            return Tick(plan.binding.request_id, index, plan.motion[index],
                        plan.left_radians[index], plan.right_radians[index])
        except BridgeError as error:
            self.abort(error)
            raise


_HEADER = json.dumps({"v": 4, "endian": "le", "count": 1, "fields": [
    {"name": "token_state", "dtype": "f32", "shape": [1, 64]},
    {"name": "frame_index", "dtype": "i64", "shape": [1]},
]}, separators=(",", ":")).encode().ljust(1280, b"\0")


def encode_token_packet(token, frame_index):
    """Native v4 compatibility only: identity/expiry remain OUTSIDE these bytes."""
    integer(frame_index, "frame_index")
    if not isinstance(token, (list, tuple)) or len(token) != 64:
        raise BridgeError("token must have 64 elements")
    values = tuple(finite_f32(v) for v in token)
    return b"pose" + _HEADER + struct.pack("<64fq", *values, frame_index)


def capture_plan(session, *, now_ns=time.monotonic_ns,
                 sleep_ns=lambda ns: time.sleep(ns / SECOND_NS)):
    """Capture remaining absolute 20ms ticks; never send, retime, or catch up.

    The tick grid is a local diagnostic grid, NOT measured native control ticks.
    Check time after packing as well: work crossing a row boundary is discarded.
    """
    rows = []
    plan = session.active_plan
    if plan is None:
        return rows
    period = session.selection.contract.control_period_ns
    anchor = plan.binding.anchor_ns
    try:
        now = now_ns()
        # The grid calculation is part of the clock contract too. Validate and
        # record this first read so a later read cannot conceal a rollback.
        if session.select(now) is None:
            return rows
        target = anchor + max(0, (now - anchor + period - 1) // period) * period
        while session.active_plan is plan and not session.closed:
            now = now_ns()
            session.select(now)  # includes expiry and backwards-clock guards
            if session.active_plan is None:
                break
            if now < target:
                sleep_ns(target - now)
                continue
            tick = session.select(now)
            if tick is None:
                break
            packet = encode_token_packet(tick.motion, session.next_frame_index)
            checked_now = now_ns()
            checked_tick = session.select(checked_now)
            if checked_tick is None:
                break
            if checked_tick.index != tick.index:
                continue
            rows.append(dict(now_ns=checked_now, plan_id=tick.plan_id,
                             index=tick.index, frame_index=session.next_frame_index,
                             packet_hex=packet.hex(), left_radians=list(tick.left_radians),
                             right_radians=list(tick.right_radians)))
            session.next_frame_index += 1
            target = anchor + ((checked_now - anchor) // period + 1) * period
    except BaseException as error:
        session.abort(type(error).__name__)
        raise
    return rows


def strict_json(raw):
    if len(raw) > MAX_JSON_BYTES:
        raise BridgeError("JSON exceeds byte limit")

    def bad_constant(value):
        raise BridgeError(f"nonfinite JSON constant: {value}")

    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise BridgeError(f"duplicate JSON key: {key}")
            result[key] = value
        return result

    try:
        obj = json.loads(raw, parse_constant=bad_constant, object_pairs_hook=pairs)
    except (ValueError, UnicodeError) as error:
        raise BridgeError(str(error)) from error
    if not isinstance(obj, dict):
        raise BridgeError("JSON must contain an object")
    return obj


def read_json(path):
    with Path(path).open("rb") as stream:
        return strict_json(stream.read(MAX_JSON_BYTES + 1))


def http_call(path, payload=None):
    """Fixed Thor loopback endpoint, bounded I/O, no proxy or HTTP redirects."""
    from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

    class NoRedirect(HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            raise BridgeError("model endpoint redirect refused")

    if path not in ("/receipt", "/infer"):
        raise BridgeError("unsupported model endpoint")
    data = None if payload is None else json.dumps(payload, allow_nan=False).encode()
    if data is not None and len(data) > MAX_JSON_BYTES:
        raise BridgeError("request exceeds byte limit")
    request = Request(MODEL_URL + path, data=data, headers={"Content-Type": "application/json"})
    with build_opener(ProxyHandler({}), NoRedirect()).open(request, timeout=5) as response:
        return strict_json(response.read(MAX_JSON_BYTES + 1))


def prepare_recorded_request(base, session_id, anchor_ns=None, *, selection: ModelSelection):
    """Explicit recorded-only time translation, using installed training helper.

    This is NOT a live observation adapter: sensor bytes, validity, description
    and noise remain unchanged. Translation and the old anchor are recorded.
    """
    import numpy as np
    from md_wla.deploy.brainco.wire import decode_frames

    history_identity = selection.observation_module().history_identity

    # A recorded sensor history may be reused for another explicitly selected
    # model. Validate its original identity syntax and sensor hash, then rebuild
    # ONLY the bundle/session/time identity; offline matching never does this.
    identity(base.get("bundle_id"), "recorded bundle_id", digest=True)
    RequestBinding.from_request(dict(base, bundle_id=selection.bundle_id), selection)
    state_field = selection.contract.state_field
    matrix(base.get(state_field), 4, selection.contract.state_width, state_field)
    frames = decode_frames(base["frames_rgb"])
    states = np.asarray(base[state_field], dtype=np.float32)
    original_id = history_identity(frames, states, base["history_times_ns"], base["description"])
    if original_id != base["history_id"]:
        raise BridgeError("recorded input history hash mismatch")
    # Import and decode before choosing the diagnostic anchor. Model roundtrip
    # and all work after this point still count against the original deadline.
    if anchor_ns is None:
        anchor_ns = time.monotonic_ns()
    integer(anchor_ns, "anchor_ns", INT64_MAX - SECOND_NS)
    result = dict(base)
    result.update(bundle_id=selection.bundle_id,
                  session_id=session_id, request_id=uuid.uuid4().hex, seq=0, reset=True,
                  anchor_ns=anchor_ns,
                  history_times_ns=[anchor_ns + t - base["anchor_ns"] for t in base["history_times_ns"]])
    result["history_id"] = history_identity(frames, states, result["history_times_ns"], base["description"])
    RequestBinding.from_request(result, selection)
    # This runtime validates chronological timestamps but does not accept a
    # history_order JSON extension. Validate it above, then use its exact wire.
    result.pop("history_order", None)
    return result


def save_json(path, value):
    with Path(path).open("x", encoding="utf-8") as stream:
        json.dump(value, stream, indent=2, allow_nan=False)
        stream.write("\n")


class SimulatedClock:
    def __init__(self, now):
        self.value = now

    def now_ns(self):
        return self.value

    def sleep_ns(self, ns):
        self.value += ns


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    for name in ("offline", "recorded-smoke"):
        child = modes.add_parser(name)
        child.add_argument("--bundle", type=Path, required=True)
        child.add_argument("--request", type=Path, required=True)
        child.add_argument("--output", type=Path, required=True)
        if name == "offline":
            child.add_argument("--response", type=Path, required=True)
            child.add_argument("--received-ns", type=int, required=True)
    args = parser.parse_args(argv)
    selection = load_selection(args.bundle)
    if 'experiments' not in args.output.resolve().parts:
        raise BridgeError('output must be under experiments')
    # Exclusive output: historical reports/captures cannot be overwritten.
    args.output.mkdir(parents=True, exist_ok=False)
    session = None
    report = dict(passed=False, mode=args.mode, model_selection=selection.as_record(), robot_commands_sent=0,
                  robot_command_sockets=0, control_ticks=0, serial_ports_opened=False,
                  physical_control_ready=False, strict_numerical_parity_passed=False,
                  current_robot_observations=False, native_receiver_validated=False,
                  clock_domain="simulated" if args.mode == "offline" else "thor_local_monotonic",
                  source_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest())
    try:
        base = read_json(args.request)
        report["input_sha256"] = hashlib.sha256(args.request.read_bytes()).hexdigest()
        if args.mode == "offline":
            request = base
            received = integer(args.received_ns, "received_ns")
            clock = SimulatedClock(received)
            session = PlanSession(request["session_id"], selection=selection)
            session.begin(request, now_ns=received)
            response = read_json(args.response)
            report["response_sha256"] = hashlib.sha256(args.response.read_bytes()).hexdigest()
        else:
            validate_receipt(http_call("/receipt"), selection)
            session = PlanSession("recorded-capture-" + uuid.uuid4().hex, selection=selection)
            request = prepare_recorded_request(base, session.session_id, selection=selection)
            report["recorded_time_translation_ns"] = request["anchor_ns"] - base["anchor_ns"]
            report["original_recorded_anchor_ns"] = base["anchor_ns"]
            session.begin(request, now_ns=time.monotonic_ns())
            # Preserve the attempted request even if inference times out.
            save_json(args.output / "request.json", request)
            response = http_call("/infer", request)
            received = time.monotonic_ns()
        if args.mode == "offline":
            save_json(args.output / "request.json", request)
        save_json(args.output / "response.json", response)
        session.accept(response, now_ns=received)
        rows = (capture_plan(session, now_ns=clock.now_ns, sleep_ns=clock.sleep_ns)
                if args.mode == "offline" else capture_plan(session))
        # All disk writes occur AFTER plan capture, never delaying captured ticks.
        save_json(args.output / "trace.json", {"ticks": rows})
        packet_files = {}
        for row in rows:
            name = f"body-{row['frame_index']:03d}.bin"
            data = bytes.fromhex(row["packet_hex"])
            with (args.output / name).open("xb") as stream:
                stream.write(data)
            packet_files[name] = hashlib.sha256(data).hexdigest()
        if not rows:
            raise BridgeError("no unexpired ticks remained after response validation")
        report.update(passed=True, received_ns=received, anchor_ns=request["anchor_ns"],
                      valid_until_ns=response["valid_until_ns"], captured_ticks=len(rows),
                      first_index=rows[0]["index"], last_index=rows[-1]["index"],
                      packet_sha256=packet_files, late_prefix_dropped=rows[0]["index"] > 0)
    except (Exception, KeyboardInterrupt) as error:
        if session is not None:
            session.abort(type(error).__name__)
        report["error"] = f"{type(error).__name__}: {error}"
    finally:
        if session is not None:
            session.close()
        save_json(args.output / "report.json", report)
    print(json.dumps(report, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
