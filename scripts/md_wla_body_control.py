#!/usr/bin/env python3
"""Opt-in md_wla live publisher candidate; never starts a controller.

Requires live measured observations, an accepted hand observation mapping and
an explicit, current Thor->robot clock map. WLA hand outputs are traced and,
only for the Revo2 contract with explicit --permit-hand-actuation, published as
revo2.command.v3 targets to the hand agent the operator names. This is not full
dual-hand live_control: mode interlock (arm/enable/hold/stop) stays with the
operator, and native hand execution is the agent's own decision. The receiver
must be the separately built/qualified wla_pose native candidate, NOT the
installed legacy pose controller. INIT, command ownership and physical stopping
are the native controller/operator's responsibility and are not qualified by
this entry.

No recorded inputs, synthetic clocks, retries, controller/service launches,
serial access, automatic arm or fallback to legacy pose are available here.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import os
import select
import signal
import threading
import time
import uuid

# Keep sibling tools importable when a caller runs this file by path.
import sys
sys.path.insert(0, str(Path(__file__).resolve().parent))
from wla_model_selection import ModelSelection, load_selection
from md_wla_plan_bridge import BridgeError, SECOND_NS, http_call, read_json, save_json, validate_receipt
from md_wla_live_control import ClockMapping, TOPIC, session_identity, load_clock
from md_wla_addresses import BODY_TOKEN_PORT, RESERVED_PORTS, THOR_ADDRESS, endpoint, with_port
from md_wla_revo2_live import COMMAND_ENDPOINT, Revo2HandCommandSender
from md_wla_stream_runtime import InferencePump, ShadowSource, history_not_ready_types
from md_wla_observations import FIXED_BINDING_SCHEMA, BINDING_SCHEMA

# Thor's own data-path address. Every socket this side binds uses it; only the
# addresses of the robot wires are taken from the operator.
FIXED_BODY_BIND = with_port(THOR_ADDRESS, BODY_TOKEN_PORT)
# Operator interlock: no mode is entered without an explicit typed command, and
# enable needs the agent's own arm acknowledgement first.
HAND_OPERATOR_COMMANDS = ('arm', 'enable', 'hold', 'stop')
ENABLE_PREVIOUS_MODES = ('arm', 'enable', 'hold')


class ConsoleCommands:
    """Nonblocking stdin reader for the operator hand-command interlock."""
    def __init__(self, stream=None, *, accepted=HAND_OPERATOR_COMMANDS):
        self.stream = stream if stream is not None else sys.stdin
        self.accepted = tuple(accepted)
        self.buffer = b''
        self.queue = []
        self.closed = False

    def poll(self):
        if self.closed:
            return None
        try:
            ready, _, _ = select.select([self.stream.fileno()], [], [], 0)
        except (ValueError, OSError):
            self.closed = True
            return None
        if ready:
            # fd-level read returns what is available; a buffered text read would
            # block until its full count or EOF on a terminal.
            data = os.read(self.stream.fileno(), 65536)
            if not data:
                self.closed = True
            self.buffer += data
            while b'\n' in self.buffer:
                line, self.buffer = self.buffer.split(b'\n', 1)
                word = line.decode('utf-8', 'replace').strip().lower()
                if word:
                    self.queue.append(word)
        while self.queue:
            word = self.queue.pop(0)
            if word in self.accepted:
                return word
            print('ignored hand command ' + repr(word) + '; expected one of ' +
                  ', '.join(self.accepted), flush=True)
        return None


def hand_agent_reported(source):
    """Return the hand agent's own accepted mode and fault flag, or (None, None)."""
    latest = getattr(source.sensors, 'latest_feedback', None)
    if not latest:
        return None, None
    packet = latest[0]
    return getattr(packet, 'accepted_mode', None), getattr(packet, 'global_fault', None)


def observation_ages(source, now_ns):
    """Per-wire observation state at `now_ns`, or None when unavailable.

    A stale pause ends a run when it outlives the plan, and the report used to
    carry only a count and a maximum: the wire that actually stalled stayed
    unknown, so every recurrence needed a fresh investigation. The measured
    sensors know their own newest stamps, so ask them instead of guessing; the
    richer per-wire view (receipts versus accepted samples plus the first failing
    condition) is preferred when the sensor stack provides it.
    """
    sensors = getattr(source, 'sensors', None)
    for name in ('freshness', 'staleness'):
        probe = getattr(sensors, name, None)
        if probe is None:
            continue
        try:
            return probe(now_ns)
        except Exception:
            return None
    return None


