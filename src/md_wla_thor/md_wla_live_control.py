#!/usr/bin/env python3
"""md_wla candidate body-command stream with native receiver leases.

The CLI is OFFLINE ONLY: it captures packets and never opens a command socket.
BodyPlanStream is the transport-independent live sender core. A deployment must
supply the patched native receiver, a measured clock mapping, and an owned sink.
This module does not acquire DDS, cameras, hand SDKs, or command ownership.
Hand values are retained in traces, NOT converted to or sent as SDK commands.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import struct
import time
import sys

sys.path.append(str(Path(__file__).resolve().parent))
from md_wla_thor.wla.wla_model_selection import load_selection
from md_wla_thor.md_wla_plan_bridge import (
    BridgeError, CONTROL_PERIOD_NS, INT64_MAX, PlanSession, SECOND_NS,
    SimulatedClock, finite_f32, identity, integer, read_json, save_json,
)

SCHEMA = "md_wla.lease.v1"
# A separate topic prevents an unpatched legacy 'pose' subscriber from silently
# ignoring the new metadata and consuming the token without a lease.
TOPIC = b"wla_pose"
MAX_UNCERTAINTY_NS = 20_000_000
MAX_CLOCK_WINDOW_NS = 120 * SECOND_NS
# The native receiver's transport lease, read from the md_wla lease guard header
# (include/md_wla/lease_guard.hpp: kTransport = 500 ms, with kRowHoldSlack = 1 s
# for the final row during an inference or feed gap and kRowSlack = 20 ms for the
# 50 Hz row grid). This is the sender's own emission-gap bound: it must never be
# stricter than the receiver, and the deployment's staleness pause keeps its budget
# below it. It is not the 200 ms measured-observation lease.
PACKET_LEASE_NS = 500_000_000
FIELDS = [
    {"name": "token_state", "dtype": "f32", "shape": [1, 64]},
    {"name": "frame_index", "dtype": "i64", "shape": [1]},
]
HEADER_BYTES = 1280
# topic + fixed header + f32[1,64] + i64[1]
PACKET_BYTES = len(TOPIC) + HEADER_BYTES + 64 * 4 + 8


def session_identity(value):
    if (not isinstance(value, str) or len(value) != 32
            or any(c not in "0123456789abcdef" for c in value)):
        raise BridgeError("native session must be 32 lowercase hex characters")
    return value


@dataclass(frozen=True)
class ClockMapping:
    """Frozen Thor->robot CLOCK_MONOTONIC mapping, never receipt-time retiming.

    uncertainty_ns must bound offset error THROUGHOUT the declared interval,
    including drift, not just half of a single probe RTT. Robot boot identity
    must be matched to current readiness by the integrating launcher. There is
    deliberately no automatic zero-offset or receiver-local fallback.
    """
    local_start_ns: int
    local_end_ns: int
    offset_ns: int
    uncertainty_ns: int
    robot_boot_id: str

    def __post_init__(self):
        integer(self.local_start_ns, "clock local_start_ns")
        integer(self.local_end_ns, "clock local_end_ns")
        if not 0 < self.local_end_ns - self.local_start_ns <= MAX_CLOCK_WINDOW_NS:
            raise BridgeError("clock mapping interval must be positive and at most 60 seconds")
        if type(self.offset_ns) is not int or not -INT64_MAX <= self.offset_ns <= INT64_MAX:
            raise BridgeError("clock offset must be a signed int64")
        integer(self.uncertainty_ns, "clock uncertainty_ns", MAX_UNCERTAINTY_NS)
        identity(self.robot_boot_id, "robot_boot_id")
        self.convert(self.local_start_ns)
        self.convert(self.local_end_ns)
        if self.robot_valid_until_ns <= self.convert(self.local_start_ns):
            raise BridgeError("clock mapping has no conservatively usable interval")

    @property
    def robot_valid_until_ns(self):
        return self.local_end_ns + self.offset_ns - self.uncertainty_ns

    def convert(self, local_ns):
        integer(local_ns, "local timestamp")
        return integer(local_ns + self.offset_ns, "robot timestamp")

    def require(self, now_ns, robot_boot_id):
        if robot_boot_id != self.robot_boot_id:
            raise BridgeError("robot boot identity changed; remeasure the clock mapping")
        integer(now_ns, "now_ns")
        if not self.local_start_ns <= now_ns < self.local_end_ns - self.uncertainty_ns:
            raise BridgeError("clock mapping is not currently valid")
        return self.convert(now_ns)


def load_clock(path, evidence_path, *, robot_boot_id, thor_boot_id, now_ns):
    """Load one immutable, evidence-bound clock map; never renew its lifetime."""
    value = read_json(path)
    keys = {'schema', 'thor_boot_id', 'robot_boot_id', 'local_start_ns', 'local_end_ns',
            'offset_ns', 'uncertainty_ns', 'evidence_sha256'}
    if set(value) != keys or value['schema'] != 'md_wla.clock_mapping.v1':
        raise BridgeError('explicit measured clock mapping schema required')
    if value['thor_boot_id'] != thor_boot_id or value['robot_boot_id'] != robot_boot_id:
        raise BridgeError('clock mapping boot identity mismatch')
    if any(name in value['robot_boot_id'].upper() for name in ('CAPTURE', 'SIMULATED', 'SYNTHETIC')):
        raise BridgeError('diagnostic clock cannot authorize a body publication')
    if hashlib.sha256(Path(evidence_path).read_bytes()).hexdigest() != value['evidence_sha256']:
        raise BridgeError('clock measurement evidence hash mismatch')
    mapping = ClockMapping(**{k: value[k] for k in ('local_start_ns', 'local_end_ns',
                                                   'offset_ns', 'uncertainty_ns', 'robot_boot_id')})
    mapping.require(now_ns, robot_boot_id)
    return mapping


def row_start_ns(anchor_ns, index, hz=30):
    # ceil(index * 1e9 / hz), matching floor((now-anchor)*hz/1e9).
    return anchor_ns + (index * SECOND_NS + hz - 1) // hz


def encode_v4_packet(token, frame_index, *, wla=None):
    """Serialize one protocol-v4 token64 packet.

    The header is metadata only: the native receiver reads ``v``/``endian``/
    ``count``/``fields`` and ignores ``wla``. Callers that are not a model plan
    (for example a recorded-dataset replay) must still use this exact envelope,
    so the decoder sees the same bytes as production.
    """
    integer(frame_index, "frame_index")
    if not isinstance(token, (list, tuple)) or len(token) != 64:
        raise BridgeError("token must have 64 elements")
    values = tuple(finite_f32(v) for v in token)
    header_fields = dict(v=4, endian="le", count=1, fields=FIELDS)
    if wla is not None:
        if not isinstance(wla, dict):
            raise BridgeError("wla metadata must be an object")
        header_fields["wla"] = wla
    header = json.dumps(header_fields, separators=(",", ":"), allow_nan=False).encode("utf-8")
    if len(header) >= HEADER_BYTES:
        raise BridgeError("leased header exceeds native 1280-byte capacity")
    packet = TOPIC + header.ljust(HEADER_BYTES, b"\0") + struct.pack("<64fq", *values, frame_index)
    if len(packet) != PACKET_BYTES:
        raise BridgeError("protocol-v4 packet has an unexpected length")
    return packet


def encode_leased_packet(plan, tick, frame_index, *, now_ns, clock, robot_boot_id, stop=False,
                         contract=None):
    """Preserve the v4 payload; add strictly typed original-window metadata.

    ``contract`` supplies the row count and rate of the served plan (30 rows at
    30 Hz native, 50 at 50 Hz for the tail-hands recipe); the native grid is the
    default for callers that predate selectable contracts.
    """
    steps = getattr(contract, 'valid_steps', 30)
    hz = getattr(contract, 'control_hz', 30)
    session_identity(plan.binding.session_id)
    if len(identity(plan.binding.request_id, "plan_id").encode("utf-8")) > 256:
        raise BridgeError("native plan_id must fit 256 UTF-8 bytes")
    integer(frame_index, "frame_index")
    if type(stop) is not bool:
        raise BridgeError("stop must be boolean")
    if tick.plan_id != plan.binding.request_id or not 0 <= tick.index < steps:
        raise BridgeError("tick does not belong to this plan")
    if not stop:
        clock.require(now_ns, robot_boot_id)
        if plan.binding.anchor_ns < clock.local_start_ns:
            raise BridgeError("plan anchor precedes the measured clock-mapping interval")
        if plan.valid_until_ns != plan.binding.anchor_ns + SECOND_NS:
            raise BridgeError("original plan deadline was changed")
        # The plan owns exactly its own rows. Nothing extends, repeats or retimes
        # the last one: a gap simply publishes no token and the controller keeps
        # standing on its local reference until a newer plan arrives.
        if not plan.binding.anchor_ns <= now_ns < plan.binding.anchor_ns + SECOND_NS:
            raise BridgeError("cannot send an expired or future plan")
        expected_index = (now_ns - plan.binding.anchor_ns) * hz // SECOND_NS
        if not 0 <= expected_index < steps or tick.index != expected_index:
            raise BridgeError(f"tick is not the current {hz} Hz row")
    anchor = clock.convert(plan.binding.anchor_ns)
    # The clock map is frozen for the stream: a later mapping must never extend
    # the current plan's receiver deadline or alter its immutable metadata.
    expires = integer(anchor + 3 * SECOND_NS - clock.uncertainty_ns, "expires_ns")
    sent = clock.convert(now_ns)
    wla = dict(schema=SCHEMA, session=plan.binding.session_id,
               plan=plan.binding.request_id, plan_seq=plan.binding.seq,
               anchor_ns=anchor, expires_ns=expires, sent_ns=sent,
               uncertainty_ns=clock.uncertainty_ns,
               clock_valid_until_ns=clock.robot_valid_until_ns,
               index=tick.index, stop=stop)
    return encode_v4_packet(tick.motion, frame_index, wla=wla)


class BodyPlanStream:
    """Single-threaded, bounded sender core; sink.send(bytes) must not block.

    One stream owns one pinned session, one clock map, and one sink. The sink
    must be NEW, connected only to the patched receiver's wla_pose topic, and
    already owned by the integrating runtime. No automatic arm/enable occurs.
    Serialization and send errors latch the stream closed. stop is best effort;
    transport loss/SIGKILL require the native watchdog, never Python finally.
    """
    def __init__(self, session, clock, sink, *, robot_boot_id, continuous=False):
        self.continuous = continuous
        session_identity(session.session_id)
        if session.closed:
            raise BridgeError("cannot create a stream for a closed session")
        if clock.robot_boot_id != robot_boot_id:
            raise BridgeError("robot boot identity mismatch")
        self.session, self.clock, self.sink = session, clock, sink
        self.robot_boot_id = robot_boot_id
        # The plan's row count and rate are properties of the served contract.
        self.contract = getattr(getattr(session, 'selection', None), 'contract', None)
        self.next_frame = 0
        self.last_plan = self.last_tick = None
        self.closed = False
        self.stop_error = None
        self.last_sent_ns = -1
        self.next_due_ns = None
        self.grid_anchor_ns = None
        self.previous_clock = None
        self.plan_clock = None
        self.clock_plan = None

    def renew_clock(self, mapping):
        """Renew evidence without changing an already-emitted plan's mapping."""
        if mapping.robot_boot_id != self.robot_boot_id:
            raise BridgeError('robot boot identity changed during clock renewal')
        self.previous_clock, self.clock = self.clock, mapping

    def emit_once(self, *, now_ns=time.monotonic_ns):
        if self.closed:
            raise BridgeError("stream is closed; create a fresh session")
        try:
            now = now_ns()
            self.clock.require(now, self.robot_boot_id)
            tick = self.session.select(now)
            if tick is None:
                if not self.continuous:
                    self.stop("no unexpired plan", now_ns=now_ns)
                return None
            plan = self.session.active_plan
            if plan is not self.clock_plan:
                mapping = self.clock
                if plan.binding.anchor_ns < mapping.local_start_ns:
                    mapping = self.previous_clock
                if mapping is None:
                    raise BridgeError('plan has no measured clock mapping')
                self.clock_plan, self.plan_clock = plan, mapping
            self.plan_clock.require(now, self.robot_boot_id)
            if self.next_due_ns is not None and now < self.next_due_ns:
                return None
            # No catch-up burst after scheduler stalls. Every emission selects
            # the current row using the original observation anchor.
            frame = self.next_frame
            packet = encode_leased_packet(plan, tick, frame, now_ns=now,
                                          clock=self.plan_clock, robot_boot_id=self.robot_boot_id,
                                          contract=self.contract)
            checked = now_ns()
            self.clock.require(checked, self.robot_boot_id)
            self.plan_clock.require(checked, self.robot_boot_id)
            current = self.session.select(checked)
            if current is None:
                if not self.continuous:
                    self.stop("expired during serialization", now_ns=now_ns)
                return None
            if checked <= self.last_sent_ns:
                raise BridgeError("send clock did not advance")
            if current.plan_id != tick.plan_id or current.index != tick.index:
                return None  # discard, never send a row crossed during packing
            # Reserve the frame before I/O: an ambiguous send cannot reuse it.
            self.next_frame += 1
            self.last_plan, self.last_tick = plan, tick
            self.sink.send(packet)
            self.last_sent_ns = checked
            if self.grid_anchor_ns is None:
                self.grid_anchor_ns = plan.binding.anchor_ns
            # One absolute 50 Hz grid for the session, including plan changes.
            # Changing observation anchors must not reset the sender cadence.
            self.next_due_ns = self.grid_anchor_ns + (
                (checked - self.grid_anchor_ns) // CONTROL_PERIOD_NS + 1
            ) * CONTROL_PERIOD_NS
            return dict(now_ns=checked, plan_id=tick.plan_id, index=tick.index,
                        frame_index=frame, packet_hex=packet.hex(),
                        left_radians=list(tick.left_radians), right_radians=list(tick.right_radians))
        except BaseException as error:
            self.stop(type(error).__name__, now_ns=now_ns)
            raise

    def stop(self, reason, *, now_ns=time.monotonic_ns, close_sink=True):
        """Stop publishing. This is NOT a robot stop.

        The protocol-v4 receiver has no stop field: a packet carrying `wla.stop`
        or a zero token would be decoded as an ordinary motion token. This
        sender therefore never emits one. Stopping the robot is the operator's
        local `o`/`O` or the hardware e-stop.
        """
        if self.closed:
            return
        self.closed = True
        self.session.abort(reason)
        try:
            if close_sink:
                self.sink.close()
        except BaseException as error:
            self.stop_error = f"{self.stop_error or ''}; close: {type(error).__name__}: {error}"


