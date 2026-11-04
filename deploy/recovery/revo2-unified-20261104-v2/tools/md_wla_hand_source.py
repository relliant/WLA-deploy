#!/usr/bin/env python3
"""Select and relay one validated Revo2 hand-command source on the robot.

The selector deliberately has no hardware or SDK access.  It subscribes to one
explicit upstream endpoint and is the sole publisher bound to the physical
agent's loopback endpoint.  Upstream packets must already use the currently
verified ``revo2.command.v3`` wire form; in particular, this program neither
accepts nor removes a legacy ``controller_id`` field.
"""
from __future__ import annotations

import argparse
import importlib
import math
import os
from pathlib import Path
import signal
import sys
import time
import uuid

COMMAND_SCHEMA = "revo2.command.v3"
COMMAND_LEASE_MS = 200
OUTPUT_ENDPOINT = "tcp://127.0.0.1:5560"
READY_PREFIX = "HAND_SOURCE_READY:"
SOURCES = ("glove", "policy", "manual_test")
STOP_MODES = frozenset(("arm", "hold", "disarm", "stop"))
SIDES = ("left", "right")
MAX_BATCH = 64


class SelectorError(ValueError):
    """An endpoint or command is not safe to relay."""


def explicit_tcp_endpoint(value, label):
    if not isinstance(value, str) or not value.startswith("tcp://"):
        raise SelectorError(label + " must be tcp://<explicit-ipv4>:<port>")
    address, separator, port_text = value[6:].partition(":")
    parts = address.split(".")
    if (not separator or len(parts) != 4
            or any(not part.isdigit() for part in parts)
            or any(len(part) > 1 and part.startswith("0") for part in parts)):
        raise SelectorError(label + " must use an explicit IPv4 address")
    octets = [int(part) for part in parts]
    if any(part > 255 for part in octets) or address in ("0.0.0.0", "255.255.255.255"):
        raise SelectorError(label + " must use a non-wildcard IPv4 address")
    if (not port_text.isdigit() or (len(port_text) > 1 and port_text.startswith("0"))):
        raise SelectorError(label + " port must be plain decimal digits")
    port = int(port_text)
    if not 1024 <= port <= 65535:
        raise SelectorError(label + " port must be between 1024 and 65535")
    return "tcp://" + address + ":" + str(port)


def _integer(value, path, minimum=0):
    if type(value) is not int or value < minimum:
        raise SelectorError(f"{path} must be a built-in int >= {minimum}")
    return value


def _exact_dict(value, fields, path):
    if type(value) is not dict:
        raise SelectorError(path + " must be a dict")
    if set(value) != set(fields):
        unknown = sorted(set(value) - set(fields))
        missing = sorted(set(fields) - set(value))
        raise SelectorError(f"{path} fields invalid: missing={missing}, unknown={unknown}")
    return value


def _fallback_validate_command(value):
    """Strict dependency-free validation matching the current v3 wire form."""
    fields = ("schema", "session_id", "seq", "control_frame_index",
              "sender_monotonic_ns", "lease_ms", "source", "mode",
              "actuated_sides", "hands")
    packet = _exact_dict(value, fields, "command")
    if packet["schema"] != COMMAND_SCHEMA:
        raise SelectorError("command.schema must be revo2.command.v3")
    if type(packet["session_id"]) is not str or not packet["session_id"]:
        raise SelectorError("command.session_id must be a non-empty string")
    _integer(packet["seq"], "command.seq")
    _integer(packet["control_frame_index"], "command.control_frame_index")
    _integer(packet["sender_monotonic_ns"], "command.sender_monotonic_ns")
    _integer(packet["lease_ms"], "command.lease_ms", 1)
    if packet["lease_ms"] != COMMAND_LEASE_MS:
        raise SelectorError("command.lease_ms must be 200")
    if packet["source"] not in SOURCES or type(packet["source"]) is not str:
        raise SelectorError("command.source is not supported")
    if packet["mode"] not in STOP_MODES | {"enable"} or type(packet["mode"]) is not str:
        raise SelectorError("command.mode is not supported")
    if type(packet["actuated_sides"]) is not list or packet["actuated_sides"] != list(SIDES):
        raise SelectorError("command.actuated_sides must be ['left', 'right']")
    hands = _exact_dict(packet["hands"], SIDES, "command.hands")
    for side in SIDES:
        hand = _exact_dict(hands[side], ("target", "valid", "source_frame_index"),
                           "command.hands." + side)
        if type(hand["valid"]) is not bool:
            raise SelectorError("command hand valid must be bool")
        _integer(hand["source_frame_index"], "command hand source_frame_index")
        target = hand["target"]
        if type(target) not in (list, tuple) or len(target) != 6:
            raise SelectorError("command hand target must contain six values")
        for component in target:
            if type(component) not in (int, float) or not math.isfinite(component):
                raise SelectorError("command hand target must contain finite built-in numbers")
            if not 0.0 <= float(component) <= 1.0:
                raise SelectorError("command hand target must stay in [0, 1]")
        if packet["mode"] == "enable" and not hand["valid"]:
            raise SelectorError("enable requires valid hand targets")
        if packet["mode"] != "enable" and hand["valid"]:
            raise SelectorError("a stopping mode must not carry a valid target")
    return packet