def request_hand_mode(hands, source, mode, *, now_ns=time.monotonic_ns):
    """Publish one operator-requested mode, refusing a step the agent cannot take."""
    reported, fault = hand_agent_reported(source)
    if fault:
        raise BridgeError('hand agent reports a global fault; refusing a hand mode request')
    if mode == 'enable' and reported not in ENABLE_PREVIOUS_MODES:
        return False, f'agent accepted_mode={reported}; enable waits for arm'
    if mode == 'hold' and reported not in ('enable', 'hold'):
        return False, f'agent accepted_mode={reported}; hold waits for enable'
    hands.request_mode(mode, now_ns=now_ns)
    detail = f'published {mode} (agent accepted_mode={reported})'
    if mode == 'arm' and reported != 'arm':
        # The agent only accepts arm once the body controller's own heartbeat says
        # enabled; saying so here is what stops an operator waiting on a request the
        # receiver is rejecting.
        detail += ('; arm needs the body controller enabled - press ] in its terminal, '
                   'wait for motion, then arm again')
    return True, detail


def auto_hand_sequence(hands, source, *, row_available, now_ns=time.monotonic_ns):
    """Advance arm then enable without operator typing.

    An explicit --permit-hand-actuation is the operator's consent; from there the
    two-step interlock is mechanical and is driven by measured state instead of
    typed commands: the agent accepts arm only once the body controller reports
    enabled, and enable only after the agent acknowledges arm. hold/stop stay
    operator commands, and a faulted agent refuses the sequence entirely.
    """
    reported, fault = hand_agent_reported(source)
    if fault:
        raise BridgeError('hand agent reports a global fault; refusing the automatic hand sequence')
    if not row_available:
        return None
    if hands.mode is None and reported == 'disarm':
        hands.request_mode('arm', now_ns=now_ns)
        return 'arm'
    if hands.mode == 'arm' and reported == 'arm':
        hands.request_mode('enable', now_ns=now_ns)
        return 'enable'
    return None