def stream_plan(stream, *, now_ns=time.monotonic_ns,
                sleep_ns=lambda ns: time.sleep(ns / SECOND_NS), should_stop=lambda: False):
    """Run the remaining absolute 20 ms ticks of ONE already-bound plan.

    No inference, disk writes, process starts or hand commands occur here.
    A runtime can use emit_once() in its own asynchronous inference loop.
    """
    rows = []
    try:
        while not stream.closed:
            if should_stop():
                break
            row = stream.emit_once(now_ns=now_ns)
            if row is not None:
                rows.append(row)
            if stream.closed:
                break
            now = now_ns()
            # Retry boundary-crossed serialization after 1 ms, not a busy loop.
            target = stream.next_due_ns if stream.next_due_ns is not None else now + 1_000_000
            sleep_ns(max(1_000_000, target - now))
    finally:
        stream.stop("stream ended", now_ns=now_ns)
    return rows


class MemorySink:
    """Test/capture sink. It has no network implementation or socket handle."""
    def __init__(self):
        self.packets = []
        self.closed = False

    def send(self, packet):
        if self.closed:
            raise BridgeError("memory sink is closed")
        self.packets.append(packet)

    def close(self):
        self.closed = True


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["offline-check"])
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--request", type=Path, required=True)
    parser.add_argument("--response", type=Path, required=True)
    parser.add_argument("--received-ns", type=int, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    selection = load_selection(args.bundle)
    if 'experiments' not in args.output.resolve().parts:
        raise BridgeError('output must be under experiments')
    args.output.mkdir(parents=True, exist_ok=False)
    report = dict(passed=False, mode="offline-check", robot_commands_sent=0,
                  model_selection=selection.as_record(), bundle_id=selection.bundle_id,
                  robot_command_sockets=0, control_ticks=0, physical_control_ready=False,
                  current_robot_observations=False, clock_domain="simulated",
                  native_receiver_validated=False, hands_sent=False,
                  source_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest())
    try:
        req, resp = read_json(args.request), read_json(args.response)
        session = PlanSession(session_identity(req["session_id"]), selection=selection)
        session.begin(req, now_ns=args.received_ns)
        session.accept(resp, now_ns=args.received_ns)
        fake = SimulatedClock(args.received_ns)
        mapping = ClockMapping(req["anchor_ns"], req["anchor_ns"] + 2 * SECOND_NS,
                               0, 0, "SIMULATED-NOT-A-ROBOT")
        sink = MemorySink()
        stream = BodyPlanStream(session, mapping, sink, robot_boot_id=mapping.robot_boot_id)
        rows = stream_plan(stream, now_ns=fake.now_ns, sleep_ns=fake.sleep_ns)
        if not rows:
            raise BridgeError("no unexpired rows captured")
        save_json(args.output / "trace.json", dict(ticks=rows))
        for i, packet in enumerate(sink.packets):
            with (args.output / f"packet-{i:03d}.bin").open("xb") as handle:
                handle.write(packet)
        report.update(passed=True, captured_ticks=len(rows), captured_stop_packets=1,
                      first_index=rows[0]["index"], last_index=rows[-1]["index"],
                      stop_error=stream.stop_error,
                      packet_sha256=[hashlib.sha256(p).hexdigest() for p in sink.packets])
    except (Exception, KeyboardInterrupt) as error:
        report["error"] = f"{type(error).__name__}: {error}"
    save_json(args.output / "report.json", report)
    print(json.dumps(report, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
