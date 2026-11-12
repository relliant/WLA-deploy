#!/usr/bin/env python3
"""Overlapped inference and absolute-time token streaming for md_wla.

The reusable InferencePump owns the session and sender on ONE thread; only input
encoding and HTTP run in its worker. The CLI offers recorded-smoke and live-shadow
with MemorySink ONLY, for either supported contract; live-shadow stages the same
measured rows and encodes the layout the selected contract consumes. It cannot open
robot command sockets or start controllers.
A hardware launcher must separately supply an owned, qualified sink and a measured
Thor->robot clock map; this module does not assert that such a launcher exists.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from collections import deque
import hashlib
import json
import math
from pathlib import Path
import signal
import threading
import time
import uuid
import sys

import numpy as np

# Keep sibling tools importable when a caller runs this file by path.
sys.path.append(str(Path(__file__).resolve().parent))
from md_wla_thor.md_wla_plan_bridge import (
    MODEL_URL, BridgeError, PlanSession, SECOND_NS, http_call, integer,
    prepare_recorded_request, read_json, save_json, validate_receipt,
)
from md_wla_thor.wla.wla_model_selection import ModelSelection, load_selection
from md_wla_thor.md_wla_live_control import BodyPlanStream, ClockMapping, MemorySink, PACKET_LEASE_NS, load_clock


# Deployment prefix policy. The reference RTC30 closed-loop evaluation replans
# every 10 rows (3 Hz at 30 Hz control) and committed exactly those 10 rows. The
# checkpoint's own min/max prefix bound is a hard upper limit on this constant;
# both RTC dialects (seconds for rtc-training-v3, steps for rtc-training-v2) are
# normalised to row counts by the serving contract.
RTC_PREFIX_ROWS = 10


class _CodecNameContract:
    """Narrow adapter from Thor's selection contract to the RTC encoder API."""
    __slots__ = ('codec_name',)

    def __init__(self, codec_name):
        self.codec_name = codec_name


def rtc_prefix_limit(selection):
    """Return the checkpoint's trained prefix row range, or None if not RTC.

    Read through the serving contract so a bundle whose rtc block is malformed is
    rejected here rather than at the model service. A non-Revo2 selection has no
    RTC policy in this deployment.
    """
    contract = getattr(selection, 'contract', None)
    if getattr(contract, 'name', None) != 'revo2':
        return None
    from md_wla.deploy.revo2.bundle import load_bundle
    # Only the metadata is needed here. The weights are hashed once when the
    # service loads the bundle; repeating that at pump start would read the whole
    # checkpoint again for a couple of integers.
    policy = load_bundle(selection.bundle_path, verify_weights=False).rtc_policy
    return None if policy is None else (policy.min_prefix_steps, policy.max_prefix_steps)


def plan_prefix_rows(plan, anchor_ns, limit, *, contract=None):
    """Rows of the active plan still to be executed when the next chunk anchors.

    ``offset`` is the model-time gap between the two chunks: the new chunk starts
    where the old one has already elapsed, and the row the old plan would emit
    next is the new chunk's first row. Returns the committed slice and the row
    offset, or None when nothing contiguous remains.

    Rows and rate come from the selected contract: the native 30 Hz plan holds 30
    rows, the tail-hands plan 50. ``contract=None`` keeps the native grid for
    callers that only exercise the arithmetic.
    """
    if plan is None or limit is None:
        return None
    steps = getattr(contract, 'valid_steps', 30)
    hz = getattr(contract, 'control_hz', 30)
    # Round to the nearest row, like the reference evaluator's latency index: the
    # new chunk's first row is the old plan's row at the same absolute instant, so
    # this offset is a grid difference, not an "elapsed rows" count. Capture
    # jitter around the 3 Hz replan grid must not shift the prefix by one row.
    delta = anchor_ns - plan.binding.anchor_ns
    offset = math.floor(delta * hz / SECOND_NS + 0.5)
    floor, ceiling = limit
    length = min(RTC_PREFIX_ROWS, ceiling, steps - offset)
    # A plan that has run past the last usable row leaves too little committed
    # motion for even the shortest prefix training sampled. Sending it anyway
    # would condition on a length the checkpoint never saw, so replan
    # unconditioned instead and let this chunk stand on its own.
    if offset < 0 or length < floor:
        return None
    return offset, length


