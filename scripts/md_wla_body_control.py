#!/usr/bin/env python3
"""Opt-in Job61877 BODY-ONLY live publisher candidate; never starts a controller.

Requires live measured observations, an accepted hand observation mapping and
an explicit, current Thor->robot clock map. WLA hand outputs are traced but never
published. This is not full dual-hand live_control. The receiver must be the
separately built/qualified wla_pose native candidate, NOT the installed legacy
pose controller. INIT, command ownership and physical stopping are the native
controller/operator's responsibility and are not qualified by this entry.

No recorded inputs, synthetic clocks, retries, controller/service launches,
serial access, automatic arm or fallback to legacy pose are available here.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import signal
import threading
import time
import uuid

# Isolated Python excludes sibling tools from its initial import path.
import sys
sys.path.insert(0, str(Path(__file__).resolve().parent))
from brainco_model_selection import ModelSelection, load_selection
from job61877_plan_bridge import BridgeError, SECOND_NS, http_call, read_json, save_json, validate_receipt
from job61877_live_control import ClockMapping, TOPIC, session_identity, load_clock
from job61877_stream_runtime import InferencePump, ShadowSource
from job61877_observations import FIXED_BINDING_SCHEMA, BINDING_SCHEMA

FIXED_BODY_BIND = 'tcp://192.168.103.188:5556'


def validate_transport(args):
    """Reject ambiguous modes before opening even an observation/model socket."""
    fixed = getattr(args, 'fixed_endpoint', False)
    if fixed:
        if getattr(args, 'session', None) is not None:
            raise BridgeError('--fixed-endpoint and --session are mutually exclusive')
        if args.body_bind != FIXED_BODY_BIND:
            raise BridgeError('fixed-endpoint mode requires '+FIXED_BODY_BIND)
        if not args.observation_binding or not args.observation_binding_sha256:
            raise BridgeError('fixed-endpoint mode requires a hash-pinned v2 observation binding')
    else:
        session_identity(args.session)
    return fixed


class ZmqBodySink:
    """Exclusive explicit bind, bounded queue, nonblocking single-part sends.

    XPUB_NODROP exposes queue saturation instead of silently queuing unlimited
    stale commands. A packet publication is NOT an acknowledgement of native
    admission or a physical tick. Initial no-subscriber packets can be dropped:
    the native receiver must join an already warm stream. Its own watchdog is
    authoritative for disconnect/SIGKILL, including loss of a final STOP packet.
    """
    def __init__(self, endpoint, *, permit_actuation=False, zmq_module=None):
        if permit_actuation is not True:
            raise BridgeError('body command publishing requires --permit-body-actuation')
        # Pinned topology; no wildcard/listener on arbitrary interfaces or DNS.
        prefix = 'tcp://192.168.103.188:'
        port = endpoint[len(prefix):] if isinstance(endpoint, str) and endpoint.startswith(prefix) else ''
        if not port.isdecimal() or not 1024 <= int(port) <= 65535 or str(int(port)) != port:
            raise BridgeError('body bind must be an explicit tcp://192.168.103.188:<port>')
        if int(port) in (5555, 5561, 18077):
            raise BridgeError('body bind conflicts with a pinned sensor/model port')
        if zmq_module is None:
            import zmq as zmq_module
        self.zmq = zmq_module
        self.context = self.socket = None
        self.closed = False
        self.published_packets = 0
        try:
            self.context = self.zmq.Context()
            self.socket = self.context.socket(self.zmq.XPUB)
            self.socket.setsockopt(self.zmq.LINGER, 0)
            self.socket.setsockopt(self.zmq.SNDHWM, 2)
            self.socket.setsockopt(self.zmq.RCVHWM, 2)
            self.socket.setsockopt(self.zmq.SNDTIMEO, 0)
            self.socket.setsockopt(self.zmq.XPUB_NODROP, 1)
            self.socket.bind(endpoint)  # duplicate owner fails; never kill it
        except BaseException:
            self.close()
            raise

    def send(self, packet):
        if self.closed:
            raise BridgeError('body sink is closed')
        if not isinstance(packet, bytes) or not packet.startswith(TOPIC) or len(packet) != 8+1280+264:
            raise BridgeError('only one leased wla_pose token64 packet may be published')
        # Drain bounded subscription events; never block or authorize on them.
        for _ in range(8):
            try:
                self.socket.recv(flags=self.zmq.DONTWAIT)
            except self.zmq.Again:
                break
        self.socket.send(packet, flags=self.zmq.DONTWAIT)
        self.published_packets += 1

    def close(self):
        if self.closed:
            return
        self.closed = True
        try:
            if self.socket is not None:
                self.socket.close(linger=0)
        finally:
            if self.context is not None:
                self.context.term()


def run(args, *, selection: ModelSelection | None = None):
    if not args.permit_body_actuation:
        raise BridgeError('explicit --permit-body-actuation is required before any connection')
    fixed = validate_transport(args)
    selection = selection if selection is not None else load_selection(args.bundle)
    # HTTP recurrence still needs a fresh identity. In fixed mode this is local
    # to the model/sender; the native wire retains it for logging only.
    session = uuid.uuid4().hex if fixed else args.session
    output = args.output.resolve()
    if 'experiments' not in output.parts:
        raise BridgeError('output must be under experiments')
    output.mkdir(parents=True, exist_ok=False)
    report = dict(schema='job61877.body_live_candidate.v1', passed=False,
                  model_selection=selection.as_record(), bundle_id=selection.bundle_id,
                  scope='body_only', session_id=session, hands_sent=False,
                  body_transport_mode='fixed_endpoint' if fixed else 'strict_session',
                  action_session_matching=not fixed,
                  physical_control_ready=False, physical_stop_verified=False,
                  native_receiver_admission_verified=False, control_ticks=None,
                  strict_numerical_parity_passed=False, body_bind=args.body_bind,
                  robot_command_sockets=0, published_body_packets=0,
                  note='publication counts are not physical control ticks; no controller started')
    source = pump = sink = None
    stopped = threading.Event()
    handlers = {}
    try:
        clock = load_clock(args.clock_map, args.clock_evidence,
                           robot_boot_id=args.robot_boot_id,
                           thor_boot_id=Path('/proc/sys/kernel/random/boot_id').read_text().strip(),
                           now_ns=time.monotonic_ns())
        if time.monotonic_ns()+int(args.duration_s*SECOND_NS) >= clock.local_end_ns-clock.uncertainty_ns:
            raise BridgeError('clock mapping does not cover the requested bounded run')
        # Require the same explicit observation-only profile as live-shadow.
        # Command roles in the legacy installed live_control are never invoked.
        profile = read_json(args.site)
        if profile.get('observations', {}).get('clock', {}).get('mode') != 'mapped_source':
            raise BridgeError('body publishing requires mapped source observation clocks')
        if hashlib.sha256(args.site.read_bytes()).hexdigest() != args.site_sha256:
            raise BridgeError('site differs from the frozen operator-selected file')
        for sig in (signal.SIGINT, signal.SIGTERM):
            handlers[sig] = signal.signal(sig, lambda *_: stopped.set())
        receipt = http_call('/receipt')
        validate_receipt(receipt, selection)
        report['model_receipt'] = receipt
        binding = read_json(args.observation_binding) if args.observation_binding else None
        if binding is not None:
            expected_schema = FIXED_BINDING_SCHEMA if fixed else BINDING_SCHEMA
            if binding.get('schema') != expected_schema:
                raise BridgeError('observation binding schema differs from selected transport mode')
            if not fixed and binding.get('session_id') != session:
                raise BridgeError('r3 observation binding and body sender session differ')
            if binding.get('clock_evidence_sha256') != read_json(args.clock_map)['evidence_sha256']:
                raise BridgeError('r3 observation binding uses different clock evidence')
            if hashlib.sha256(args.observation_binding.read_bytes()).hexdigest() != args.observation_binding_sha256:
                raise BridgeError('r3 observation binding differs from selected file')
        source = ShadowSource(args.site, selection=selection, observation_binding=binding, clock=clock)
        if binding is not None:
            report.update(observation_binding=binding, timestamp_policy=binding['timestamp_policy'],
                          hand_mapping_status=source.hand_mapping_status,
                          observation_binding_sha256=args.observation_binding_sha256,
                          sensor_capture_time_verified=False)
        report['site_sha256'] = args.site_sha256
        sink = ZmqBodySink(args.body_bind, permit_actuation=True)
        report['robot_command_sockets'] = 1
        report['startup_real_observation_warmup_requests'] = 2
        pump = InferencePump(session, clock, sink, selection=selection, robot_boot_id=args.robot_boot_id,
                             warmup_responses=2)
        deadline = time.monotonic_ns()+int(args.duration_s*SECOND_NS)
        stream_announced = False
        from md_wla.deploy.brainco.observation import HistoryNotReady
        while time.monotonic_ns() < deadline and not stopped.is_set():
            source.poll()
            now = time.monotonic_ns()
            if pump.started:
                source.sensors.require_fresh(now)
            pump.step()
            if pump.started and not stream_announced:
                stream_announced = True
                print('BODY_STREAM_PUBLISHING tcp://192.168.103.188:5556 wla_pose; '
                      'operator may request native start; publication is not receiver/actuation acknowledgement',
                      flush=True)
            now = time.monotonic_ns()
            if pump.future is None and (not pump.requests or now >= pump.requests[-1]['anchor_ns']+400000000):
                try:
                    prepare = source.frozen_prepare(now)
                except HistoryNotReady:
                    if pump.started:
                        raise
                else:
                    pump.request_next(prepare)
            stopped.wait(0.002)
        pump.stop('operator_signal' if stopped.is_set() else 'duration_elapsed')
        report['publisher_completed'] = bool(pump.ticks) and not pump.stream.stop_error
        # Deliberately no end-to-end "passed": this process has no DDS/hand
        # acknowledgement or evidence of a physically safe stop.
    except (Exception, KeyboardInterrupt) as error:
        report['error'] = f'{type(error).__name__}: {error}'
    finally:
        if pump:
            pump.stop(report.get('error', 'body publisher ended'))
            report.update(stop_reason=pump.reason, stop_error=pump.stream.stop_error)
        if sink:
            sink.close()
            report['published_body_packets'] = sink.published_packets
        if source:
            source.close()
        for sig, handler in handlers.items():
            signal.signal(sig, handler)
        if pump:
            save_json(output/'trace.json', dict(events=pump.events, ticks=pump.ticks))
            for i, req in enumerate(pump.requests):
                save_json(output/f'request-{i:03d}.json', req)
            for i, resp in enumerate(pump.responses):
                save_json(output/f'response-{i:03d}.json', resp)
        save_json(output/'report.json', report)
    print(json.dumps(dict(output=str(output), **report), indent=2))
    return 0 if report.get('publisher_completed') and 'error' not in report else 1


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--permit-body-actuation', action='store_true')
    transport = parser.add_mutually_exclusive_group(required=True)
    transport.add_argument('--session', help='legacy strict shared session')
    transport.add_argument('--fixed-endpoint', action='store_true',
                           help='r4 fixed receiver; fresh local model session, no robot session matching')
    parser.add_argument('--bundle', type=Path, required=True)
    parser.add_argument('--site', type=Path, required=True)
    parser.add_argument('--site-sha256', required=True)
    parser.add_argument('--observation-binding', type=Path)
    parser.add_argument('--observation-binding-sha256')
    parser.add_argument('--clock-map', type=Path, required=True)
    parser.add_argument('--clock-evidence', type=Path, required=True)
    parser.add_argument('--robot-boot-id', required=True)
    parser.add_argument('--body-bind', default=FIXED_BODY_BIND)
    parser.add_argument('--duration-s', type=float, default=5.0)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args(argv)
    if bool(args.observation_binding) != bool(args.observation_binding_sha256):
        parser.error('r3 observation binding requires its selected SHA256')
    if not args.permit_body_actuation:
        parser.error('--permit-body-actuation is required; default is no publishing')
    if not 2 <= args.duration_s <= 115:
        parser.error('duration must be finite and between 2 and 115 seconds')
    try:
        validate_transport(args)
    except BridgeError as error:
        parser.error(str(error))
    return run(args)


if __name__ == '__main__':
    raise SystemExit(main())
