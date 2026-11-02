"""Continuous Thor publisher for the protocol-v4 body wire.

Ordinary loss publishes nothing and the controller keeps standing on its local
reference. This process has no remote stop: protocol v4 carries no stop field, so
a stop-shaped packet would be decoded as motion. Stopping the robot belongs to
the operator's local `o`/`O` and the hardware e-stop.
"""
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import math
import signal
import struct
import threading
import time
import uuid
from pathlib import Path

from md_wla_body_control import (ConsoleCommands, ZmqBodySink, hand_agent_reported,
                                 request_hand_mode, validate_transport, observation_ages)
from md_wla_live_control import load_clock
from md_wla_plan_bridge import BridgeError, SECOND_NS, read_json, save_json, http_call, validate_receipt
from md_wla_revo2_live import Revo2HandCommandSender
from md_wla_stream_runtime import InferencePump, ShadowSource, history_not_ready_types
from md_wla_viewer_telemetry import body_target_fields, canonical_body_row

# Auto-start retries arm/enable on this cadence instead of every control tick
# (the loop runs at ~2 ms). Long enough to stay readable, short enough that a
# token gap that just closed is picked up almost immediately.
AUTO_HAND_RETRY_NS = 200_000_000
# Protocol-v4 body payload: a fixed 1280-byte JSON header holds the lease
# metadata, so the token always starts at the same offset behind the topic.
VIEWER_PACKET_TOPIC = b'wla_pose'
VIEWER_HEADER_BYTES = 1280
VIEWER_TOKEN_WIDTH = 64
VIEWER_TOKEN_OFFSET = len(VIEWER_PACKET_TOPIC) + VIEWER_HEADER_BYTES


def hand_body_ready(source, now):
    status = getattr(source.sensors, 'body_status', None)
    if not status:
        return False
    packet, received = status
    return (0 <= now - received < 200_000_000 and packet.get('state') == 'enabled'
            and not packet.get('estop') and not packet.get('fault'))


def revoke_hands(hands):
    if hands is not None and hands.is_alive():
        if hands.mode not in (None, 'disarm'):
            hands.request_mode('disarm')
            print('Hands disarmed: type arm then enable after body control resumes.', flush=True)
        hands.mode = None
        hands.last_row = None


class BodyPauseHands:
    """Mirror robot p/[ into hand hold/resume without rearming a disarmed hand."""
    def __init__(self):
        self.paused = False
        self.resume_enable = False
        self.auto_enable_blocked = False

    def update(self, source, hands, now, command=None):
        sample = getattr(source.sensors, 'body_operator_paused', None)
        # Missing/stale telemetry cannot clear an already observed pause.
        if sample is not None and 0 <= now - sample[1] < 500_000_000:
            self.paused = sample[0]
        if command in ('disarm', 'hold'):
            self.resume_enable = False
            self.auto_enable_blocked = True
        elif command in ('arm', 'enable') and not self.paused:
            self.auto_enable_blocked = False
        if self.paused and hands.mode == 'enable':
            self.resume_enable = command not in ('disarm', 'hold')
            hands.request_mode('hold')
        return self.paused

    def resume(self, hands, body_ready, now):
        if not self.paused and self.resume_enable:
            if hands.mode != 'hold':
                self.resume_enable = False
            elif body_ready and hands.can_enable(now):
                hands.request_mode('enable')
                self.resume_enable = False


def _field(container, name):
    """Read one field from an object or a mapping, or None.

    The pinned feedback contract exposes ``hands`` as a read-only mapping
    (``MappingProxyType``), which is not a ``dict`` instance. An isinstance(dict)
    check therefore silently missed every real packet, so match the abstract
    Mapping type instead.
    """
    if container is None:
        return None
    if isinstance(container, Mapping):
        return container.get(name)
    return getattr(container, name, None)


def measured_hand_targets(source):
    """Measured SDK-normalized hand positions from the last ACCEPTED sample.

    Used only for an in-place enable while the body merely stands. Returns None
    instead of guessing when the deployed feedback contract does not expose the
    measured field, so the caller falls back to requiring a plan row.
    """
    samples = _field(getattr(source, 'sensors', None), 'hands')
    if not samples:
        return None
    packet = samples[-1][1]
    result = {}
    for side in ('left', 'right'):
        hand = _field(_field(packet, 'hands'), side)
        values = _field(hand, 'position_norm')
        if values is None:
            return None
        try:
            numbers = [float(value) for value in values]
        except (TypeError, ValueError):
            return None
        if len(numbers) != 6:
            return None
        result[side] = numbers
    return result