def attach_rtc_prefix(request, plan, limit, *, contract=None):
    """Add the RTC prefix fields to a prepared request, in the served wire form."""
    if 'rtc_prefix_length' in request or 'rtc_prefix_actions' in request:
        raise BridgeError('prepared request already carries RTC prefix fields')
    rows = plan_prefix_rows(plan, request['anchor_ns'], limit, contract=contract)
    if rows is None:
        return request
    offset, length = rows
    from md_wla.deploy.revo2.contract import encode_rtc_prefix
    # The Thor selection contract calls this field ``codec`` while the bundle
    # contract consumed by the encoder calls it ``codec_name``. Keep that package
    # boundary explicit rather than making either contract impersonate the other.
    encoder_contract = contract
    if contract is not None and not hasattr(contract, 'codec_name'):
        codec_name = getattr(contract, 'codec', None)
        if codec_name is None:
            raise BridgeError('RTC contract does not declare a codec')
        encoder_contract = _CodecNameContract(codec_name)
    prefix = encode_rtc_prefix(plan.motion[offset:offset + length],
                               plan.left_radians[offset:offset + length],
                               plan.right_radians[offset:offset + length], length=length,
                               contract=encoder_contract)
    # Wire form matches ``fixed_noise``: one explicit batch row.
    request.update(rtc_prefix_length=length,
                   rtc_prefix_actions=np.asarray(prefix)[np.newaxis].tolist())
    return request


def history_not_ready_types(selection, sensor_history_not_ready=None):
    """Every HistoryNotReady class this process can actually see raised.

    The installed measured-state sensors raise the brainco module's class, while
    the selected contract declares its own for its own helpers. Tolerating a
    temporarily stale observation must catch both: for the Revo2 contract they are
    different classes, and catching only the contract's aborts a run the code
    meant to keep waiting.
    """
    if sensor_history_not_ready is None:
        from md_wla.deploy.brainco.observation import HistoryNotReady as sensor_history_not_ready
    contract_history = selection.observation_module().HistoryNotReady
    return ((sensor_history_not_ready,) if contract_history is sensor_history_not_ready
            else (sensor_history_not_ready, contract_history))


