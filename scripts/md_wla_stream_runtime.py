#!/usr/bin/env python3
"""Overlapped inference and absolute-time token streaming for md_wla.

The reusable InferencePump owns the session and sender on ONE thread; only input
encoding and HTTP run in its worker. The CLI offers recorded-smoke and live-shadow
with MemorySink ONLY. It cannot open robot command sockets or start controllers.
A hardware launcher must separately supply an owned, qualified sink and a measured
Thor->robot clock map; this module does not assert that such a launcher exists.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import signal
import threading
import time
import uuid
import sys

# Keep sibling tools importable under the documented -I -B entry.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from md_wla_plan_bridge import (
    MODEL_URL, BridgeError, PlanSession, SECOND_NS, http_call, integer,
    prepare_recorded_request, read_json, save_json, validate_receipt,
)
from wla_model_selection import ModelSelection, load_selection
from md_wla_live_control import BodyPlanStream, ClockMapping, MemorySink, PACKET_LEASE_NS, load_clock


class InferencePump:
    """One pending request, no concurrent session/sink access, no automatic retry.

    prepare(session_id, seq) runs in the worker and returns a newly captured input
    request. Submission to HTTP happens only AFTER begin() reserves its identity
    on the loop thread. An older plan remains selectable during both worker stages,
    within its original deadline. Any output gap or expiry closes the session even
    if a fresh replacement response is waiting: a native fault must never be revived.
    step() must be called frequently, independently of the inference cadence.
    """
    def __init__(self, session_id, mapping, sink, *, selection: ModelSelection, robot_boot_id,
                 infer=lambda request: http_call('/infer', request), executor=None,
                 warmup_responses=0):
        if type(warmup_responses) is not int or not 0 <= warmup_responses <= 4:
            raise BridgeError('warmup responses must be an integer between 0 and 4')
        self.warmup_responses = warmup_responses
        self.selection = selection
        self.session = PlanSession(session_id, selection=selection)
        self.stream = BodyPlanStream(self.session, mapping, sink, robot_boot_id=robot_boot_id)
        self.infer = infer
        self.executor = executor or ThreadPoolExecutor(max_workers=1, thread_name_prefix='md_wla-http')
        self.owns_executor = executor is None
        self.future = None
        self.phase = None
        self.started = False
        self.closed = False
        self.last_now_ns = -1
        self.requests = []
        self.responses = []
        self.ticks = []
        self.events = []
        self.reason = None

    def request_next(self, prepare):
        if self.closed or self.session.closed:
            raise BridgeError('pump is closed; a new session is required')
        if self.future is not None:
            raise BridgeError('only one input preparation/inference may be outstanding')
        try:
            self.future = self.executor.submit(prepare, self.session.session_id, self.session.last_seq + 1)
            self.phase = 'prepare'
        except BaseException:
            self.stop('input submission failed')
            raise

    def step(self, *, now_ns=time.monotonic_ns):
        if self.closed:
            raise BridgeError('pump is closed; a new session is required')
        try:
            now = integer(now_ns(), 'now_ns')
            if now < self.last_now_ns:
                raise BridgeError('runtime clock moved backwards')
            self.last_now_ns = now
            self.stream.clock.require(now, self.stream.robot_boot_id)
            if self.started:
                active = self.session.active_plan
                if active is None or now >= active.binding.anchor_ns + 3 * SECOND_NS:
                    raise BridgeError('active plan expired before replacement; session cannot resume')
                if now - self.stream.last_sent_ns >= PACKET_LEASE_NS - self.stream.clock.uncertainty_ns:
                    raise BridgeError('sender output gap exhausted native packet lease')
            if self.session.pending is not None and now >= self.session.pending.anchor_ns + SECOND_NS:
                raise BridgeError('pending inference exceeded original plan deadline')
            if self.future is not None and self.future.done():
                result = self.future.result()
                self.future = None
                if self.phase == 'prepare':
                    # Preparation owns its returned object; no caller mutates it
                    # afterwards. Only this loop reserves or advances the session.
                    self.session.begin(result, now_ns=now)
                    self.requests.append(result)
                    self.events.append(dict(event='request', now_ns=now, seq=result['seq'],
                                            request_id=result['request_id'], anchor_ns=result['anchor_ns']))
                    self.future = self.executor.submit(self.infer, result)
                    self.phase = 'infer'
                else:
                    self.responses.append(result)
                    self.session.accept(result, now_ns=now)
                    self.events.append(dict(event='response', now_ns=now,
                                            plan_id=result['plan_id'], anchor_ns=result['anchor_ns']))
                    self.phase = None
                    if not self.started and len(self.responses) <= self.warmup_responses:
                        # Warm only with current observations and valid responses.
                        # Never send these rows, rebase their anchors or renew them.
                        self.session.active_plan = None
                        self.events.append(dict(event='startup_warmup_discard', now_ns=now,
                                                plan_id=result['plan_id'],
                                                valid_until_ns=result['valid_until_ns']))
            if self.session.active_plan is not None:
                row = self.stream.emit_once(now_ns=now_ns)
                if self.stream.closed:
                    raise BridgeError('sender closed: ' + str(self.session.stop_reason))
                if row is not None:
                    self.started = True
                    self.ticks.append(row)
                return row
            return None  # first request has no plan yet; never emit a zero token
        except BaseException as error:
            self.stop(str(error), now_ns=now_ns)
            raise

    def stop(self, reason, *, now_ns=time.monotonic_ns):
        if self.closed:
            return
        self.closed, self.reason = True, str(reason)
        # Revoke output and attempt STOP BEFORE waiting on HTTP or writing files.
        self.stream.stop(reason, now_ns=now_ns)
        if self.future is not None:
            self.future.cancel()
        if self.owns_executor:
            self.executor.shutdown(wait=False, cancel_futures=True)


class RecordedSource:
    """Time-translation is diagnostic ONLY; never presented as live observations."""
    def __init__(self, path, *, selection: ModelSelection):
        self.selection = selection
        self.base = read_json(path)

    def prepare(self, session_id, seq):
        result = prepare_recorded_request(self.base, session_id, selection=self.selection)
        result.update(seq=seq, reset=(seq == 0))
        return result

    def poll(self):
        pass

    def close(self):
        pass


class ShadowSource:
    """Reuse installed training-history and measured-state helpers, SUB only."""
    def __init__(self, path, *, selection: ModelSelection, observation_binding=None, clock=None):
        self.selection = selection
        if selection.contract.hand_mapping_module is None:
            raise BridgeError(
                'live shadow is implemented for the brainco hand contract only: the '
                f'{selection.contract.name} contract needs a raw_state{selection.contract.state_width} '
                'assembly from Revo2 SDK feedback and its own site semantics, which are not implemented yet')
        from md_wla.deploy.brainco.site import validate_site_profile
        from md_wla.deploy.brainco.hand_mapping import HandMapping
        from md_wla.deploy.brainco.live import LiveSensors
        self.profile = read_json(path)
        validate_site_profile(self.profile, permit_actuation=False)
        if self.profile['mode'] != 'live_shadow':
            raise BridgeError('this CLI accepts only a live_shadow site')
        if self.profile['policy']['url'] != MODEL_URL or self.profile['policy']['argv'] is not None:
            raise BridgeError('use the existing pinned loopback service without launching a model')
        if Path(self.profile['bundle']).resolve() != selection.bundle_path:
            raise BridgeError('site bundle differs from the immutable model selection')
        calibration = read_json(self.profile['calibration'])
        if calibration.get('schema') == 'md_wla_brainco.user_confirmed_hand_mapping.v1':
            if observation_binding is None:
                raise BridgeError('confirmed identity hand mapping requires an explicit r3 binding')
            from md_wla_brainco_confirmed_mapping import ConfirmedIdentityMapping
            mapping = ConfirmedIdentityMapping(calibration)
            self.hand_mapping_status = mapping.status
        else:
            mapping = HandMapping.from_manifest(calibration)
            if not mapping.physical_ready:
                raise BridgeError('measured hand mapping required; no synthetic/zero-filled fallback')
            self.hand_mapping_status = 'physical_verified'
        if observation_binding is not None:
            if clock is None:
                raise BridgeError('r3 observations require a measured clock map')
            from md_wla_observations import make_r3_sensors
            self.sensors = make_r3_sensors(self.profile, mapping, observation_binding, clock)
        else:
            self.sensors = LiveSensors(self.profile, mapping)
        self.sensors.start()

    def poll(self):
        self.sensors.poll()

    def prepare(self, session_id, seq):
        # This method is intentionally not called in the worker. frozen_prepare
        # below snapshots subscriber-owned state on the loop thread instead.
        raise RuntimeError('use frozen_prepare for live observations')

    def frozen_prepare(self, now):
        from md_wla.deploy.brainco.wire import encode_frames
        history_identity = self.selection.observation_module().history_identity
        frames, states, times = self.sensors.snapshot(now)
        description = self.profile['description']
        contract = self.selection.contract
        def encode(session_id, seq):
            return dict(schema=contract.request_schema, bundle_id=self.selection.bundle_id,
                        session_id=session_id, request_id=uuid.uuid4().hex,
                        seq=seq, reset=(seq == 0), anchor_ns=int(times[-1]),
                        # This exact md_wla API validates chronological times
                        # but does not accept a history_order JSON extension.
                        history_times_ns=list(times),
                        history_valid=[True] * 4,
                        history_id=history_identity(frames, states, times, description),
                        frames_rgb=encode_frames(frames), **{contract.state_field: states.tolist()},
                        description=description, noise_seed=0)
        return encode

    def close(self):
        self.sensors.close()


def run_capture(args, *, selection: ModelSelection | None = None):
    selection = selection if selection is not None else load_selection(args.bundle)
    output = args.output.resolve()
    if 'experiments' not in output.parts:
        raise BridgeError('capture output must be under experiments')
    output.mkdir(parents=True, exist_ok=False)
    report = dict(schema='md_wla.stream_capture.v1', passed=False, mode=args.mode,
                  model_selection=selection.as_record(), bundle_id=selection.bundle_id,
                  robot_commands_sent=0, robot_command_sockets=0,
                  control_ticks=0, physical_control_ready=False, native_receiver_validated=False,
                  strict_numerical_parity_passed=False, hands_sent=False,
                  current_robot_observations=args.mode == 'live-shadow',
                  clock_domain='thor_local_capture_only', measured_robot_clock_mapping=False,
                  sources_sha256={name: hashlib.sha256(Path(__file__).with_name(name).read_bytes()).hexdigest()
                                  for name in ('md_wla_stream_runtime.py', 'md_wla_live_control.py',
                                               'md_wla_plan_bridge.py')})
    source = pump = None
    sink = MemorySink()
    interrupted = threading.Event()
    old_handlers = {}
    try:
        for sig in (signal.SIGINT, signal.SIGTERM):
            old_handlers[sig] = signal.signal(sig, lambda *_: interrupted.set())
        validate_receipt(http_call('/receipt'), selection)
        binding_path = getattr(args, 'observation_binding', None)
        binding = read_json(binding_path) if binding_path else None
        mapping = None
        if binding is not None:
            mapping = load_clock(args.clock_map, args.clock_evidence,
                                 robot_boot_id=binding['robot_boot_id'],
                                 thor_boot_id=Path('/proc/sys/kernel/random/boot_id').read_text().strip(),
                                 now_ns=time.monotonic_ns())
            if binding['clock_evidence_sha256'] != read_json(args.clock_map)['evidence_sha256']:
                raise BridgeError('r3 binding and clock measurement evidence differ')
            report.update(clock_domain='measured_robot_mapping_host_observed_diagnostic',
                          measured_robot_clock_mapping=True, observation_binding=binding,
                          sensor_capture_time_verified=False)
        source = (RecordedSource(args.request, selection=selection) if args.mode == 'recorded-smoke'
                  else ShadowSource(args.site, selection=selection, observation_binding=binding, clock=mapping))
        if isinstance(source, RecordedSource):
            report['original_recorded_anchor_ns'] = source.base['anchor_ns']
        else:
            report['declared_observation_clock'] = source.profile['observations']['clock']
            report['hand_mapping_status'] = source.hand_mapping_status
        start = time.monotonic_ns()
        end = start + int(args.duration_s * SECOND_NS)
        # Legacy captures retain their diagnostic-only local clock. r3 captures
        # share the measured sensor mapping but still use MemorySink only.
        if mapping is None:
            mapping = ClockMapping(start - 2 * SECOND_NS, end + SECOND_NS, 0, 0, 'CAPTURE-LOCAL-NOT-A-ROBOT')
        elif end >= mapping.local_end_ns - mapping.uncertainty_ns:
            raise BridgeError('clock mapping does not cover this bounded live capture')
        warmup = 2 if isinstance(source, ShadowSource) else 0
        report['startup_real_observation_warmup_requests'] = warmup
        pump = InferencePump(uuid.uuid4().hex, mapping, sink, selection=selection, robot_boot_id=mapping.robot_boot_id,
                             warmup_responses=warmup)
        while time.monotonic_ns() < end and not interrupted.is_set():
            source.poll()
            now = time.monotonic_ns()
            if isinstance(source, ShadowSource) and pump.started:
                source.sensors.require_fresh(now)
            pump.step()
            now = time.monotonic_ns()
            if pump.future is None and (not pump.requests or now >= pump.requests[-1]['anchor_ns'] + 400_000_000):
                if isinstance(source, ShadowSource):
                    HistoryNotReady = source.selection.observation_module().HistoryNotReady
                    try:
                        prepare = source.frozen_prepare(now)
                    except HistoryNotReady:
                        if pump.started:
                            raise
                        interrupted.wait(0.002)
                        continue
                else:
                    prepare = source.prepare
                pump.request_next(prepare)
            interrupted.wait(0.002)  # bounded polling; emit_once enforces 20 ms cadence
        pump.stop('operator_signal' if interrupted.is_set() else 'duration_elapsed')
        validate_receipt(http_call('/receipt'), selection)
        if interrupted.is_set():
            raise BridgeError('capture interrupted; retained partial evidence')
        plan_ids = {r['plan_id'] for r in pump.ticks}
        if len(plan_ids) < 2:
            raise BridgeError('capture requires ticks from at least two consecutive plans')
        if pump.stream.stop_error:
            raise BridgeError('capture stop failed: ' + pump.stream.stop_error)
        report.update(passed=True, captured_plans=len(plan_ids))
    except (Exception, KeyboardInterrupt) as error:
        report['error'] = f'{type(error).__name__}: {error}'
    finally:
        if pump:
            pump.stop(report.get('error', 'capture ended'))
            report.update(stop_reason=pump.reason, stop_error=pump.stream.stop_error,
                          captured_ticks=len(pump.ticks), requests_submitted=len(pump.requests),
                          responses_received=len(pump.responses))
        if source:
            try:
                source.close()
            except Exception as error:
                report.update(passed=False, close_error=str(error))
        for sig, handler in old_handlers.items():
            signal.signal(sig, handler)
        # All slow serialization/disk I/O follows output revocation.
        if pump:
            save_json(output / 'trace.json', dict(events=pump.events, ticks=pump.ticks))
            for i, request in enumerate(pump.requests):
                save_json(output / f'request-{i:03d}.json', request)
            for i, response in enumerate(pump.responses):
                save_json(output / f'response-{i:03d}.json', response)
        for i, packet in enumerate(sink.packets):
            with (output / f'packet-{i:04d}.bin').open('xb') as stream:
                stream.write(packet)
        save_json(output / 'report.json', report)
    print(json.dumps(dict(output=str(output), **report), indent=2))
    return 0 if report['passed'] else 1


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest='mode', required=True)
    for mode in ('recorded-smoke', 'live-shadow'):
        child = modes.add_parser(mode)
        child.add_argument('--request' if mode == 'recorded-smoke' else '--site', type=Path, required=True)
        child.add_argument('--bundle', type=Path, required=True)
        child.add_argument('--output', type=Path, required=True)
        if mode == 'live-shadow':
            child.add_argument('--observation-binding', type=Path)
            child.add_argument('--clock-map', type=Path)
            child.add_argument('--clock-evidence', type=Path)
        child.add_argument('--duration-s', type=float, default=5.0)
    args = parser.parse_args(argv)
    if args.mode == 'live-shadow':
        supplied = [args.observation_binding, args.clock_map, args.clock_evidence]
        if any(supplied) and not all(supplied):
            parser.error('r3 live-shadow requires binding, clock-map and clock-evidence together')
    if not 2 <= args.duration_s <= 30:
        parser.error('duration must be finite and between 2 and 30 seconds')
    return run_capture(args)


if __name__ == '__main__':
    raise SystemExit(main())