def _checkout_contract_validator():
    """Load only the robot's explicit checkout contract, never site-packages.

    Deployment may override the workspace with ``MD_WLA_ROOT``.  If the checkout
    is absent (for example in a small test environment), callers use the strict
    local validator rather than accidentally importing an old installed package.
    """
    root = Path(os.environ.get(
        "MD_WLA_ROOT", str(Path(__file__).resolve().parent.parent))).resolve()
    source = root / "runtime" / "hand" / "revo2-sonic-integration" / "src"
    expected = source / "revo2_control" / "sonic_contract.py"
    if not expected.is_file():
        return None
    source_text = str(source.resolve())
    if source_text not in sys.path:
        sys.path.insert(0, source_text)
    module = importlib.import_module("revo2_control.sonic_contract")
    if Path(module.__file__).resolve() != expected.resolve():
        raise SelectorError("Revo2 contract module source mismatch")
    return module.validate_command


_CONTRACT_VALIDATOR = None
_CONTRACT_RESOLVED = False


def validate_command(value):
    """Apply strict relay constraints, then the pinned checkout when available."""
    global _CONTRACT_RESOLVED, _CONTRACT_VALIDATOR
    # The deployed contract permits topology subsets and may evolve independently.
    # The relay is deliberately narrower: it always emits both hands and therefore
    # first enforces its exact dual-hand, 200 ms, enable-valid wire contract.
    local_checked = _fallback_validate_command(value)
    if not _CONTRACT_RESOLVED:
        _CONTRACT_VALIDATOR = _checkout_contract_validator()
        _CONTRACT_RESOLVED = True
    if _CONTRACT_VALIDATOR is None:
        return local_checked
    checked = _CONTRACT_VALIDATOR(value)
    if getattr(checked, "schema", None) != COMMAND_SCHEMA:
        raise SelectorError("only revo2.command.v3 is accepted")
    return checked


def _stop_packet(session_id, seq, source, now_ns, frame=0):
    return {
        "schema": COMMAND_SCHEMA,
        "session_id": session_id,
        "seq": seq,
        "control_frame_index": frame,
        "sender_monotonic_ns": now_ns,
        "lease_ms": COMMAND_LEASE_MS,
        "source": source,
        "mode": "stop",
        "actuated_sides": list(SIDES),
        "hands": {
            side: {"target": [0.0] * 6, "valid": False,
                   "source_frame_index": frame}
            for side in SIDES
        },
    }