class InferencePump:
    """One pending request and a separately paced sender on the owning thread.

    prepare(session_id, seq) runs in the worker and returns a newly captured input
    request. Submission to HTTP happens only AFTER begin() reserves its identity
    on the loop thread. An older plan remains selectable during both worker stages,
    within its original deadline. Continuous mode can retry with fresh inputs
    after a transient HTTP failure; it never extends or replays expired plans.
    The diagnostic strict mode closes on an output lease gap instead.
    step() must be called frequently, independently of the inference cadence.
    """
    def __init__(self, session_id, mapping, sink, *, selection: ModelSelection, robot_boot_id,
                 infer=lambda request: http_call('/infer', request), executor=None,
                 warmup_responses=0, continuous=False, rtc=False):
        self.continuous = continuous
        # RTC prefix conditioning is an explicit opt-in, like the actuation permits:
        # a checkpoint trained with RTC also trained 50% of chunks without a prefix,
        # so the off state is a supported operating mode, not a degraded one. Off
        # keeps every request byte-identical to the pre-RTC deployment. On with a
        # bundle that declares no policy is refused rather than silently ignored.
        self.rtc_prefix_limit = None
        if rtc:
            limit = rtc_prefix_limit(selection)
            if limit is None:
                raise BridgeError(
                    'RTC was explicitly enabled but this bundle declares no RTC policy')
            self.rtc_prefix_limit = limit
        if type(warmup_responses) is not int or not 0 <= warmup_responses <= 4:
            raise BridgeError('warmup responses must be an integer between 0 and 4')
        self.warmup_responses = warmup_responses
        self.selection = selection
        self.session = PlanSession(session_id, selection=selection, continuous=continuous)
        self.stream = BodyPlanStream(self.session, mapping, sink, robot_boot_id=robot_boot_id,
                                     continuous=continuous)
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
        self.late_responses = 0
        self.warming_up_responses = 0
        self.overdue_logged = False
        self.ticks = []
        self.events = []
        if continuous:
            self.requests, self.responses = deque(maxlen=8), deque(maxlen=8)
            self.ticks, self.events = deque(maxlen=256), deque(maxlen=256)
        self.reason = None
        # Timings are measured inside the worker threads, not by the polling loop,
        # so a 2 ms control period cannot quantise the numbers. Samples are kept
        # short because only the recent rate matters for an operator display.
        self._timing_lock = threading.Lock()
        self.prepare_samples_ns = deque(maxlen=32)
        self.infer_samples_ns = deque(maxlen=32)
        self.accepted_ns = deque(maxlen=64)
        self.phase_started_ns = None
        self.coverage_deadline_ns = None
        self.coverage_stats = dict(responses=0, response_age_ms=None,
                                   response_age_ms_max=0.0, first_row_index=None,
                                   plan_gaps=0, plan_gap_ms_total=0.0,
                                   plan_gap_ms_max=0.0, packet_gap_ms_max=0.0,
                                   boundary_token_l2=None, overlap_token_l2=None)

    def coverage(self, *, now_ns=None):
        """Include an ongoing gap even if no replacement plan ever arrives.

        Default to the last control tick so final reports remain tied to the
        run's clock after stop() has cleared the active plan.
        """
        now = self.last_now_ns if now_ns is None else now_ns
        ongoing = (max(0, now - self.coverage_deadline_ns) / 1e6
                   if self.coverage_deadline_ns is not None else 0.0)
        result = dict(self.coverage_stats)
        result.update(ongoing_plan_gap_ms=ongoing,
                      packet_age_ms=(max(0, now - self.stream.last_sent_ns) / 1e6
                                     if self.stream.last_sent_ns >= 0 else None))
        result['plan_gaps'] += int(ongoing > 0)
        result['plan_gap_ms_total'] += ongoing
        result['plan_gap_ms_max'] = max(result['plan_gap_ms_max'], ongoing)
        return result

    def _timed(self, stage, call, *args):
        """Run one worker stage and record its duration, even when it raises."""
        started = time.monotonic_ns()
        try:
            return call(*args)
        finally:
            elapsed = time.monotonic_ns() - started
            samples = (self.prepare_samples_ns if stage == 'prepare'
                       else self.infer_samples_ns)
            with self._timing_lock:
                samples.append(elapsed)

    def timing(self, *, now_ns=None):
        """Report how fast the model service is answering.

        ``prepare_ms`` covers building the observation request, ``infer_ms`` the
        loopback call to the model service. ``plan_hz`` is the rate at which plans
        were actually accepted, which is what the robot consumes, not a configured
        target. Every field is None rather than 0 when no sample exists yet.
        """
        now = time.monotonic_ns() if now_ns is None else now_ns
        with self._timing_lock:
            prepare = list(self.prepare_samples_ns)
            infer = list(self.infer_samples_ns)
            accepted = list(self.accepted_ns)
            phase = self.phase
            phase_started = self.phase_started_ns

        def summary(values):
            if not values:
                return None, None
            return values[-1] / 1e6, (sum(values) / len(values)) / 1e6

        prepare_last, prepare_average = summary(prepare)
        infer_last, infer_average = summary(infer)

        plan_hz = None
        if len(accepted) >= 2:
            span = (accepted[-1] - accepted[0]) / 1e9
            if span > 0:
                plan_hz = (len(accepted) - 1) / span

        return {
            'phase': phase or 'idle',
            'phase_ms': ((now - phase_started) / 1e6
                         if phase is not None and phase_started is not None else None),
            'prepare_ms': prepare_last,
            'prepare_ms_avg': prepare_average,
            'infer_ms': infer_last,
            'infer_ms_avg': infer_average,
            'plan_hz': plan_hz,
            'samples': len(infer),
            'plans_accepted': len(accepted),
            'plans_late': self.late_responses,
        }

    def request_next(self, prepare):
        if self.closed or self.session.closed:
            raise BridgeError('pump is closed; a new session is required')
        if self.future is not None:
            raise BridgeError('only one input preparation/inference may be outstanding')
        # Camera delivery can be slower than inference. Do not spend time
        # encoding the same frozen observation again, or abort on its anchor.
        anchor = getattr(prepare, 'anchor_ns', None)
        if anchor is not None and anchor <= self.session.last_anchor_ns:
            return False
        try:
            self.future = self.executor.submit(
                self._timed, 'prepare', prepare,
                self.session.session_id, self.session.last_seq + 1)
            self.phase = 'prepare'
            self.phase_started_ns = time.monotonic_ns()
            return True
        except BaseException:
            self.stop('input submission failed')
            raise

    def _complete_request(self, now):
        """Consume worker output without skipping the independent body tick."""
        try:
            result = self.future.result()
        except Exception as error:
            if not self.continuous or self.phase != 'infer':
                raise
            self.events.append(dict(event='inference_unavailable', error=str(error), now_ns=now))
            self.future = self.phase = self.session.pending = None
            return None
        self.future = None
        if self.phase == 'prepare':
            if self.continuous and now >= result['anchor_ns'] + SECOND_NS:
                self.phase = None
                self.events.append(dict(event='late_preparation_discarded', now_ns=now))
                return None
            if self.continuous and result['anchor_ns'] <= self.session.last_anchor_ns:
                self.phase = None
                self.events.append(dict(event='unchanged_observation_discarded', now_ns=now))
                return None
            # RTC conditioning is decided here, on the loop thread, from the plan
            # that is still live. The worker only encoded observations, so the
            # prefix reflects what this process had actually committed at submit
            # time, not a plan accepted while the request was being built.
            if self.rtc_prefix_limit is not None:
                attach_rtc_prefix(result, self.session.active_plan, self.rtc_prefix_limit,
                                  contract=self.selection.contract)
            # Preparation owns its returned object; no caller mutates it
            # afterwards. Only this loop reserves or advances the session.
            self.session.begin(result, now_ns=now)
            self.requests.append(result)
            self.events.append(dict(event='request', now_ns=now, seq=result['seq'],
                                    request_id=result['request_id'], anchor_ns=result['anchor_ns']))
            self.future = self.executor.submit(self._timed, 'infer', self.infer, result)
            self.phase = 'infer'
            self.phase_started_ns = now
        else:
            status = result.get('status') if type(result) is dict else None
            if status == 'warming_up':
                # The service has not yet collected enough observation history.
                # This is the normal answer to the first requests after a restart,
                # so drop the slot and retry on the next cadence instead of
                # treating a missing plan as a malformed one.
                self.warming_up_responses += 1
                self.phase = None
                self.session.pending = None
                self.events.append(dict(event='model_warming_up', now_ns=now,
                                        reason=result.get('reason')))
                return None
            if status != 'ok':
                raise BridgeError('model answered %s: %s'
                                  % (status, result.get('reason')))
            if now >= result['valid_until_ns']:
                # Same case as above, discovered only when the call returned.
                self.late_responses += 1
                self.phase = None
                self.session.pending = None
                self.events.append(dict(event='late_response_discarded', now_ns=now,
                                        plan_id=result.get('plan_id'),
                                        anchor_ns=result.get('anchor_ns'),
                                        valid_until_ns=result.get('valid_until_ns')))
            else:
                previous = self.session.active_plan
                self.session.accept(result, now_ns=now)
                self.responses.append(result)
                selected = self.session.select(now)
                age_ms = (now - result['anchor_ns']) / 1e6
                gap_ms = max(0, now - previous.valid_until_ns) / 1e6 if previous else 0.0
                # Compare plans at the SAME absolute instant. This separates
                # replanning discontinuity from ordinary motion along a plan.
                overlap = None
                if previous is not None and now < previous.valid_until_ns:
                    old_index = (now - previous.binding.anchor_ns) * self.selection.contract.control_hz // SECOND_NS
                    old_index = min(old_index, self.selection.contract.valid_steps - 1)
                    overlap = math.dist(selected.motion, previous.motion[old_index])
                self.coverage_deadline_ns = result['valid_until_ns']
                stats = self.coverage_stats
                stats['responses'] += 1
                stats.update(response_age_ms=age_ms, first_row_index=selected.index,
                             overlap_token_l2=overlap)
                stats['response_age_ms_max'] = max(stats['response_age_ms_max'], age_ms)
                stats['plan_gaps'] += int(gap_ms > 0)
                stats['plan_gap_ms_total'] += gap_ms
                stats['plan_gap_ms_max'] = max(stats['plan_gap_ms_max'], gap_ms)
                with self._timing_lock:
                    self.accepted_ns.append(now)
                self.overdue_logged = False
                self.events.append(dict(event='response', now_ns=now,
                                        plan_id=result['plan_id'], anchor_ns=result['anchor_ns'],
                                        response_age_ms=age_ms, first_row_index=selected.index,
                                        previous_plan_gap_ms=gap_ms, overlap_token_l2=overlap,
                                        service_timing_ns=result.get('timing_ns'),
                                        service_duration_ns=result.get('duration_ns'),
                                        hand_targets=hand_plan_summary(self.session.active_plan,
                                                                       selected.index)))
                self.phase = None
            if not self.started and len(self.responses) <= self.warmup_responses:
                # Warm only with current observations and valid responses.
                # Never send these rows, rebase their anchors or renew them.
                self.session.active_plan = None
                self.coverage_deadline_ns = None
                self.events.append(dict(event='startup_warmup_discard', now_ns=now,
                                        plan_id=result['plan_id'],
                                        valid_until_ns=result['valid_until_ns']))

    def step(self, *, now_ns=time.monotonic_ns):
        if self.closed:
            raise BridgeError('pump is closed; a new session is required')
        try:
            now = integer(now_ns(), 'now_ns')
            if now < self.last_now_ns:
                raise BridgeError('runtime clock moved backwards')
            self.last_now_ns = now
            self.stream.clock.require(now, self.stream.robot_boot_id)
            if self.started and not self.continuous:
                active = self.session.active_plan
                if active is None or now >= active.binding.anchor_ns + 3 * SECOND_NS:
                    raise BridgeError('active plan expired before replacement; session cannot resume')
                if now - self.stream.last_sent_ns >= PACKET_LEASE_NS - self.stream.clock.uncertainty_ns:
                    raise BridgeError('sender output gap exhausted native packet lease')
            if self.session.pending is not None and now >= self.session.pending.anchor_ns + SECOND_NS:
                # The response missed its own one-second plan window: its rows can no
                # longer be sent. Drop it without extending its deadline. The
                # native receiver's independent token timeout owns fallback.
                if self.future is not None and self.future.done():
                    try:
                        late = self.future.result()
                    except Exception:
                        if not self.continuous:
                            raise
                        late = {}
                    self.future = None
                    self.phase = None
                    self.session.pending = None
                    self.overdue_logged = False
                    self.late_responses += 1
                    self.events.append(dict(event='late_response_discarded', now_ns=now,
                                            plan_id=late.get('plan_id'),
                                            anchor_ns=late.get('anchor_ns'),
                                            valid_until_ns=late.get('valid_until_ns')))
                elif not self.overdue_logged:
                    # The worker still owns the HTTP call. Only still-valid rows
                    # of the old plan may be emitted; never queue a second call.
                    self.overdue_logged = True
                    self.events.append(dict(event='response_overdue_in_flight', now_ns=now,
                                            anchor_ns=self.session.pending.anchor_ns))
            if self.future is not None and self.future.done():
                self._complete_request(now)
            if self.session.active_plan is not None:
                previous_sent_ns = self.stream.last_sent_ns
                previous_tick = self.stream.last_tick
                row = self.stream.emit_once(now_ns=now_ns)
                if self.stream.closed:
                    raise BridgeError('sender closed: ' + str(self.session.stop_reason))
                if row is not None:
                    if previous_tick is not None and previous_tick.plan_id != row['plan_id']:
                        self.coverage_stats['boundary_token_l2'] = math.dist(
                            self.stream.last_tick.motion, previous_tick.motion)
                    if previous_sent_ns >= 0:
                        gap_ms = (row['now_ns'] - previous_sent_ns) / 1e6
                        self.coverage_stats['packet_gap_ms_max'] = max(
                            self.coverage_stats['packet_gap_ms_max'], gap_ms)
                    self.started = True
                    self.ticks.append(row)
                return row
            return None  # first request has no plan yet; never emit a zero token
        except BaseException as error:
            self.stop(str(error), now_ns=now_ns)
            raise

    def stop(self, reason, *, now_ns=time.monotonic_ns, close_sink=True):
        if self.closed:
            return
        self.closed, self.reason = True, str(reason)
        # Close the sender BEFORE waiting on HTTP or writing files. No stop packet
        # is emitted: the protocol-v4 receiver would decode it as motion.
        self.stream.stop(reason, now_ns=now_ns, close_sink=close_sink)
        if self.future is not None:
            self.future.cancel()
        if self.owns_executor:
            self.executor.shutdown(wait=False, cancel_futures=True)