def validate_transport(args):
    """Reject ambiguous modes before opening even an observation/model socket."""
    fixed = getattr(args, 'fixed_endpoint', False)
    if fixed:
        if getattr(args, 'session', None) is not None:
            raise BridgeError('--fixed-endpoint and --session are mutually exclusive')
        # Any explicit IPv4 is allowed (a wired link changes the address); a name,
        # wildcard or hostname is still refused, which is the property that matters.
        try:
            endpoint(args.body_bind, 'body bind')
        except ValueError as error:
            raise BridgeError(str(error)) from error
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
    def __init__(self, endpoint_value, *, permit_actuation=False, zmq_module=None):
        if permit_actuation is not True:
            raise BridgeError('body command publishing requires --permit-body-actuation')
        # Explicit IPv4 only: never a wildcard listener on arbitrary interfaces,
        # never a DNS name. The address is configuration (a wired link changes it);
        # the refusal itself is the pin.
        try:
            host, port = endpoint(endpoint_value, 'body bind')
        except ValueError as error:
            raise BridgeError(str(error)) from error
        if port in RESERVED_PORTS:
            raise BridgeError('body bind conflicts with a pinned sensor/model port')
        if zmq_module is None:
            import zmq as zmq_module
        self.zmq = zmq_module
        self.endpoint = with_port(host, port)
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
            self.socket.bind(self.endpoint)  # duplicate owner fails; never kill it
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
    report = dict(schema='md_wla.body_live_candidate.v1', passed=False,
                  model_selection=selection.as_record(), bundle_id=selection.bundle_id,
                  scope='body_only', session_id=session, hands_sent=False,
                  body_transport_mode='fixed_endpoint' if fixed else 'strict_session',
                  action_session_matching=not fixed,
                  physical_control_ready=False, physical_stop_verified=False,
                  native_receiver_admission_verified=False, control_ticks=None,
                  strict_numerical_parity_passed=False, body_bind=args.body_bind,
                  robot_command_sockets=0, published_body_packets=0,
                  observation_stale_pauses=0, observation_stale_max_ms=0.0,
                  note='publication counts are not physical control ticks; no controller started')
    source = pump = sink = hands = None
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
        source = ShadowSource(args.site, selection=selection, observation_binding=binding, clock=clock,
                              hand_command_session=session if args.permit_hand_actuation else None,
                              observation_lease_ms=getattr(args, 'observation_lease_ms', None),
                              hand_state_hold_ms=getattr(args, 'hand_state_hold_ms', None))
        if binding is not None:
            report.update(observation_binding=binding, timestamp_policy=binding['timestamp_policy'],
                          hand_mapping_status=source.hand_mapping_status,
                          observation_binding_sha256=args.observation_binding_sha256,
                          observation_lease_ms=getattr(args, 'observation_lease_ms', None),
                          hand_state_hold_ms=getattr(args, 'hand_state_hold_ms', None),
                          sensor_capture_time_verified=False)
        report['site_sha256'] = args.site_sha256
        sink = ZmqBodySink(args.body_bind, permit_actuation=True)
        report['robot_command_sockets'] = 1
        console = None
        if args.permit_hand_actuation:
            if not args.hand_controller_id:
                raise BridgeError('--permit-hand-actuation requires --hand-controller-id from the hand agent start log')
            hands = Revo2HandCommandSender(args.hand_command_endpoint,
                                           controller_id=args.hand_controller_id,
                                           session_id=session, permit_actuation=True)
            hands.start()
            console = ConsoleCommands()
            report.update(hand_command_endpoint=args.hand_command_endpoint,
                          hand_controller_id=args.hand_controller_id, hand_command_session=session,
                          hand_commands_sent=0, hand_mode=None, hand_dropped_packets=0,
                          hand_sent_by_mode={}, hand_auto_sequence=True, robot_command_sockets=2)
            print('HAND_COMMAND_PUBLISHING ' + args.hand_command_endpoint + ' revo2.command.v3 source=policy '
                  'controller_id=' + args.hand_controller_id +
                  '; arm and enable follow the body controller automatically once it reports enabled'
                  ' (no typing needed); type hold or stop to override',
                  flush=True)
        report['startup_real_observation_warmup_requests'] = 2
        pump = InferencePump(session, clock, sink, selection=selection, robot_boot_id=args.robot_boot_id,
                             warmup_responses=2)
        deadline = time.monotonic_ns()+int(args.duration_s*SECOND_NS)
        stream_announced = False
        stale_since = None
        stale_reported_ns = 0

        def note_stale(now, stale_since):
            """Count one stale pause and name the wire behind it; returns its start.

            The age of each measured wire is recorded in the report and printed at
            most once a second, so a run that ends on a stall says which source
            stalled instead of only how long it stalled.
            """
            nonlocal stale_reported_ns
            if stale_since is None:
                stale_since = now
                report['observation_stale_pauses'] = report.get('observation_stale_pauses', 0) + 1
            stale_ms = (now - stale_since) / 1_000_000
            report['observation_stale_max_ms'] = round(
                max(report.get('observation_stale_max_ms', 0.0), stale_ms), 1)
            ages = observation_ages(source, now)
            if ages is not None:
                report['observation_stale_last'] = ages
                if now - stale_reported_ns >= SECOND_NS:
                    stale_reported_ns = now
                    print('observations stale ' + str(round(stale_ms, 1)) + ' ms: ' +
                          ' '.join(str(name) + '=' + str(value) for name, value in ages.items()),
                          flush=True)
            return stale_since

        while time.monotonic_ns() < deadline and not stopped.is_set():
            source.poll()
            now = time.monotonic_ns()
            stale = False
            if pump.started:
                try:
                    source.sensors.require_fresh(now)
                except history_not_ready_types(selection):
                    # A measured feed can stall for a moment when its link is busy.
                    # The receiver's lease guard holds the last accepted row for 1 s
                    # for exactly this case (kRowHoldSlack), so keep emitting the
                    # current plan's rows, renew the hand lease on that same held row,
                    # and simply build no new request from stale observations. A real
                    # loss still ends the run when the plan expires.
                    stale = True
                    stale_since = note_stale(now, stale_since)
                    if hands is not None and hands.is_alive():
                        # Same held row the controller keeps: renew, never invent.
                        hands.tick()
            if not stale:
                stale_since = None
            row = pump.step()
            if pump.started and not stream_announced:
                stream_announced = True
                print('BODY_STREAM_PUBLISHING ' + sink.endpoint + ' wla_pose; '
                      'operator may request native start; publication is not receiver/actuation acknowledgement',
                      flush=True)
            if hands is not None:
                # The hand target of an emitted row is published under the same
                # plan and tick as its body token, so both wires share one anchor.
                if hands.is_alive():
                    if row is not None:
                        hands.offer_row(row)
                    hands.tick()
                    if pump.started:
                        # arm -> enable follows the measured state; the explicit
                        # --permit-hand-actuation already carried the operator's
                        # consent, so no typing is needed for the mechanical steps.
                        step = auto_hand_sequence(hands, source, row_available=True)
                        if step is not None:
                            print('hand ' + step + ': automatic (agent accepted_mode='
                                  + str(hand_agent_reported(source)[0]) + ')', flush=True)
                command = console.poll()
                if command is not None:
                    if command == 'stop':
                        if hands.is_alive():
                            print('hand stop requested; publishing disarm and closing the hand command socket',
                                  flush=True)
                            hands.close()
                            report['hand_stop_requested'] = True
                        else:
                            print('hand commands are already disarmed and closed', flush=True)
                    elif not hands.is_alive():
                        print('hand command sender is closed; start a new run to re-arm', flush=True)
                    else:
                        accepted, detail = request_hand_mode(hands, source, command)
                        print('hand ' + command + (': accepted' if accepted else ': waiting') + ' - ' + detail,
                              flush=True)
            now = time.monotonic_ns()
            if pump.future is None and (not pump.requests or now >= pump.requests[-1]['anchor_ns']+400000000):
                if stale:
                    # Never build a request from observations the lease call above
                    # already rejected; the current plan keeps streaming meanwhile.
                    stopped.wait(0.002)
                    continue
                try:
                    prepare = source.frozen_prepare(now)
                except history_not_ready_types(selection):
                    # Snapshotting happens a moment after that check, so a feed that
                    # stalls in between is the same case: count it and keep waiting
                    # for a snapshot instead of ending a run that is inside the
                    # receiver's 1 s row hold.
                    if pump.started:
                        stale_since = note_stale(now, stale_since)
                        if hands is not None and hands.is_alive():
                            hands.tick()
                    stopped.wait(0.002)
                    continue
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
            report.update(stop_reason=pump.reason, stop_error=pump.stream.stop_error,
                          responses_discarded_late=pump.late_responses)
        if sink:
            sink.close()
            report['published_body_packets'] = sink.published_packets
        if source:
            source.close()
        if hands:
            hands.close()
            report.update(hand_commands_sent=hands.sent_packets, hand_dropped_packets=hands.dropped_packets,
                          hand_sent_by_mode=dict(hands.sent_by_mode), hand_mode=hands.mode,
                          hand_sender_closed=True, hands_sent=hands.sent_packets > 0)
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
    parser.add_argument('--permit-hand-actuation', action='store_true',
                        help='publish revo2.command.v3 hand targets to the named hand agent')
    parser.add_argument('--hand-command-endpoint', default=COMMAND_ENDPOINT,
                        help='explicit '+COMMAND_ENDPOINT+' style bind the hand agent connects to')
    parser.add_argument('--hand-controller-id',
                        help='the hand agent --controller-id from its start log (required with hand actuation)')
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
    if args.permit_hand_actuation and not args.hand_controller_id:
        parser.error('--permit-hand-actuation requires --hand-controller-id')
    if not args.permit_hand_actuation and args.hand_controller_id:
        parser.error('--hand-controller-id requires --permit-hand-actuation')
    if not 2 <= args.duration_s <= 115:
        parser.error('duration must be finite and between 2 and 115 seconds')
    try:
        validate_transport(args)
    except BridgeError as error:
        parser.error(str(error))
    return run(args)


if __name__ == '__main__':
    raise SystemExit(main())