class HandSourceSelector:
    """Stateful one-source relay with replay and stale-session rejection."""

    def __init__(self, source, input_endpoint, output_endpoint=OUTPUT_ENDPOINT, *,
                 zmq_module=None, msgpack_module=None, clock=time.monotonic_ns,
                 output_session=None):
        if source not in SOURCES:
            raise SelectorError("source must be one of " + ", ".join(SOURCES))
        self.source = source
        self.input_endpoint = explicit_tcp_endpoint(input_endpoint, "input endpoint")
        output = explicit_tcp_endpoint(output_endpoint, "output endpoint")
        if output != OUTPUT_ENDPOINT:
            raise SelectorError("output endpoint is fixed at " + OUTPUT_ENDPOINT)
        self.output_endpoint = output
        if zmq_module is None:
            import zmq as zmq_module
        if msgpack_module is None:
            import msgpack as msgpack_module
        self.zmq = zmq_module
        self.msgpack = msgpack_module
        self.clock = clock
        self.output_session = output_session or uuid.uuid4().hex
        self.output_seq = 0
        self.input_session = None
        self.input_seq = None
        self.retired_sessions = set()
        # A target may pass only after the physical subscriber has observed a stop
        # for the current input session.  Keep this barrier across a missing
        # subscriber or saturated output queue; targets themselves are never kept.
        self.stop_required = True
        self.subscribers = 0
        self.context = self.input_socket = self.output_socket = None
        self.closed = False
        self.rejected = 0
        self.forwarded = 0

    def start(self):
        try:
            self.context = self.zmq.Context()
            self.input_socket = self.context.socket(self.zmq.SUB)
            self.input_socket.setsockopt(self.zmq.LINGER, 0)
            self.input_socket.setsockopt(self.zmq.RCVHWM, MAX_BATCH)
            self.input_socket.setsockopt(self.zmq.SUBSCRIBE, b"")
            self.input_socket.connect(self.input_endpoint)
            self.output_socket = self.context.socket(self.zmq.XPUB)
            self.output_socket.setsockopt(self.zmq.LINGER, 0)
            self.output_socket.setsockopt(self.zmq.SNDHWM, 2)
            self.output_socket.setsockopt(self.zmq.RCVHWM, 8)
            self.output_socket.setsockopt(self.zmq.SNDTIMEO, 0)
            self.output_socket.setsockopt(self.zmq.XPUB_NODROP, 1)
            self.output_socket.bind(self.output_endpoint)
        except BaseException:
            self.close(send_stop=False)
            raise
        return self

    def _drain_subscriptions(self):
        if self.output_socket is None:
            return
        for _ in range(16):
            try:
                event = self.output_socket.recv(flags=self.zmq.DONTWAIT)
            except self.zmq.Again:
                break
            if event:
                if event[0] == 1:
                    # XPUB identities are not exposed here.  Any new subscription
                    # can be a replacement physical process, so it must observe a
                    # stop before its first target even if another SUB still exists.
                    self.subscribers += 1
                    self.stop_required = True
                elif event[0] == 0:
                    self.subscribers = max(0, self.subscribers - 1)
                    self.stop_required = True

    def _send(self, packet):
        self._drain_subscriptions()
        if self.output_socket is None or self.subscribers <= 0:
            return False
        validate_command(packet)
        try:
            self.output_socket.send(self.msgpack.packb(packet, use_bin_type=True),
                                    flags=self.zmq.DONTWAIT)
        except self.zmq.Again:
            return False
        self.output_seq += 1
        self.forwarded += 1
        return True

    def _send_stop(self, frame=0):
        packet = _stop_packet(self.output_session, self.output_seq, self.source,
                              self.clock(), frame)
        sent = self._send(packet)
        if sent:
            self.stop_required = False
        return sent

    def _accept_input(self, packet):
        # Freshness starts at this receiver's local dequeue.  Upstream
        # sender_monotonic_ns belongs to another host's clock domain and is never
        # compared to this clock; the bounded batch is handled immediately and the
        # physical agent independently enforces its 200 ms local receive lease.
        validate_command(packet)
        session = packet["session_id"]
        seq = packet["seq"]
        if session in self.retired_sessions:
            raise SelectorError("input session is retired")
        changed = session != self.input_session
        if not changed:
            if seq <= self.input_seq:
                raise SelectorError("input sequence duplicate or rollback")
        elif self.input_session is not None:
            self.retired_sessions.add(self.input_session)
        self.input_session = session
        self.input_seq = seq
        return changed

    def _relay_packet(self, packet):
        mode = packet["mode"]
        if mode != "enable":
            return self._send_stop(packet["control_frame_index"])
        output = {
            "schema": COMMAND_SCHEMA,
            "session_id": self.output_session,
            "seq": self.output_seq,
            "control_frame_index": packet["control_frame_index"],
            "sender_monotonic_ns": self.clock(),
            "lease_ms": COMMAND_LEASE_MS,
            "source": self.source,
            "mode": "enable",
            "actuated_sides": list(packet["actuated_sides"]),
            "hands": {
                side: {
                    "target": list(packet["hands"][side]["target"]),
                    "valid": packet["hands"][side]["valid"],
                    "source_frame_index": packet["hands"][side]["source_frame_index"],
                } for side in SIDES
            },
        }
        return self._send(output)

    def process_payloads(self, payloads):
        """Consume one bounded batch, coalescing targets without crossing stops."""
        # Observe replacement subscriptions before deciding whether a target needs
        # a new stop barrier; draining only inside send() would discover them after
        # that decision and could let one target reach a new physical process first.
        self._drain_subscriptions()
        pending = None
        for payload in payloads:
            try:
                packet = self.msgpack.unpackb(payload, raw=False)
                changed = self._accept_input(packet)
            except Exception:
                self.rejected += 1
                continue
            if changed:
                pending = None
                self.stop_required = True
                self._send_stop(packet["control_frame_index"])
            if packet["mode"] == "enable":
                pending = packet
            else:
                pending = None
                # The session-change stop already provides this command's explicit
                # cancellation; do not duplicate it merely because the first packet
                # in a new session is itself a stopping mode.
                if not changed:
                    self.stop_required = True
                    self._relay_packet(packet)
        if pending is not None:
            if self.stop_required and not self._send_stop(pending["control_frame_index"]):
                return
            self._relay_packet(pending)

    def receive_batch(self):
        payloads = []
        for _ in range(MAX_BATCH):
            try:
                payloads.append(self.input_socket.recv(flags=self.zmq.DONTWAIT))
            except self.zmq.Again:
                break
        if payloads:
            self.process_payloads(payloads)
        return len(payloads)

    def run(self):
        poller = self.zmq.Poller()
        poller.register(self.input_socket, self.zmq.POLLIN)
        poller.register(self.output_socket, self.zmq.POLLIN)
        while not self.closed:
            events = dict(poller.poll(50))
            if self.output_socket in events:
                self._drain_subscriptions()
            if self.input_socket in events:
                self.receive_batch()

    def close(self, *, send_stop=True):
        if self.closed:
            return
        if send_stop and self.output_socket is not None:
            try:
                self._send_stop()
            except BaseException:
                pass
        self.closed = True
        for socket in (self.input_socket, self.output_socket):
            if socket is not None:
                try:
                    socket.close(linger=0)
                except BaseException:
                    pass
        self.input_socket = self.output_socket = None
        if self.context is not None:
            try:
                self.context.term()
            finally:
                self.context = None