def viewer_token(packet_hex):
    """Decode the 64 token values from one emitted v4 packet, or return None.

    The layout is the sender's own wire format (``md_wla_live_control`` writes
    ``TOPIC + header.ljust(1280) + struct.pack('<64fq', *token, frame_index)``),
    so the payload starts after the topic and the fixed-capacity header.
    Decoding here rather than in the sender keeps the published bytes untouched.
    """
    if not isinstance(packet_hex, str):
        return None
    try:
        raw = bytes.fromhex(packet_hex)
    except ValueError:
        return None
    if not raw.startswith(VIEWER_PACKET_TOPIC) or len(raw) < VIEWER_TOKEN_OFFSET + 4:
        return None
    values = []
    for index in range(VIEWER_TOKEN_WIDTH):
        value = struct.unpack_from('<f', raw, VIEWER_TOKEN_OFFSET + index * 4)[0]
        if not math.isfinite(value):
            return None
        values.append(value)
    return values


def viewer_hand_measured(source):
    """Six measured SDK channels per side, or None when no accepted sample exists.

    Reads through ``_field`` rather than ``getattr``/``isinstance(dict)``: the
    pinned feedback contract exposes ``hands`` as a read-only MappingProxyType,
    so a dict check would report every hand as unavailable on a live robot.
    """
    samples = _field(getattr(source, 'sensors', None), 'hands')
    if not samples:
        return None
    packet = samples[-1][1]
    hands = _field(packet, 'hands')
    result = {}
    for side in ('left', 'right'):
        values = _field(_field(hands, side), 'position_norm')
        if values is None:
            return None
        result[side] = [float(value) for value in values]
    return result


def viewer_body_state(source):
    """The body-control heartbeat state this sender last saw."""
    status = getattr(getattr(source, 'sensors', None), 'body_status', None)
    if not status:
        return None
    return _field(status[0], 'state')


def viewer_body_measured(source):
    """Read measured positions from the observation cache's (stamp, q) rows.

    R3SensorMixin stores only the joint-position array, not the raw wire packet.
    Velocities are not retained there, so leave them unavailable rather than
    inventing zero velocities or deriving them from arrival times.
    """
    samples = getattr(getattr(source, 'sensors', None), 'body', None)
    if not samples:
        return None, None
    positions = samples[-1][1]
    if positions is None:
        return None, None
    return [float(value) for value in positions], None


def viewer_measurement_ages(source, now):
    """Age the actual cached samples, including the older of the two hands.

    The sensor health report uses *_accepted_ms, whereas the viewer consumes
    *_ms. Reading the sample stamps also works when health diagnostics fail;
    receiving another camera frame must never refresh a frozen measured pose.
    """
    sensors = getattr(source, 'sensors', None)
    ages = {}
    for name in ('body', 'hands'):
        samples = getattr(sensors, name, None)
        if samples:
            sample = samples[-1]
            stamp = min(sample[2]) if name == 'hands' and len(sample) > 2 else sample[0]
            ages[name + '_ms'] = (now - stamp) / 1e6
    return ages


def viewer_camera(source):
    """Newest raw camera frame cached by the observation layer, with its age."""
    sensors = getattr(source, 'sensors', None)
    jpeg = getattr(sensors, 'last_camera_jpeg', None)
    if not jpeg:
        return None
    stamp = getattr(sensors, 'last_camera_jpeg_ns', None)
    age_ms = (time.monotonic_ns() - stamp) / 1e6 if isinstance(stamp, int) else None
    return jpeg, age_ms, getattr(sensors, 'last_camera_jpeg_frame', None)