def hand_plan_summary(plan, first_selected_index):
    """Distinguish absent grasp targets from grasp rows already lost to latency.

    Keep original contract values (Revo2 is SDK-normalized, BrainCo radians).
    These diagnostics never change plan selection or motor targets.
    """
    summary = {'first_selected_index': first_selected_index}
    for side in ('left', 'right'):
        rows = getattr(plan, side + '_radians')
        remaining = rows[first_selected_index:]
        summary[side] = {
            'all_min': [min(column) for column in zip(*rows)],
            'all_max': [max(column) for column in zip(*rows)],
            'remaining_min': [min(column) for column in zip(*remaining)],
            'remaining_max': [max(column) for column in zip(*remaining)],
        }
    return summary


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
    """Reuse installed training-history and measured-state helpers, SUB only.

    Legacy WLA callers select a model contract. The official GR00T caller uses the
    same measured source lifecycle and discovered camera/body interfaces without
    claiming a legacy model bundle or requiring a separate observation config.
    """
    def __init__(self, path, *, selection: ModelSelection | None = None,
                 gr00t=False, observation_binding=None, clock=None,
                 hand_command_session=None, observation_lease_ms=None, hand_state_hold_ms=None):
        if (selection is not None) == gr00t:
            raise BridgeError('select exactly one source mode: WLA selection or GR00T observations')
        self.selection = selection
        self.contract = selection.contract if selection is not None else None
        self.calibrated_hand_mapping = (
            selection is not None and selection.contract.hand_mapping_module is not None
        )
        from md_wla.deploy.brainco.hand_mapping import HandMapping
        from md_wla_thor.feedback_contract_compat import make_compatible_live_sensors
        self.profile = read_json(path)
        if selection is not None:
            from md_wla.deploy.brainco.site import validate_site_profile
            validate_site_profile(self.profile, permit_actuation=False)
        if self.profile['mode'] != 'live_shadow':
            raise BridgeError('this CLI accepts only a live_shadow site')
        if self.profile['policy']['url'] != MODEL_URL or self.profile['policy']['argv'] is not None:
            raise BridgeError('use the existing pinned loopback service without launching a model')
        if selection is not None and Path(self.profile['bundle']).resolve() != selection.bundle_path:
            raise BridgeError('site bundle differs from the immutable model selection')
        calibration = read_json(self.profile['calibration'])
        from md_wla_thor.md_wla_revo2_live import (
            NATIVE_OBSERVATION_SCHEMA, NativeRevo2IdentityMapping,
        )
        if calibration.get('schema') == NATIVE_OBSERVATION_SCHEMA:
            if selection is None or self.contract.name != 'revo2':
                raise BridgeError('native Revo2 observations require the Revo2 model contract')
            if observation_binding is None:
                raise BridgeError('native Revo2 observations require an explicit r3 binding')
            mapping = NativeRevo2IdentityMapping(calibration)
            self.hand_mapping_status = mapping.status
        elif calibration.get('schema') == 'md_wla_brainco.user_confirmed_hand_mapping.v1':
            if observation_binding is None:
                raise BridgeError('confirmed identity hand mapping requires an explicit r3 binding')
            from md_wla_thor.md_wla_brainco_confirmed_mapping import ConfirmedIdentityMapping
            mapping = ConfirmedIdentityMapping(calibration)
            self.hand_mapping_status = mapping.status
        elif not self.calibrated_hand_mapping:
            raise BridgeError(
                f'the {self.contract.name if self.contract else "GR00T"} contract has no calibrated hand mapping: it requires the '
                'user-confirmed SDK-normalized identity mapping, not a BrainCo joint calibration')
        else:
            mapping = HandMapping.from_manifest(calibration)
            if not mapping.physical_ready:
                raise BridgeError('measured hand mapping required; no synthetic/zero-filled fallback')
            self.hand_mapping_status = 'physical_verified'
        if observation_binding is not None:
            if clock is None:
                raise BridgeError('r3 observations require a measured clock map')
            from md_wla_thor.md_wla_observations import make_r3_sensors
            self.sensors = make_r3_sensors(self.profile, mapping, observation_binding, clock,
                                           hand_command_session=hand_command_session,
                                           observation_lease_ms=observation_lease_ms,
                                           hand_state_hold_ms=hand_state_hold_ms)
        else:
            self.sensors = make_compatible_live_sensors(self.profile, mapping)
        self.sensors.start()

    def poll(self):
        self.sensors.poll()

    def prepare(self, session_id, seq):
        # This method is intentionally not called in the worker. frozen_prepare
        # below snapshots subscriber-owned state on the loop thread instead.
        raise RuntimeError('use frozen_prepare for live observations')

    def measured_state(self, states):
        """Return the measured rows in the selected contract's own layout."""
        if self.calibrated_hand_mapping:
            return states
        from md_wla_thor.md_wla_revo2_live import states_from_staged_layout
        return states_from_staged_layout(np.asarray(states, dtype=np.float32))

    def frozen_prepare(self, now):
        from md_wla.deploy.brainco.wire import encode_frames
        history_identity = self.selection.observation_module().history_identity
        frames, states, times = self.sensors.snapshot(now)
        states = self.measured_state(states)
        description = self.profile['description']
        contract = self.contract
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
        encode.anchor_ns = int(times[-1])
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
                  rtc_requested=bool(getattr(args, 'rtc', False)),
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
                  else ShadowSource(args.site, selection=selection, observation_binding=binding, clock=mapping,
                                    observation_lease_ms=getattr(args, 'observation_lease_ms', None),
                                    hand_state_hold_ms=getattr(args, 'hand_state_hold_ms', None)))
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
                             warmup_responses=warmup, rtc=getattr(args, 'rtc', False))
        # Report the state that was actually accepted, not the flag: the pump
        # refused --rtc against a bundle without a policy, so a non-None limit here
        # proves the served checkpoint declares one.
        report['rtc_prefix_conditioning'] = pump.rtc_prefix_limit is not None
        while time.monotonic_ns() < end and not interrupted.is_set():
            source.poll()
            now = time.monotonic_ns()
            if isinstance(source, ShadowSource) and pump.started:
                source.sensors.require_fresh(now)
            pump.step()
            now = time.monotonic_ns()
            if pump.future is None:
                if isinstance(source, ShadowSource):
                    try:
                        prepare = source.frozen_prepare(now)
                    except history_not_ready_types(selection):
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
                          responses_received=len(pump.responses),
                          responses_discarded_late=pump.late_responses,
                          timing=pump.timing(), plan_coverage=pump.coverage())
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
        child.add_argument('--rtc', action='store_true',
                           help='condition each chunk on the rows of the previous plan that are '
                                'still unexecuted (rtc-training-v3 bundles only); default off, '
                                'which is the unconditional half of the same training policy')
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