def parser():
    result = argparse.ArgumentParser(
        description="Relay one validated Revo2 hand source to the physical agent")
    result.add_argument("--source", required=True, choices=SOURCES,
                        help="bounded diagnostic source label")
    result.add_argument("--input-endpoint", required=True,
                        help="tcp://<explicit Thor/AGX IPv4>:<port>")
    result.add_argument("--output-endpoint", default=OUTPUT_ENDPOINT,
                        help="fixed physical-agent endpoint (default: %(default)s)")
    return result


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        selector = HandSourceSelector(args.source, args.input_endpoint,
                                      args.output_endpoint).start()
    except (SelectorError, OSError, RuntimeError) as error:
        parser().error(str(error))
    stopping = False

    def request_stop(_signum, _frame):
        nonlocal stopping
        stopping = True
        selector.closed = True

    previous = {}
    for signum in (signal.SIGINT, signal.SIGTERM):
        previous[signum] = signal.signal(signum, request_stop)
    print(f"{READY_PREFIX} source={args.source} input={selector.input_endpoint} "
          f"output={selector.output_endpoint} session={selector.output_session}", flush=True)
    try:
        selector.run()
    finally:
        # request_stop marks the loop closed; temporarily clear it so close performs
        # the best-effort stop before releasing the unique XPUB bind.
        if stopping:
            selector.closed = False
        selector.close()
        for signum, handler in previous.items():
            signal.signal(signum, handler)
    return 0


if __name__ == "__main__":
    sys.exit(main())