def viewer_counters(pump, sink, hands):
    """Read the sender's counters defensively.

    These are only displayed, so a missing attribute must degrade to None rather
    than raise inside the control loop that publishes tokens.
    """
    def read(owner, attribute):
        return getattr(owner, attribute, None) if owner is not None else None

    session = read(pump, 'session')
    timing = None
    # The pump measures each worker stage itself; the viewer only displays it.
    # A pump without timing support (or a test double) simply reports nothing.
    if pump is not None and hasattr(pump, 'timing'):
        try:
            timing = pump.timing()
        except Exception:
            timing = None
    return {
        'discarded_expired_rows': read(session, 'expired_rows'),
        'published_body_packets': read(sink, 'published_packets'),
        'hand_commands_sent': read(hands, 'sent_packets'),
        'timing': timing,
    }


def publish_viewer_sample(viewer, source, hands, row, now, counters=None, *, pump=None):
    """Push one coherent sample into the read-only store.

    Never raises: a viewer problem must not disturb token publication or the
    hand interlock. Values that are absent stay absent rather than becoming zero.
    """
    if viewer is None:
        return
    try:
        body_q, body_dq = viewer_body_measured(source)
        measured = viewer_hand_measured(source)
        model = None
        token = None
        token_age_ms = None
        if row is not None:
            model = {'left': row.get('left_radians'), 'right': row.get('right_radians')}
            token = viewer_token(row.get('packet_hex'))
            token_age_ms = (now - row['now_ns']) / 1e6
            if not 0 <= token_age_ms < 500:
                model = None
        published = None
        hand_mode = None
        target_source = None
        agent_mode = None
        agent_fault = None
        if hands:
            held = hands.held_targets or {}
            published = {'left': held.get('left'), 'right': held.get('right')}
            hand_mode = hands.mode
            target_source = hands.target_source
            agent_mode, agent_fault = hand_agent_reported(source)
        camera = viewer_camera(source)
        if camera is not None:
            viewer.store.set_camera(camera[0], frame_number=camera[2])
        ages = viewer_measurement_ages(source, now)
        if camera is not None and camera[1] is not None:
            ages['camera_ms'] = camera[1]
        if ages.get('body_ms') is None or not 0 <= ages['body_ms'] < 500:
            body_q = body_dq = None
        if ages.get('hands_ms') is None or not 0 <= ages['hands_ms'] < 500:
            measured = None
        pause = getattr(getattr(source, 'sensors', None), 'body_operator_paused', None)
        paused = pause[0] if pause and 0 <= now - pause[1] < 500_000_000 else None
        if paused:
            model = None
        target_fields = body_target_fields(getattr(source, 'sensors', None), now)
        responses = getattr(pump, 'responses', None)
        response = responses[-1] if responses else None
        canonical = canonical_body_row(response, now, row)
        body_samples = getattr(getattr(source, 'sensors', None), 'body', None)
        viewer.store.update(
            body_q=body_q, body_dq=body_dq,
            body_sample_ns=body_samples[-1][0] if body_samples and body_q is not None else None,
            body_index=getattr(getattr(source, 'sensors', None), 'body_index', None),
            **target_fields,
            canonical_body=canonical,
            hand_measured=measured, hand_model=model, hand_published=published,
            plan_age_ms=token_age_ms,
            hand_mode=hand_mode, hand_target_source=target_source,
            hand_agent_mode=agent_mode, hand_agent_fault=agent_fault,
            body_state=viewer_body_state(source),
            operator_paused=paused,
            token_frame_index=row.get('frame_index') if row is not None else None,
            token_norm=math.sqrt(sum(value * value for value in token)) if token else None,
            token_head=token[:8] if token else None,
            token_age_ms=token_age_ms,
            ages=ages,
            camera_frame_number=camera[2] if camera is not None else None,
            discarded_expired_rows=(counters or {}).get('discarded_expired_rows'),
            published_body_packets=(counters or {}).get('published_body_packets'),
            hand_commands_sent=(counters or {}).get('hand_commands_sent'),
            timing=(counters or {}).get('timing'),
        )
    except Exception as error:
        print('viewer sample skipped: ' + type(error).__name__ + ': ' + str(error),
              flush=True)


