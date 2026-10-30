#!/usr/bin/env python3
"""Replay one Revo2 dataset episode through the real deployment chain.

Two action sources, deliberately separate:

* ``ground-truth``  the recorded SONIC token64 and both SDK hand targets, sent on
  their original cadence. It validates the action representation, protocol-v4
  serialization and the transport, never a model.
* ``prediction``    the advancing episode observations are submitted to the real
  loopback model service, and the returned 30-row plan is published exactly as
  the production sender publishes one. Dataset time equals playback time:
  inference latency only reduces how many distinct anchors are used; it never
  speeds the recording up and never re-anchors a late response.

``capture`` writes evidence and constructs no command socket. ``live`` publishes
to the robot with the same consent the reviewed Thor entry pins: both actuation
permits are on unless explicitly withdrawn with ``--no-permit-*``. It still needs
a measured clock map and a current robot safety monitor. Decoder identity is
reported, never enforced: the operator decides whether the recording's tokens may
drive this payload.

Ending publication is NOT stopping the robot: protocol v4 has no stop field, so
the operator's local ``o``/``O`` and the hardware e-stop remain authoritative.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path
import sys
import threading
import time
import uuid

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from md_wla_dataset_source import (BODY_WIDTH, HISTORY_OFFSETS_NS, ActionMetrics,
                                   ReplayError, load_replay_plan,
                                   resolve_decoder_compatibility)
from md_wla_addresses import (BODY_TOKEN_PORT, HAND_COMMAND_PORT, THOR_ADDRESS, parse_ipv4,
                              with_port)
from md_wla_live_control import ClockMapping, MemorySink, encode_v4_packet, load_clock
from md_wla_plan_bridge import SECOND_NS, http_call, read_json, save_json, validate_receipt
from md_wla_stream_runtime import InferencePump
from wla_model_selection import load_selection

SCHEMA = 'md_wla.dataset_replay.report.v1'
SOURCE_MODES = ('ground-truth', 'prediction')
CONTROL_PERIOD_NS = 20_000_000
# A replay never renews its measured clock map or its plan anchors. Keep one run
# inside the single-shot interval instead of presenting recorded time as live.
MAX_REPLAY_NS = 100 * SECOND_NS
CAPTURE_CLOCK_IDENTITY = 'CAPTURE-LOCAL-NOT-A-ROBOT'
HAND_OPERATOR_COMMANDS = ('arm', 'enable', 'hold', 'disarm', 'stop')
# Auto arm/enable retries on this cadence. Long enough to stay readable, short
# enough that a heartbeat that just settled is picked up almost immediately.
AUTO_HAND_RETRY_NS = 200_000_000
# Truthful provenance labels; the viewer and every report use them verbatim.
GT_WIRE_SCHEMA = 'md_wla.dataset_replay.ground_truth.v1'
HEARTBEAT_LEASE_NS = 200_000_000
# The hand controller id the reviewed Thor entry pins for the Revo2 agent.
DEFAULT_HAND_CONTROLLER_ID = 'pico-revo2-policy-r1'


def _now_default():
    return time.monotonic_ns()


def _sleep_default(seconds):
    time.sleep(seconds)


class PlaybackTimeline:
    """The explicit, recorded map from dataset time to this run's clock.

    Dataset time and playback time advance together at 1x. Keeping the map
    explicit is what lets a report say which recording instant a published token
    came from, instead of implying that recorded observations were measured now.
    """

    def __init__(self, dataset_start_ns, playback_start_ns):
        if type(dataset_start_ns) is not int or type(playback_start_ns) is not int:
            raise ReplayError('timeline anchors must be integer nanoseconds')
        if dataset_start_ns < 0 or playback_start_ns < 0:
            raise ReplayError('timeline anchors must be nonnegative')
        self.dataset_start_ns = dataset_start_ns
        self.playback_start_ns = playback_start_ns

    def playback_ns(self, dataset_ns):
        return int(dataset_ns) - self.dataset_start_ns + self.playback_start_ns

    def dataset_ns(self, playback_ns):
        return int(playback_ns) - self.playback_start_ns + self.dataset_start_ns

    def as_record(self):
        return {'dataset_start_ns': self.dataset_start_ns,
                'playback_start_ns': self.playback_start_ns,
                'mapping': 'dataset_time_equals_playback_time'}


def recorded_period_ns(times_ns):
    """Nominal recorded cadence, used to pace ground-truth publication."""
    if len(times_ns) < 2:
        return CONTROL_PERIOD_NS
    period = int(np.median(np.diff(np.asarray(times_ns, dtype=np.int64))))
    if not 5_000_000 <= period <= 40_000_000:
        raise ReplayError(f'recorded cadence {period} ns is outside 25-200 Hz')
    return period


class GroundTruthTokenStream:
    """Publish recorded tokens on an absolute grid, never replaying old rows.

    Selection is the newest recorded row at or before ``now``. After a scheduler
    stall the missed rows are not replayed in a burst: the stream jumps to the
    current row and records how many were skipped, mirroring what the production
    sender does once a plan window has elapsed.
    """

    def __init__(self, truth, timeline, sink, *, session_id, plan_id, clock,
                 robot_boot_id, period_ns=None):
        if truth.rows < 1:
            raise ReplayError('ground-truth stream needs at least one row')
        self.truth, self.timeline, self.sink = truth, timeline, sink
        self.session_id, self.plan_id = session_id, plan_id
        self.clock, self.robot_boot_id = clock, robot_boot_id
        self.period_ns = period_ns or recorded_period_ns(truth.times_ns)
        self.emit_ns = np.asarray(
            [timeline.playback_ns(value) for value in truth.times_ns], dtype=np.int64)
        if bool(np.any(np.diff(self.emit_ns) <= 0)):
            raise ReplayError('ground-truth playback times must strictly increase')
        self.grid_start_ns = int(self.emit_ns[0])
        self.next_due_ns = None
        self.last_row = -1
        self.next_frame = 0
        self.sent_packets = 0
        self.skipped_rows = 0
        self.closed = False
        self.stop_reason = None

    def _select(self, now):
        return int(np.searchsorted(self.emit_ns, now, side='right')) - 1

    def _require_valid(self, row):
        if not bool(self.truth.token_valid[row]):
            raise ReplayError(f'recorded row {row} has no valid SONIC token; replay stops '
                              'instead of substituting a zero action')
        if bool(np.any(np.asarray(self.truth.channel_valid[row]) == 0)):
            raise ReplayError(f'recorded row {row} has an inactive hand channel; replay stops '
                              'instead of substituting a zero target')

    def emit_once(self, *, now_ns=_now_default):
        if self.closed:
            raise ReplayError('ground-truth stream is closed; start a new run')
        now = now_ns()
        self.clock.require(now, self.robot_boot_id)
        row = self._select(now)
        if row < 0 or row <= self.last_row:
            return None
        if self.next_due_ns is not None and now < self.next_due_ns:
            return None
        self._require_valid(row)
        frame = self.next_frame
        packet = encode_v4_packet(
            [float(value) for value in self.truth.motion_token[row]], frame,
            wla={'schema': GT_WIRE_SCHEMA, 'session': self.session_id,
                 'plan': self.plan_id, 'index': row,
                 'dataset_ns': int(self.truth.times_ns[row]),
                 'sent_ns': self.clock.convert(now), 'source': 'dataset_ground_truth'})
        # If a newer recorded row became current during serialization, the older
        # packet is discarded rather than published one sample late.
        checked = now_ns()
        if self._select(checked) != row:
            return None
        skipped = row - self.last_row - 1 if self.last_row >= 0 else row
        self.skipped_rows += max(0, skipped)
        self.last_row = row
        self.next_frame += 1
        self.sink.send(packet)
        self.sent_packets += 1
        self.next_due_ns = self.grid_start_ns + (
            (checked - self.grid_start_ns) // self.period_ns + 1) * self.period_ns
        return dict(now_ns=checked, row=row, index=row, dataset_ns=int(self.truth.times_ns[row]),
                    frame_index=frame, packet_hex=packet.hex(), plan_id=self.plan_id,
                    left_radians=[float(value) for value in self.truth.left[row]],
                    right_radians=[float(value) for value in self.truth.right[row]])

    def stop(self, reason, *, close_sink=True):
        """Stop publishing. This never emits a stop packet."""
        if self.closed:
            return
        self.closed = True
        self.stop_reason = str(reason)
        if close_sink:
            try:
                self.sink.close()
            except BaseException:
                pass


class DatasetAnchorSource:
    """Advance one episode's anchors in step with playback time.

    Requests are built from recorded observations only. They cannot satisfy a
    live measurement, clock or heartbeat check: the runtime keeps those on a
    separate guard object, so a recording can never be mistaken for feedback.
    """

    def __init__(self, plan, *, selection, timeline, frame_reader=None,
                 frame_encoder=None, history_identity=None, noise_seed=0):
        if selection.contract.state_field != 'raw_state41':
            raise ReplayError('dataset replay requires the Revo2 raw_state41 contract')
        self.plan, self.selection, self.timeline = plan, selection, timeline
        self.frame_reader = frame_reader
        self.frame_encoder = frame_encoder
        self.history_identity = history_identity
        self.noise_seed = noise_seed
        self.grid_ns = np.asarray([anchor.grid_ns for anchor in plan.anchors],
                                  dtype=np.int64)
        if bool(np.any(np.diff(self.grid_ns) <= 0)):
            raise ReplayError('anchor grid times must strictly increase')
        self._lock = threading.Lock()
        self._last_claim = -1
        self.used = []
        self.skipped = 0

    def _helpers(self):
        if self.history_identity is None:
            self.history_identity = self.selection.observation_module().history_identity
        if self.frame_encoder is None:
            from md_wla.deploy.brainco.wire import encode_frames
            self.frame_encoder = encode_frames
        if self.frame_reader is None:
            from md_wla.data.video import read_video_frames
            self.frame_reader = read_video_frames
        return self.frame_reader, self.frame_encoder, self.history_identity

    def anchor_index_for(self, now):
        """Newest anchor that is due at the playback instant ``now``."""
        target = self.timeline.dataset_ns(now)
        position = int(np.searchsorted(self.grid_ns, target, side='right')) - 1
        if position <= self._last_claim:
            return None
        return position

    def peek(self, now):
        """Anchor that would be claimed at ``now`` (a timestamp, not a callable)."""
        with self._lock:
            position = self.anchor_index_for(now)
        return None if position is None else self.plan.anchors[position]

    def prepare(self, session_id, seq, *, now_ns=_now_default):
        reader, encoder, history_identity = self._helpers()
        now = now_ns()
        with self._lock:
            position = self.anchor_index_for(now)
            if position is None:
                raise ReplayError('no dataset anchor is due for this request')
            self.skipped += position - self._last_claim - 1
            self._last_claim = position
            self.used.append(position)
        anchor = self.plan.anchors[position]
        frames = np.asarray(reader(self.plan.video_path(),
                                   tuple(int(i) for i in anchor.history_video_indices)))
        if frames.dtype != np.uint8 or frames.ndim != 4 or frames.shape[0] != 4:
            raise ReplayError(f'unexpected history frame tensor: {frames.shape} {frames.dtype}')
        states = np.ascontiguousarray(anchor.history_state, dtype=np.float32)
        times = [now + offset for offset in HISTORY_OFFSETS_NS]
        return {
            'schema': self.selection.contract.request_schema,
            'bundle_id': self.selection.bundle_id,
            'session_id': session_id,
            # Deterministic and unique: the anchor index is part of the request
            # identity, which is how a captured response is traced to recorded time.
            'request_id': f'{self.plan.plan_sha256[:8]}-a{anchor.index:06d}',
            'seq': seq, 'reset': seq == 0,
            'anchor_ns': now,
            'history_times_ns': times,
            'history_valid': [True] * 4,
            'history_id': history_identity(frames, states, times, self.plan.task),
            'frames_rgb': encoder(frames),
            self.selection.contract.state_field: states.tolist(),
            'description': self.plan.task,
            'noise_seed': self.noise_seed,
        }

    def poll(self):
        pass

    def close(self):
        pass

    def as_record(self):
        return {'anchors_available': len(self.plan.anchors),
                'anchors_used': len(self.used), 'anchors_skipped': self.skipped,
                'first_used_anchor': self.used[0] if self.used else None,
                'last_used_anchor': self.used[-1] if self.used else None}


def replay_end_ns(plan, timeline):
    """Playback deadline: the last recorded row plus one plan window of margin."""
    last_dataset_ns = int(plan.ground_truth.times_ns[-1])
    last_anchor_ns = int(plan.anchors[-1].grid_ns)
    return timeline.playback_ns(max(last_dataset_ns, last_anchor_ns) + SECOND_NS)


def capture_mapping(playback_start_ns, playback_end_ns):
    mapping = ClockMapping(playback_start_ns - 2 * SECOND_NS,
                           playback_end_ns + 5 * SECOND_NS, 0, 0,
                           CAPTURE_CLOCK_IDENTITY)
    if mapping.local_end_ns - mapping.local_start_ns > 110 * SECOND_NS:
        raise ReplayError('replay window exceeds the single-shot clock interval; '
                          'select a shorter --duration-s window')
    return mapping


def _hand_preview(left, right):
    """Local wire round-trip of the hand command; it sends nothing."""
    import msgpack
    from md_wla_revo2_live import command_packet, hand_targets, validate_with_pinned_contract
    row = dict(left_radians=list(left), right_radians=list(right))
    packet = command_packet('enable', session_id='0' * 32, controller_id='replay-preview',
                            seq=0, control_frame_index=0, sender_monotonic_ns=0,
                            targets={side: hand_targets(row, side)
                                     for side in ('left', 'right')})
    decoded = msgpack.unpackb(msgpack.packb(packet, use_bin_type=True), raw=False)
    validate_with_pinned_contract(decoded)
    return {side: decoded['hands'][side]['target'] for side in ('left', 'right')}


class ReplayViewer:
    """Read-only page for a capture run; it has no control endpoint."""

    def __init__(self, *, port, assets_root, plan, source_mode, decoder_record,
                 playback_start_ns):
        from md_wla_viewer import ViewerServer, ViewerStore

        class DatasetReplayStore(ViewerStore):
            def _build(self, fields, received_ns, revision, camera):
                snapshot = super()._build(fields, received_ns, revision, camera)
                snapshot['mode'] = 'replay'
                snapshot['provenance'] = dict(fields.get('provenance') or {})
                return snapshot

        self.store = DatasetReplayStore()
        self.plan, self.source_mode = plan, source_mode
        self.playback_start_ns = int(playback_start_ns)
        options = {} if assets_root is None else {'assets_root': assets_root}
        self.server = ViewerServer(self.store, port=port, bind='0.0.0.0', **options).start()
        self._stop = threading.Event()
        self._camera_thread = None
        self.camera_failures = []
        self.provenance = {
            'dataset_replay': True, 'source_mode': source_mode,
            'plan_sha256': plan.plan_sha256, 'task': plan.task,
            'dataset_episode': plan.dataset.get('raw_episode_index'),
            'body_source': 'recorded_dataset_state_not_robot_feedback',
            'camera_source': 'recorded_dataset_video',
            'command_source': 'local_codec_preview_not_sent',
            'robot_command_sockets': 0, 'robot_commands_sent': 0,
            'decoder': decoder_record,
        }

    @property
    def url(self):
        return self.server.url

    def start_camera(self):
        if not self.plan.video.get('path'):
            return
        video_path = self.plan.video_path()
        indices = self.plan.ground_truth.video_frame_index
        period_ns = recorded_period_ns(self.plan.ground_truth.times_ns)
        started_ns = time.monotonic_ns()

        def worker():
            from md_wla.data.video import read_video_frames
            import cv2
            last_index = -1
            while not self._stop.is_set():
                position = max(0, int((time.monotonic_ns() - started_ns) // period_ns))
                position = min(position, len(indices) - 1)
                frame_index = int(indices[position])
                if frame_index != last_index:
                    try:
                        frame = read_video_frames(video_path, (frame_index,))[0]
                        encoded, buffer = cv2.imencode(
                            '.jpg', cv2.cvtColor(frame, cv2.COLOR_RGB2BGR))
                        if encoded:
                            self.store.set_camera(buffer.tobytes(), frame_number=frame_index)
                    except Exception as error:  # camera is context, never a gate
                        self.camera_failures.append(f'{type(error).__name__}: {error}')
                    last_index = frame_index
                self._stop.wait(0.2)

        self._camera_thread = threading.Thread(target=worker, name='replay-camera', daemon=True)
        self._camera_thread.start()

    def update(self, **fields):
        fields.setdefault('provenance', self.provenance)
        self.store.update(**fields)

    def close(self):
        self._stop.set()
        if self._camera_thread is not None:
            self._camera_thread.join(timeout=2.0)
        if self.camera_failures:
            self.provenance['camera_error'] = self.camera_failures[-1]
        self.store.update(provenance=dict(self.provenance, replay_stopped=True))
        self.server.close()


def update_viewer(viewer, plan, row, pump, now_ns):
    """Show recorded context plus, for prediction, the previewed hand command."""
    token = _token_from_packet(row) if row is not None else None
    hands = None
    published = None
    if row is not None:
        hands = {'left': list(row.get('left_radians') or []),
                 'right': list(row.get('right_radians') or [])}
        try:
            published = _hand_preview(hands['left'], hands['right'])
        except Exception:
            published = None
    # Locate the recorded instant this tick belongs to. Dataset time and playback
    # time move together, so this works for a plan row and a recorded row alike.
    row_index = 0
    if row is not None:
        dataset_ns = plan.dataset_start_ns + (
            int(row['now_ns']) - viewer.playback_start_ns)
        row_index = int(np.searchsorted(plan.ground_truth.times_ns, dataset_ns,
                                       side='right')) - 1
        row_index = min(max(row_index, 0), len(plan.ground_truth.times_ns) - 1)
    if token is None and row is not None:
        token = [float(value) for value in plan.ground_truth.motion_token[row_index]]
    state = plan.ground_truth.measured_state[row_index]
    viewer.update(
        body_q=[float(value) for value in state[:BODY_WIDTH]],
        hand_model=hands, hand_published=published,
        hand_mode='preview_not_sent', hand_target_source='local_codec_only',
        published_age_ms=0.0 if published is not None else None,
        token_frame_index=row_index if row is not None else None,
        token_norm=(math.sqrt(sum(value * value for value in token)) if token else None),
        token_head=token[:8] if token else None,
        token_age_ms=((now_ns - row['now_ns']) / 1e6 if row is not None else None),
        timing=(pump.timing() if pump is not None else None),
        published_body_packets=0, hand_commands_sent=0)


def _token_from_packet(row):
    """Read the token the packet actually carries; recorded order is not assumed."""
    import struct
    payload = row.get('packet_hex')
    if not payload:
        return None
    packet = bytes.fromhex(payload)
    if len(packet) != 8 + 1280 + 264:
        return None
    return [float(value) for value in struct.unpack('<64f', packet[8 + 1280:8 + 1280 + 256])]


def _compact_request(request):
    """Evidence without duplicating the encoded frames for every anchor."""
    compact = {key: value for key, value in request.items() if key != 'frames_rgb'}
    frames = request.get('frames_rgb')
    if isinstance(frames, str):
        compact['frames_rgb_sha256'] = hashlib.sha256(frames.encode()).hexdigest()
        compact['frames_rgb_chars'] = len(frames)
    return compact


def run_capture(args, *, plan, selection, frame_reader=None, frame_encoder=None,
                history_identity=None, infer=None, now_ns=_now_default,
                sleep=_sleep_default, decoder_compatibility=None):
    """No-actuation replay capture. Only an in-memory sink is constructed."""
    output = args.output.resolve()
    if 'experiments' not in output.parts:
        raise ReplayError('capture output must be under experiments')
    output.mkdir(parents=True, exist_ok=False)
    decoder = decoder_compatibility or resolve_decoder_compatibility(
        plan, bundle_root=selection.bundle_path, evidence_path=args.decoder_evidence,
        payload_dir=args.sonic_payload)
    playback_start = now_ns() + 100_000_000
    timeline = PlaybackTimeline(plan.dataset_start_ns, playback_start)
    playback_end = replay_end_ns(plan, timeline)
    if playback_end - playback_start > MAX_REPLAY_NS:
        raise ReplayError('replay window exceeds the 100 s single-shot limit')
    mapping = capture_mapping(playback_start, playback_end)
    report = dict(
        schema=SCHEMA, mode='capture', source=args.source, passed=False,
        model_selection=selection.as_record(), bundle_id=selection.bundle_id,
        plan=plan.as_record(), timeline=timeline.as_record(),
        decoder=decoder.as_record(), robot_commands_sent=0, robot_command_sockets=0,
        serial_ports_opened=False, physical_execution_verified=False,
        native_receiver_validated=False, hands_sent=False,
        current_robot_observations=False, clock_domain='thor_local_capture',
        deployment_parity={'status': 'unverified',
                           'reason': 'no training-side reference forward was run for this '
                                     'bundle; dataset error does not measure parity'},
        physical_execution={'status': 'not_attempted',
                            'reason': 'capture writes no robot command'},
        source_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest())
    viewer = stream = pump = source = None
    sink = MemorySink()
    metrics = ActionMetrics()
    requests_seen, responses_seen, scored = [], [], set()
    try:
        if args.viewer:
            viewer = ReplayViewer(port=args.viewer_port, assets_root=args.viewer_assets,
                                  plan=plan, source_mode=args.source,
                                  decoder_record=decoder.as_record(),
                                  playback_start_ns=playback_start)
            viewer.start_camera()
            print('DATASET REPLAY VIEWER ' + viewer.url, flush=True)
            report['viewer_url'] = viewer.url
        if args.source == 'prediction':
            validate_receipt(http_call('/receipt'), selection)
            source = DatasetAnchorSource(plan, selection=selection, timeline=timeline,
                                         frame_reader=frame_reader,
                                         frame_encoder=frame_encoder,
                                         history_identity=history_identity,
                                         noise_seed=args.noise_seed)

            def record_request(session_id, seq):
                request = source.prepare(session_id, seq, now_ns=now_ns)
                requests_seen.append(request)
                return request

            def record_infer(request):
                response = infer(request) if infer is not None else http_call('/infer', request)
                responses_seen.append(response)
                return response

            pump = InferencePump(uuid.uuid4().hex, mapping, sink, selection=selection,
                                 robot_boot_id=mapping.robot_boot_id, continuous=True,
                                 infer=record_infer)
        else:
            stream = GroundTruthTokenStream(
                plan.ground_truth, timeline, sink,
                session_id=uuid.uuid4().hex, plan_id=f'gt-{plan.plan_sha256[:8]}',
                clock=mapping, robot_boot_id=mapping.robot_boot_id)
        next_viewer_ns = 0
        while now_ns() < playback_end:
            if pump is not None:
                row = pump.step(now_ns=now_ns)
                if pump.future is None and source.peek(now_ns()) is not None:
                    pump.request_next(record_request)
                for response in list(pump.responses):
                    plan_id = response.get('plan_id')
                    if plan_id in scored:
                        continue
                    anchor = plan.anchor_for_request(plan_id)
                    if anchor is None:
                        raise ReplayError('accepted plan does not belong to a dataset anchor')
                    scored.add(plan_id)
                    predicted = np.concatenate(
                        [np.asarray(response['motion'], dtype=np.float64),
                         np.asarray(response['left_radians'], dtype=np.float64),
                         np.asarray(response['right_radians'], dtype=np.float64)], axis=1)
                    metrics.add(predicted, anchor.expected(), anchor.valid_mask())
                    report.setdefault('scored_anchors', []).append({
                        'anchor': anchor.index,
                        'dataset_ns': int(anchor.grid_ns),
                        'plan_id': plan_id,
                        'anchor_playback_ns': int(response['anchor_ns']),
                        'dataset_lead_ns': int(response['anchor_ns'])
                        - timeline.playback_ns(anchor.grid_ns)})
            else:
                row = stream.emit_once(now_ns=now_ns)
            if viewer is not None and now_ns() >= next_viewer_ns:
                update_viewer(viewer, plan, row, pump, now_ns())
                next_viewer_ns = now_ns() + 50_000_000
            sleep(0.002)
        if pump is not None:
            pump.stop('replay_window_complete')
            report.update(requests_submitted=len(requests_seen),
                          responses_received=len(responses_seen),
                          responses_discarded_late=pump.late_responses,
                          discarded_expired_rows=pump.session.expired_rows,
                          events=list(pump.events)[-64:],
                          source_record=source.as_record())
            if not scored:
                raise ReplayError('no model response was accepted during the replay window')
        else:
            stream.stop('replay_window_complete')
            report.update(recorded_rows_sent=stream.sent_packets,
                          recorded_rows_skipped=stream.skipped_rows,
                          discarded_expired_rows=0)
        report.update(passed=True, started_ns=playback_start, ended_ns=now_ns(),
                      published_packets=0,
                      # Packets written into the in-memory sink only; nothing
                      # reached a robot endpoint in capture mode.
                      captured_packets=(pump.stream.next_frame if pump is not None
                                        else stream.sent_packets),
                      metrics=(metrics.as_record() if pump is not None else None))
    except (Exception, KeyboardInterrupt) as error:
        report['error'] = f'{type(error).__name__}: {error}'
        if pump is not None:
            report.update(requests_submitted=len(requests_seen),
                          responses_received=len(responses_seen),
                          responses_discarded_late=pump.late_responses,
                          metrics=metrics.as_record(),
                          source_record=source.as_record())
    finally:
        if pump is not None:
            pump.stop(report.get('error', 'capture finished'))
        if stream is not None:
            stream.stop(report.get('error', 'capture finished'))
        if viewer is not None:
            viewer.close()
        # All slow serialization happens after output revocation.
        save_json(output / 'report.json', report)
        if pump is not None:
            save_json(output / 'score.json',
                      dict(metrics=metrics.as_record(),
                           scored_anchors=report.get('scored_anchors', []),
                           source=source.as_record()))
            for position, request in enumerate(requests_seen):
                save_json(output / f'request-{position:03d}.json', _compact_request(request))
            for position, response in enumerate(responses_seen):
                save_json(output / f'response-{position:03d}.json', response)
            save_json(output / 'trace.json', dict(events=list(pump.events),
                                                  ticks=list(pump.ticks)))
        if stream is not None:
            save_json(output / 'trace.json',
                      dict(sent=stream.sent_packets, skipped=stream.skipped_rows,
                           stop_reason=stream.stop_reason))
    print(json.dumps(report, indent=2))
    return report


class LiveReplayGuard:
    """Current robot safety state, kept strictly apart from recorded inputs.

    Everything here is read from the live sensors. A recorded state, a recorded
    timestamp or a replay plan can never satisfy these checks, which is exactly
    why the monitor is its own object.
    """

    def __init__(self, source, *, now_ns=_now_default):
        self.source = source
        self.now_ns = now_ns
        self.heartbeat_lost_ticks = 0

    def poll(self):
        self.source.poll()

    def body_ready(self, now):
        """Mirror of the continuous-control hand interlock, read from the robot."""
        status = getattr(self.source.sensors, 'body_status', None)
        if not status:
            return False
        packet, received = status
        return (0 <= now - received < HEARTBEAT_LEASE_NS
                and packet.get('state') == 'enabled'
                and not packet.get('estop') and not packet.get('fault'))

    def wait_ready(self, *, timeout_s, sleep=_sleep_default):
        deadline = self.now_ns() + int(timeout_s * SECOND_NS)
        while self.now_ns() < deadline:
            self.poll()
            if self.body_ready(self.now_ns()):
                return True
            sleep(0.05)
        return False

    def close(self):
        self.source.close()


def advance_auto_hands(hands, source, state, now, *, print_line=print):
    """Automatic arm -> enable, driven by the agent's own acknowledged mode.

    This mirrors the continuous-control interlock, including its two hard-won
    details: a first ``arm`` can be rejected while the body heartbeat settles, so
    re-arming while the agent still reports ``disarm`` is deliberate; and
    ``enable`` needs a live target, so it waits for the next tick instead of
    raising during an ordinary gap. The arm step is gated on the agent's report
    alone, never on this process' own mode: the local mode is optimistic, and a
    200 ms command-lease expiry disarms the agent without telling us, so a stale
    ``enable`` here would otherwise match neither branch and deadlock the hands.
    ``state`` carries the retry deadline and the last message so a persistent
    condition is printed once, not every 2 ms.
    """
    from md_wla_body_control import hand_agent_reported

    if state.get('paused'):
        return
    if now < state['next_ns']:
        return
    reported, fault = hand_agent_reported(source)
    if fault:
        state['next_ns'] = now + AUTO_HAND_RETRY_NS
        if state['block'] != ('fault', fault):
            state['block'] = ('fault', fault)
            print_line('hand auto: agent reports fault ' + repr(fault)
                       + '; hands stay disarmed')
        return
    state['block'] = None
    if reported == 'disarm':
        hands.request_mode('arm')
        state['next_ns'] = now + AUTO_HAND_RETRY_NS
        print_line('hand arm: automatic (agent accepted_mode=disarm)')
    elif hands.mode == 'arm' and reported == 'arm':
        if hands.can_enable(now):
            hands.request_mode('enable')
            state['next_ns'] = now + AUTO_HAND_RETRY_NS
            print_line('hand enable: automatic (agent accepted_mode=arm, '
                       'target_source=' + str(hands.target_source) + ')')
        else:
            state['next_ns'] = now + AUTO_HAND_RETRY_NS
            if state['block'] != 'no_target':
                state['block'] = 'no_target'
                print_line('hand enable: waiting for a current plan row; retrying every '
                           + str(AUTO_HAND_RETRY_NS // 1_000_000) + ' ms')


def publish_replay_hands(hands, guard, row, command, source, now, *, print_line=print,
                         auto=None):
    """The only place replay may publish a hand command.

    ``offer_row`` publishes immediately in enable mode, so gating only ``tick()``
    would let a target reach the hardware while the body heartbeat is missing.
    Both paths therefore run under the same live gate, and losing readiness
    disarms instead of holding a stale target. ``auto`` is the automatic
    arm/enable state, used only when the operator typed nothing.
    """
    if hands is None:
        return None
    # Handle the operator's word BEFORE publishing anything: a typed disarm must
    # not be followed by one more target on the same iteration.
    if command == 'disarm':
        hands.request_mode('disarm')
        hands.mode, hands.last_row = None, None
        if auto is not None:
            # Latch the automatic sequence off; it must not re-arm what the
            # operator just took away.
            auto['paused'] = True
        return False
    body_ready = guard.body_ready(now)
    if command in ('arm', 'enable', 'hold'):
        if body_ready:
            from md_wla_body_control import request_hand_mode
            accepted, detail = request_hand_mode(hands, source, command)
            print_line('hand ' + command + ': ' + detail)
            if auto is not None and command == 'arm':
                auto['paused'] = False
        else:
            print_line('hand request refused: the body heartbeat is not enabled.')
        return body_ready
    if not body_ready:
        if hands.mode not in (None, 'disarm'):
            hands.request_mode('disarm')
            hands.mode, hands.last_row = None, None
            if auto is not None:
                auto['next_ns'] = 0
        return False
    if row is not None:
        hands.offer_row(row)
    hands.tick()
    if auto is not None and not auto.get('paused'):
        advance_auto_hands(hands, source, auto, now, print_line=print_line)
    return body_ready


def run_live(args, *, plan, selection, now_ns=_now_default, sleep=_sleep_default):
    """Publish to the robot. Every gate below is mandatory, not advisory."""
    if not args.permit_body_actuation:
        raise ReplayError('body publication was withheld with --no-permit-body-actuation; '
                          'nothing is published')
    output = args.output.resolve()
    if 'experiments' not in output.parts:
        raise ReplayError('live replay output must be under experiments')
    decoder = resolve_decoder_compatibility(
        plan, bundle_root=selection.bundle_path, evidence_path=args.decoder_evidence,
        payload_dir=args.sonic_payload)
    # Every gate above runs before this directory exists, so a refused live run
    # leaves no evidence directory that could look like an attempted replay.
    output.mkdir(parents=True, exist_ok=False)
    # Decoder identity is reported, not enforced: the operator decides. A real
    # mismatch is always announced; "unresolved" is only echoed when the operator
    # supplied evidence or a payload, because that means they asked the question.
    if decoder.status == 'mismatch' or (not decoder.verified and
                                       (args.decoder_evidence or args.sonic_payload)):
        print('WARNING: decoder identity is ' + decoder.status + ' (' + decoder.reason
              + '); publication continues, this run is annotated in report.json',
              file=sys.stderr, flush=True)
    site_digest = hashlib.sha256(args.site.read_bytes()).hexdigest()
    binding_digest = hashlib.sha256(args.observation_binding.read_bytes()).hexdigest()
    binding = read_json(args.observation_binding)
    boot_id = Path('/proc/sys/kernel/random/boot_id').read_text().strip()
    clock = load_clock(args.clock_map, args.clock_evidence,
                       robot_boot_id=binding['robot_boot_id'], thor_boot_id=boot_id,
                       now_ns=now_ns())
    validate_receipt(http_call('/receipt'), selection)
    report = dict(
        schema=SCHEMA, mode='live', source=args.source, passed=False,
        model_selection=selection.as_record(), bundle_id=selection.bundle_id,
        plan=plan.as_record(), decoder=decoder.as_record(),
        decoder_gate='report_only',
        site_sha256=site_digest, observation_binding_sha256=binding_digest,
        robot_commands_sent=0, robot_command_sockets=1, serial_ports_opened=False,
        physical_execution_verified=False, native_receiver_validated=False,
        hands_sent=False, current_robot_observations=True,
        clock_domain='measured_robot_mapping',
        deployment_parity={'status': 'unverified',
                           'reason': 'no training-side reference forward was run for this '
                                     'bundle; dataset error does not measure parity'},
        physical_execution={'status': 'unverified',
                            'reason': 'publication is not actuator acknowledgement; token, '
                                      'DDS write and measured pose are distinct'},
        source_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest())
    from md_wla_body_control import ConsoleCommands, ZmqBodySink, hand_agent_reported
    from md_wla_revo2_live import COMMAND_ENDPOINT, Revo2HandCommandSender
    from md_wla_stream_runtime import ShadowSource
    session = uuid.uuid4().hex
    hands = guard = source = pump = stream = sink = None
    console = None
    requests_seen, responses_seen = [], []
    metrics = ActionMetrics()
    scored = set()
    try:
        sink = ZmqBodySink(args.body_bind, permit_actuation=True)
        if args.permit_hand_actuation:
            if not args.hand_controller_id:
                raise ReplayError('--permit-hand-actuation requires --hand-controller-id')
            hands = Revo2HandCommandSender(
                args.hand_command_endpoint or COMMAND_ENDPOINT,
                controller_id=args.hand_controller_id, session_id=session,
                permit_actuation=True).start()
        source = ShadowSource(args.site, selection=selection, observation_binding=binding,
                              clock=clock,
                              hand_command_session=session if hands else None,
                              observation_lease_ms=args.observation_lease_ms,
                              hand_state_hold_ms=0)
        guard = LiveReplayGuard(source, now_ns=now_ns)
        if not guard.wait_ready(timeout_s=args.ready_timeout_s, sleep=sleep):
            raise ReplayError('body heartbeat never reported enabled; press ] in the robot '
                              'terminal and wait for a stable stand')
        # The timeline starts only after the robot is ready. Starting it earlier
        # would make a long readiness wait consume the front of the recording and
        # silently skip dataset time.
        playback_start = now_ns() + 200_000_000
        timeline = PlaybackTimeline(plan.dataset_start_ns, playback_start)
        playback_end = replay_end_ns(plan, timeline)
        if playback_end - playback_start > MAX_REPLAY_NS:
            raise ReplayError('replay window exceeds the 100 s single-shot limit')
        if playback_end >= clock.local_end_ns - clock.uncertainty_ns:
            raise ReplayError('the measured clock map does not cover the replay window; '
                              'remeasure the clock for this bounded run')
        report['timeline'] = timeline.as_record()
        anchors = None
        if args.source == 'prediction':
            anchors = DatasetAnchorSource(plan, selection=selection, timeline=timeline,
                                          noise_seed=args.noise_seed)

            def record_request(session_id, seq):
                request = anchors.prepare(session_id, seq, now_ns=now_ns)
                requests_seen.append(request)
                return request

            def record_infer(request):
                response = http_call('/infer', request)
                responses_seen.append(response)
                return response

            pump = InferencePump(session, clock, sink, selection=selection,
                                 robot_boot_id=clock.robot_boot_id, continuous=True,
                                 infer=record_infer)
        else:
            stream = GroundTruthTokenStream(
                plan.ground_truth, timeline, sink,
                session_id=session, plan_id=f'gt-{plan.plan_sha256[:8]}',
                clock=clock, robot_boot_id=clock.robot_boot_id)
        console = ConsoleCommands(accepted=HAND_OPERATOR_COMMANDS) if hands else None
        # The standard Thor entry passes --auto-hand-sequence, so replay offers the
        # same mechanical arm -> enable progression. A typed command still wins.
        auto_hands = ({'next_ns': 0, 'block': None}
                      if hands is not None and args.auto_hand_sequence else None)
        report['hand_auto_sequence'] = auto_hands is not None
        print('DATASET REPLAY LIVE: ] stand, [ hand over, hands '
              + ('arm/enable automatically' if auto_hands is not None
                 else 'wait for typed arm/enable')
              + '; STOP only stops publication, never the robot.', flush=True)
        while now_ns() < playback_end:
            command = console.poll() if console is not None else None
            if command == 'stop':
                report['explicit_stop'] = True
                print('STOP: publication stops here; the robot is NOT stopped.', flush=True)
                break
            guard.poll()
            now = now_ns()
            if not guard.body_ready(now):
                # The body controller is not enabled, or its heartbeat is stale,
                # faulted or e-stopped. Publish nothing, and let the hand path
                # disarm; the controller keeps standing on its local reference.
                guard.heartbeat_lost_ticks += 1
                publish_replay_hands(hands, guard, None, command, source, now,
                                     print_line=lambda line: print(line, flush=True),
                                     auto=auto_hands)
                sleep(0.002)
                continue
            if pump is not None:
                row = pump.step(now_ns=now_ns)
                if pump.future is None and anchors.peek(now) is not None:
                    pump.request_next(record_request)
                for response in list(pump.responses):
                    plan_id = response.get('plan_id')
                    if plan_id in scored:
                        continue
                    anchor = plan.anchor_for_request(plan_id)
                    if anchor is None:
                        raise ReplayError('accepted plan does not belong to a dataset anchor')
                    scored.add(plan_id)
                    predicted = np.concatenate(
                        [np.asarray(response['motion'], dtype=np.float64),
                         np.asarray(response['left_radians'], dtype=np.float64),
                         np.asarray(response['right_radians'], dtype=np.float64)], axis=1)
                    metrics.add(predicted, anchor.expected(), anchor.valid_mask())
            else:
                row = stream.emit_once(now_ns=now_ns)
            publish_replay_hands(hands, guard, row, command, source, now_ns(),
                                 print_line=lambda line: print(line, flush=True),
                                 auto=auto_hands)
            sleep(0.002)
        if pump is not None:
            pump.stop('replay_window_complete')
            report.update(requests_submitted=len(requests_seen),
                          responses_received=len(responses_seen),
                          responses_discarded_late=pump.late_responses,
                          discarded_expired_rows=pump.session.expired_rows,
                          published_body_packets=pump.stream.next_frame,
                          source_record=anchors.as_record())
            if not scored:
                raise ReplayError('no model response was accepted during the replay window')
        else:
            stream.stop('replay_window_complete')
            report.update(recorded_rows_sent=stream.sent_packets,
                          recorded_rows_skipped=stream.skipped_rows,
                          published_body_packets=stream.sent_packets,
                          discarded_expired_rows=0)
        report.update(passed=True, started_ns=playback_start, ended_ns=now_ns(),
                      heartbeat_gaps=getattr(guard, 'heartbeat_lost_ticks', 0),
                      hand_commands_sent=(hands.sent_packets if hands is not None else 0),
                      hands_sent=bool(hands is not None and hands.sent_packets),
                      metrics=(metrics.as_record() if pump is not None else None),
                      hand_agent_accepted_mode=(hand_agent_reported(source)[0]
                                                if hands is not None else None))
    except (Exception, KeyboardInterrupt) as error:
        report['error'] = f'{type(error).__name__}: {error}'
        if pump is not None:
            report.update(requests_submitted=len(requests_seen),
                          responses_received=len(responses_seen),
                          responses_discarded_late=pump.late_responses,
                          metrics=metrics.as_record())
    finally:
        if pump is not None:
            pump.stop(report.get('error', 'live replay finished'))
        if stream is not None:
            stream.stop(report.get('error', 'live replay finished'))
        if hands is not None:
            try:
                hands.close()
            except BaseException:
                pass
        if sink is not None:
            # Release the exclusive XPUB bind even when no sender was created;
            # otherwise the next attempt cannot own the endpoint.
            try:
                sink.close()
            except BaseException:
                pass
        if guard is not None:
            try:
                guard.close()
            except BaseException:
                pass
        save_json(output / 'report.json', report)
        if metrics.rows:
            save_json(output / 'score.json', dict(metrics=metrics.as_record()))
    print(json.dumps(report, indent=2))
    return report


def build_parser():
    """The CLI, exposed so the defaults themselves are testable."""
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    modes = parser.add_subparsers(dest='mode', required=True)

    def common(child):
        child.add_argument('--package', type=Path, required=True,
                           help='prepared replay package (directory or plan.json)')
        child.add_argument('--bundle', type=Path, required=True)
        child.add_argument('--source', choices=SOURCE_MODES, required=True)
        child.add_argument('--output', type=Path, required=True,
                           help='new directory under experiments')
        child.add_argument('--noise-seed', type=int, default=0)
        child.add_argument('--decoder-evidence', type=Path)
        child.add_argument('--sonic-payload', type=Path,
                           help='SONIC payload directory to hash (model_decoder.onnx)')

    capture = modes.add_parser('capture')
    common(capture)
    capture.add_argument('--viewer', action='store_true')
    capture.add_argument('--viewer-port', type=int, default=19079)
    capture.add_argument('--viewer-assets', type=Path)

    live = modes.add_parser('live')
    common(live)
    # The per-run artifacts (site profile, observation binding, measured clock
    # map and its evidence) are produced together by md_wla_thor_start.py into one
    # run directory, so that directory is the natural single argument.
    live.add_argument('--run-dir', type=Path,
                      help='md_wla_thor_start.py run directory: site.json, '
                           'observation_binding.json, clock/{clock_mapping,evidence}.json')
    # Both permits are on by default, matching how the Thor entry is driven today:
    # the consent lives in a reviewed file, not in a per-run flag the operator
    # retypes. --no-permit-* withdraws it for a single run.
    live.add_argument('--permit-body-actuation', dest='permit_body_actuation',
                      action='store_true', default=True,
                      help='default: allowed (use --no-permit-body-actuation to withhold)')
    live.add_argument('--no-permit-body-actuation', dest='permit_body_actuation',
                      action='store_false')
    live.add_argument('--permit-hand-actuation', dest='permit_hand_actuation',
                      action='store_true', default=True,
                      help='default: allowed (use --no-permit-hand-actuation to withhold)')
    live.add_argument('--no-permit-hand-actuation', dest='permit_hand_actuation',
                      action='store_false')
    # Auto arm/enable is the default, matching the Thor entry this deployment is
    # driven with. --no-auto-hand-sequence restores fully manual control.
    live.add_argument('--auto-hand-sequence', dest='auto_hand_sequence',
                      action='store_true', default=True,
                      help='default: advance arm -> enable once the body heartbeat is '
                           'enabled; a typed command still takes precedence')
    live.add_argument('--no-auto-hand-sequence', dest='auto_hand_sequence',
                      action='store_false',
                      help='wait for typed arm/enable instead')
    live.add_argument('--body-bind',
                      help='body token endpoint (default: deploy/site.json thor_address:5556)')
    live.add_argument('--hand-command-endpoint')
    live.add_argument('--hand-controller-id', default=DEFAULT_HAND_CONTROLLER_ID)
    live.add_argument('--site', type=Path, help='default: <run-dir>/site.json')
    live.add_argument('--observation-binding', type=Path,
                      help='default: <run-dir>/observation_binding.json')
    live.add_argument('--clock-map', type=Path,
                      help='default: <run-dir>/clock/clock_mapping.json')
    live.add_argument('--clock-evidence', type=Path,
                      help='default: <run-dir>/clock/evidence.json')
    live.add_argument('--observation-lease-ms', type=int)
    live.add_argument('--ready-timeout-s', type=float, default=60.0)

    return parser


def resolve_live_paths(args):
    """Fill the per-run artifact paths; explicit flags win over --run-dir."""
    if args.run_dir is not None:
        args.site = args.site or args.run_dir / 'site.json'
        args.observation_binding = (args.observation_binding
                                    or args.run_dir / 'observation_binding.json')
        args.clock_map = args.clock_map or args.run_dir / 'clock' / 'clock_mapping.json'
        args.clock_evidence = (args.clock_evidence
                               or args.run_dir / 'clock' / 'evidence.json')
    missing = [flag for flag, value in (('--site', args.site),
                                        ('--observation-binding', args.observation_binding),
                                        ('--clock-map', args.clock_map),
                                        ('--clock-evidence', args.clock_evidence))
               if value is None]
    if missing:
        raise ReplayError('live replay needs ' + ', '.join(missing)
                          + ', or --run-dir pointing at an md_wla_thor_start.py run')
    # Both wires follow this deployment's own site settings, so replay cannot end
    # up publishing on a different interface than the one discovery verified.
    from md_wla_site import settings
    configured = settings().get('thor_address')
    address = parse_ipv4(configured, 'deploy/site.json thor_address') if configured else THOR_ADDRESS
    args.body_bind = args.body_bind or with_port(address, BODY_TOKEN_PORT)
    args.hand_command_endpoint = (args.hand_command_endpoint
                                  or with_port(address, HAND_COMMAND_PORT))
    return args


def main(argv=None):
    args = build_parser().parse_args(argv)
    if args.mode == 'live':
        try:
            resolve_live_paths(args)
        except ReplayError as error:
            raise SystemExit(str(error))
    selection = load_selection(args.bundle)
    plan = load_replay_plan(args.package)
    if args.source == 'prediction' and not plan.video.get('path'):
        raise SystemExit('prediction replay needs the episode video in the package')
    if args.mode == 'capture':
        report = run_capture(args, plan=plan, selection=selection)
    else:
        report = run_live(args, plan=plan, selection=selection)
    return 0 if report.get('passed') else 1


if __name__ == '__main__':
    raise SystemExit(main())