def run(args, *, selection, refresh_clock):
    if not args.permit_body_actuation or not validate_transport(args):
        raise BridgeError('continuous publishing requires explicit actuation and fixed endpoints')
    for path, digest in ((args.site, args.site_sha256),
                         (args.observation_binding, args.observation_binding_sha256)):
        if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise BridgeError('continuous launch artifact changed: ' + str(path))
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    viewer = None
    if getattr(args, 'viewer', False):
        from md_wla_viewer import ViewerServer, ViewerStore
        requested = getattr(args, 'viewer_port', None)
        if not requested:
            raise BridgeError('--viewer requires a resolved --viewer-port')
        viewer = ViewerServer(ViewerStore(), port=requested,
                              bind=getattr(args, 'viewer_bind', '0.0.0.0'),
                              assets_root=getattr(args, 'viewer_assets', None)
                              or (Path(__file__).resolve().parents[1] / 'assets/viewer'))
        viewer.start()
        print('VIEWER_READ_ONLY ' + viewer.url, flush=True)
        print('VIEWER_READ_ONLY note: monitoring only; no control endpoint exists. '
              'Bind is ' + str(viewer.bind) + '.', flush=True)
    report = dict(schema='md_wla.continuous_control.v1', publisher_completed=False,
                  duration_s=args.duration_s, explicit_stop=False, clock_epochs=0,
                  body_wire='sonic.zmq.packed.v4', plan_window_ms=1000,
                  discarded_expired_rows=0, remote_stop_supported=False,
                  published_body_packets=0, physical_execution_verified=False)
    stop = threading.Event()
    handlers = {sig: signal.signal(sig, lambda *_: stop.set()) for sig in (signal.SIGINT, signal.SIGTERM)}
    worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix='clock-renewal')
    pending = None
    warming = None
    pause_hands = BodyPauseHands()
    source = pump = sink = hands = None
    epoch = 0
    next_probe = 0
    next_viewer_ns = 0
    latest_viewer_row = None
    last_health = 0
    next_auto_hand_ns = 0
    auto_hand_waiting = False
    auto_hand_block = None
    boot = Path('/proc/sys/kernel/random/boot_id').read_text().strip()
    clock = None
    site_path, binding_path = args.site, args.observation_binding
    session = uuid.uuid4().hex

    def save_epoch(reason=None):
        if pump:
            save_json(output / ('epoch-%04d.json' % epoch),
                      dict(session=session, reason=reason or pump.reason, events=list(pump.events),
                           late_responses=pump.late_responses, recent_ticks=list(pump.ticks),
                           plan_coverage=pump.coverage()))

    def make_source(new_clock, new_site, new_binding):
        binding = read_json(new_binding)
        replacement = ShadowSource(new_site, selection=selection, observation_binding=binding,
                              clock=new_clock, hand_command_session=session if hands else None,
                              observation_lease_ms=args.observation_lease_ms,
                              hand_state_hold_ms=args.hand_state_hold_ms)
        if hands:
            # Feedback from an earlier epoch may still be in flight; accept its
            # measurements, never its command authority.
            previous_session = hands.session_id
            replacement.sensors.accepted_hand_sessions = (
                replacement.sensors.accepted_hand_sessions | frozenset((previous_session,)))
            if previous_session != session:
                # Safety net only: this run keeps one hand session for its whole
                # lifetime, because a new session id makes the agent force-disarm.
                # If a future change does rotate it, the local mode must be reset
                # in the same step. Leaving mode='enable' would deadlock the hand
                # path: the agent waits for arm while the sender keeps publishing
                # enable packets it ignores.
                hands.mode = None
                hands.held_targets = None
                hands.measured_hold = None
                print('hand session changed for clock epoch ' + str(epoch + 1)
                      + '; the agent disarms on a new session, so arm is re-sent',
                      flush=True)
            hands.session_id = session
        return replacement

    def open_epoch():
        nonlocal source, pump, next_probe
        source = make_source(clock, site_path, binding_path)
        pump = InferencePump(session, clock, sink, selection=selection,
                             robot_boot_id=args.robot_boot_id, continuous=True)
        next_probe = clock.local_start_ns + 60 * SECOND_NS
        report['clock_epochs'] += 1

    try:
        clock = load_clock(args.clock_map, args.clock_evidence, robot_boot_id=args.robot_boot_id,
                           thor_boot_id=boot, now_ns=time.monotonic_ns())
        validate_receipt(http_call('/receipt'), selection)
        sink = ZmqBodySink(args.body_bind, permit_actuation=True)
        if args.permit_hand_actuation:
            hands = Revo2HandCommandSender(args.hand_command_endpoint,
                                           controller_id=args.hand_controller_id,
                                           session_id=session, permit_actuation=True,
                                           permit_measured_hold=getattr(
                                               args, 'enable_at_measured_hold', False)).start()
        console = ConsoleCommands(accepted=('arm', 'enable', 'hold', 'disarm', 'stop', 'done'))
        open_epoch()
        started = time.monotonic_ns()
        deadline = started + int(args.duration_s * SECOND_NS) if args.duration_s else None
        print('CONTINUOUS_READY: ] local SONIC, [ initial Thor handover; '
              'Thor console: arm / enable / hold / disarm; STOP stops publishing only.', flush=True)
        print('ACTION_TIMING: inference=on_completion_with_fresh_observation, '
              'plan_window=1000ms, no row replay, no transmitter timeout; '
              'expired rows are discarded and the controller keeps standing.', flush=True)
        while not stop.is_set() and (deadline is None or time.monotonic_ns() < deadline):
            now = time.monotonic_ns()
            command = console.poll()
            if command == 'stop':
                report['explicit_stop'] = True
                # This wire has no stop field: a "stop packet" would be decoded
                # as an ordinary motion token. Publication stops here; the robot
                # keeps standing until the operator presses o/O on the robot
                # terminal or uses the hardware e-stop.
                print('Thor STOP: publication stops here; it does NOT stop the robot.', flush=True)
                pump.stop('explicit_operator_stop')
                break
            if command == 'done':
                break
            if pending is None and warming is None and now >= next_probe:
                pending = worker.submit(refresh_clock)
                next_probe = now + 10 * SECOND_NS
            if pending is not None and pending.done():
                try:
                    renewed = pending.result()
                except Exception as error:
                    report['clock_refresh_error'] = str(error)
                    print('Clock refresh unavailable: ' + str(error), flush=True)
                    next_probe = now + 10 * SECOND_NS
                else:
                    # Pair new samples under the new measured map while the old
                    # source and inference pump keep serving valid action rows.
                    old_identity = read_json(binding_path)
                    new_identity = read_json(renewed[2])
                    old_identity.pop('clock_evidence_sha256', None)
                    new_identity.pop('clock_evidence_sha256', None)
                    if old_identity != new_identity:
                        raise BridgeError('clock renewal changed observation identity; restart sender')
                    warming = (make_source(*renewed), renewed, now)
                pending = None
            if warming is not None:
                replacement, renewed, warm_started = warming
                replacement.poll()
                now = time.monotonic_ns()
                try:
                    replacement.frozen_prepare(now)
                except history_not_ready_types(selection):
                    pass
                else:
                    renewed[0].require(now, args.robot_boot_id)
                    save_epoch('clock_epoch_complete')
                    previous = source
                    source = replacement
                    clock, site_path, binding_path = renewed
                    pump.stream.renew_clock(clock)
                    # Keep plan deadlines, pending inference, request sequence,
                    # packet cadence and hand session; no replay or retiming.
                    pump.events.clear()
                    pump.ticks.clear()
                    epoch += 1
                    report['clock_epochs'] += 1
                    report['clock_warmup_ms'] = round((now - warm_started) / 1e6, 1)
                    next_probe = clock.local_start_ns + 60 * SECOND_NS
                    warming = None
                    previous.close()
                    print('CLOCK_RENEWED: warmed observations switched; active plan and '
                          'inference preserved, no intentional stream gap.', flush=True)
            if now >= clock.local_end_ns - clock.uncertainty_ns:
                # An expired mapping cannot pair new observations, so no new plan
                # is built. It does not revoke the body or the hands: the robot
                # keeps standing on its local reference and the sender keeps its
                # already-bounded behaviour of publishing nothing.
                report['clock_gap_ms'] = round(
                    (now - (clock.local_end_ns - clock.uncertainty_ns)) / 1_000_000, 1)
                stop.wait(0.02)
                continue
            source.poll()
            row = pump.step()
            if row is not None:
                latest_viewer_row = row
            now = time.monotonic_ns()
            if row is not None and not report.get('stream_announced'):
                report['stream_announced'] = True
                print('BODY_STREAM_PUBLISHING ' + sink.endpoint, flush=True)
            if hands:
                body_ready = hand_body_ready(source, now)
                paused = pause_hands.update(source, hands, now, command)
                if row is not None:
                    # The row keeps its own validity; the sender stops renewing it
                    # after ROW_TARGET_VALID_NS and holds the last target instead.
                    hands.offer_row(row)
                pause_hands.resume(hands, body_ready, now)
                if not body_ready:
                    # The body heartbeat is the hand interlock. Without it the
                    # agent refuses arm, so nothing is renewed and its own 200 ms
                    # lease disarms. No target is invented here.
                    pass
                else:
                    if getattr(args, 'enable_at_measured_hold', False):
                        # Keep this fresh continuously. Gating it on "no row has
                        # ever arrived" meant a session that once had a plan could
                        # never enable from measured positions afterwards.
                        measured = measured_hand_targets(source)
                        if measured is not None:
                            hands.set_measured_hold_target(measured)
                    hands.tick()
                if command == 'disarm':
                    revoke_hands(hands)
                elif command in ('arm', 'enable', 'hold'):
                    if paused and command == 'enable':
                        print('hand enable refused: robot is paused; [ resumes.', flush=True)
                    elif body_ready:
                        accepted, detail = request_hand_mode(hands, source, command)
                        print('hand ' + command + ': ' + detail, flush=True)
                    else:
                        print('hand request refused: the body heartbeat is not enabled.', flush=True)
                elif (command is None and getattr(args, 'auto_hand_sequence', False)
                      and not body_ready and now >= next_auto_hand_ns):
                    # Auto-start waits on the body heartbeat. Say it once: a
                    # silent skip looked identical to a broken hand path.
                    status = getattr(source.sensors, 'body_status', None)
                    state = status[0].get('state') if status else None
                    reason = 'no body_status yet' if not status else 'state=' + str(state)
                    next_auto_hand_ns = now + AUTO_HAND_RETRY_NS
                    if auto_hand_block != reason:
                        auto_hand_block = reason
                        print('hand auto: waiting for body heartbeat enabled (' + reason
                              + '); hands stay disarmed', flush=True)
                elif (command is None and body_ready
                      and not paused
                      and not pause_hands.auto_enable_blocked
                      and getattr(args, 'auto_hand_sequence', False)
                      and now >= next_auto_hand_ns):
                    # Same two-step interlock the body-control console used, now
                    # driven by the agent's own acknowledged mode. There is no
                    # local-mode gate on the arm step: this process' mode is
                    # optimistic and can run ahead of the agent, because a 200 ms
                    # command-lease expiry disarms the agent without telling us.
                    # Gating arm on the local mode therefore deadlocked the
                    # sequence (mode='enable' with reported='disarm' matched
                    # neither branch, so the hands stayed down for the rest of
                    # the run); the arm is re-sent on the retry cadence instead.
                    reported, fault = hand_agent_reported(source)
                    if fault:
                        next_auto_hand_ns = now + AUTO_HAND_RETRY_NS
                        if auto_hand_block != ('fault', fault):
                            auto_hand_block = ('fault', fault)
                            print('hand auto: agent reports fault ' + repr(fault)
                                  + '; hands stay disarmed', flush=True)
                    if not fault:
                        if reported == 'disarm':
                            hands.request_mode('arm')
                            next_auto_hand_ns = now + AUTO_HAND_RETRY_NS
                            print('hand arm: automatic (agent accepted_mode=disarm)', flush=True)
                        elif hands.mode == 'arm' and reported == 'arm':
                            # An enable needs a live target. request_mode raises when
                            # there is none, which used to abort the transmitter
                            # during an ordinary token gap, so check first and let
                            # the next tick retry instead.
                            if hands.can_enable(now):
                                hands.request_mode('enable')
                                next_auto_hand_ns = now + AUTO_HAND_RETRY_NS
                                auto_hand_waiting = False
                                print('hand enable: automatic (agent accepted_mode=arm, '
                                      'target_source=' + str(hands.target_source) + ')',
                                      flush=True)
                            else:
                                # Enable needs a live target. Before the operator
                                # presses [ there is no plan row at all, so say so
                                # once instead of going quiet after the arm line.
                                if not auto_hand_waiting:
                                    auto_hand_waiting = True
                                    print('hand enable: waiting for a current plan row '
                                          '(press [ on the robot terminal); retrying '
                                          'every ' + str(AUTO_HAND_RETRY_NS // 1_000_000)
                                          + ' ms', flush=True)
                                next_auto_hand_ns = now + AUTO_HAND_RETRY_NS
            if pump.future is None:
                try:
                    prepare = source.frozen_prepare(now)
                except history_not_ready_types(selection):
                    pass
                else:
                    pump.request_next(prepare)
            # Monitoring must not compete with observation encoding at 500 Hz.
            # Token publication and hand heartbeats keep their own cadence.
            if viewer is not None and now >= next_viewer_ns:
                publish_viewer_sample(viewer, source, hands, latest_viewer_row, now,
                                      viewer_counters(pump, sink, hands), pump=pump)
                next_viewer_ns = now + 50_000_000
            if now - last_health >= SECOND_NS:
                last_health = now
                report.update(published_body_packets=sink.published_packets,
                              operator_paused=pause_hands.paused,
                              timing=pump.timing(),
                              plan_coverage=pump.coverage(now_ns=now),
                              discarded_expired_rows=pump.session.expired_rows,
                              observation_ages=observation_ages(source, now))
                if hands:
                    # Hand counters were only written at cleanup, so a running
                    # sender gave no way to tell whether hands were being driven.
                    # The local mode is optimistic (set before publish), so the
                    # only proof the agent accepted anything is its own feedback.
                    agent_mode, agent_fault = hand_agent_reported(source)
                    feedback = getattr(source.sensors, 'latest_feedback', None)
                    feedback = feedback[0] if feedback else None
                    held = hands.held_targets or {}
                    report.update(hand_commands_sent=hands.sent_packets,
                                  hand_sent_by_mode=dict(hands.sent_by_mode),
                                  hand_dropped_packets=hands.dropped_packets,
                                  hand_mode=hands.mode,
                                  hand_target_source=hands.target_source,
                                  hand_agent_mode=agent_mode,
                                  hand_agent_fault=agent_fault,
                                  hand_agent_mode_reject_reason=_field(feedback, 'mode_reject_reason'),
                                  hand_agent_lease_valid=_field(feedback, 'lease_valid'),
                                  hand_targets_sample={
                                      side: [round(v, 3) for v in held.get(side, [])]
                                      for side in ('left', 'right')})
                temporary = output / '.status.json.tmp'
                temporary.write_text(json.dumps(report, indent=2) + '\n')
                temporary.replace(output / 'status.json')
            stop.wait(0.002)
        report['publisher_completed'] = True
    except Exception as error:
        report['error'] = type(error).__name__ + ': ' + str(error)
        print(report['error'], flush=True)
    finally:
        def cleanup(action):
            try:
                action()
            except Exception as error:
                report.setdefault('cleanup_errors', []).append(str(error))
        cleanup(lambda: revoke_hands(hands))
        if pump:
            cleanup(lambda: pump.stop('normal_end' if report['publisher_completed'] else 'publisher_unavailable'))
            report.update(timing=pump.timing(), plan_coverage=pump.coverage(),
                          discarded_expired_rows=pump.session.expired_rows)
            cleanup(save_epoch)
        if source:
            cleanup(source.close)
        if warming is not None:
            cleanup(warming[0].close)
        if hands:
            cleanup(hands.close)
            report['hand_commands_sent'] = hands.sent_packets
        if sink:
            cleanup(sink.close)
            report['published_body_packets'] = sink.published_packets
        if viewer is not None:
            # Export only after publication has stopped: a full history JSON
            # must not take the GIL away from body/hand heartbeats during motion.
            cleanup(viewer.close)
            cleanup(lambda: save_json(output / 'viewer_history.json', {
                'schema': 'md_wla.viewer_history.v1',
                'snapshot': viewer.store.snapshot(),
                **viewer.store.history(),
            }))
        worker.shutdown(wait=False, cancel_futures=True)
        for sig, handler in handlers.items():
            signal.signal(sig, handler)
        save_json(output / 'report.json', report)
    return 0 if report['publisher_completed'] and not report.get('cleanup_errors') else 1
