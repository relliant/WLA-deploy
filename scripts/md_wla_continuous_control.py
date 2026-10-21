"""Continuous Thor publisher: ordinary loss yields SONIC; only explicit STOP stops motion."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import signal
import threading
import time
import uuid
from pathlib import Path

from md_wla_body_control import (ConsoleCommands, ZmqBodySink, request_hand_mode,
                                 validate_transport, observation_ages)
from md_wla_live_control import load_clock
from md_wla_plan_bridge import BridgeError, SECOND_NS, read_json, save_json, http_call, validate_receipt
from md_wla_revo2_live import Revo2HandCommandSender
from md_wla_stream_runtime import InferencePump, ShadowSource, history_not_ready_types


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


def run(args, *, selection, refresh_clock):
    if not args.permit_body_actuation or not validate_transport(args):
        raise BridgeError('continuous publishing requires explicit actuation and fixed endpoints')
    for path, digest in ((args.site, args.site_sha256),
                         (args.observation_binding, args.observation_binding_sha256)):
        if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise BridgeError('continuous launch artifact changed: ' + str(path))
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    report = dict(schema='md_wla.continuous_control.v1', publisher_completed=False,
                  duration_s=args.duration_s, explicit_stop=False, clock_epochs=0,
                  row_slack_ms=300, final_row_hold_ms=1000, transport_timeout_ms=1000,
                  maximum_plan_execution_age_ms=2000,
                  published_body_packets=0, physical_execution_verified=False)
    stop = threading.Event()
    handlers = {sig: signal.signal(sig, lambda *_: stop.set()) for sig in (signal.SIGINT, signal.SIGTERM)}
    worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix='clock-renewal')
    pending = None
    source = pump = sink = hands = None
    epoch = 0
    next_probe = 0
    next_request = 0
    last_health = 0
    boot = Path('/proc/sys/kernel/random/boot_id').read_text().strip()
    clock = None
    site_path, binding_path = args.site, args.observation_binding
    session = uuid.uuid4().hex

    def save_epoch():
        if pump:
            save_json(output / ('epoch-%04d.json' % epoch),
                      dict(session=session, reason=pump.reason, events=list(pump.events),
                           late_responses=pump.late_responses, recent_ticks=list(pump.ticks)))

    def open_epoch():
        nonlocal source, pump, next_probe
        binding = read_json(binding_path)
        source = ShadowSource(site_path, selection=selection, observation_binding=binding,
                              clock=clock, hand_command_session=session if hands else None,
                              observation_lease_ms=args.observation_lease_ms,
                              hand_state_hold_ms=args.hand_state_hold_ms)
        if hands:
            # A previous epoch's feedback may still be in flight during the
            # disarm handshake; accept its measurements, never its command authority.
            source.sensors.accepted_hand_sessions = (
                source.sensors.accepted_hand_sessions | frozenset((hands.session_id,)))
            hands.session_id = session
            hands.request_mode('disarm')
            hands.mode = None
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
                                           session_id=session, permit_actuation=True).start()
        console = ConsoleCommands(accepted=('arm', 'enable', 'hold', 'disarm', 'stop', 'done'))
        open_epoch()
        started = time.monotonic_ns()
        deadline = started + int(args.duration_s * SECOND_NS) if args.duration_s else None
        print('CONTINUOUS_READY: ] local SONIC, [ initial Thor handover; '
              'Thor console: arm / enable / hold / disarm, STOP stops motion, done returns to SONIC.', flush=True)
        print('ACTION_TIMING: row_slack=300ms final_row_hold=1000ms '
              'transport_timeout=1000ms maximum_plan_age=2000ms', flush=True)
        while not stop.is_set() and (deadline is None or time.monotonic_ns() < deadline):
            now = time.monotonic_ns()
            command = console.poll()
            if command == 'stop':
                report['explicit_stop'] = True
                pump.stream.send_explicit_stop()
                pump.stop('explicit_operator_stop')
                break
            if command == 'done':
                break
            if pending is None and now >= next_probe:
                pending = worker.submit(refresh_clock)
                next_probe = now + 10 * SECOND_NS
            if pending is not None and pending.done() and (pump.future is None or pump.future.done()):
                try:
                    renewed = pending.result()
                except Exception as error:
                    report['clock_refresh_error'] = str(error)
                    print('Clock refresh unavailable: ' + str(error), flush=True)
                    next_probe = now + 10 * SECOND_NS
                else:
                    revoke_hands(hands)
                    pump.stop('clock_epoch_complete', close_sink=False)
                    save_epoch()
                    source.close()
                    clock, site_path, binding_path = renewed
                    session = uuid.uuid4().hex
                    epoch += 1
                    open_epoch()
                    print('CLOCK_RENEWED: new measured map, fresh observation history; hands require arm/enable.', flush=True)
                pending = None
            if now >= clock.local_end_ns - clock.uncertainty_ns:
                # Never use an expired mapping for either measurements or targets.
                revoke_hands(hands)
                if not pump.closed:
                    pump.stop('clock_unavailable', close_sink=False)
                stop.wait(0.02)
                continue
            source.poll()
            row = pump.step()
            now = time.monotonic_ns()
            if row is not None and not report.get('stream_announced'):
                report['stream_announced'] = True
                print('BODY_STREAM_PUBLISHING ' + sink.endpoint, flush=True)
            if hands:
                fresh_row = row or hands.last_row
                ready = (hand_body_ready(source, now) and fresh_row is not None and
                         0 <= now - fresh_row['now_ns'] < 100_000_000)
                if not ready:
                    revoke_hands(hands)
                else:
                    if row is not None:
                        hands.offer_row(row)
                    hands.tick()
                if command in ('arm', 'enable', 'hold', 'disarm'):
                    if command == 'disarm':
                        revoke_hands(hands)
                    elif ready:
                        accepted, detail = request_hand_mode(hands, source, command)
                        print('hand ' + command + ': ' + detail, flush=True)
                    else:
                        print('hand request refused: body must be enabled with a current Thor row.', flush=True)
            if pump.future is None and now >= next_request and not (pending is not None and pending.done()):
                try:
                    prepare = source.frozen_prepare(now)
                except history_not_ready_types(selection):
                    pass
                else:
                    pump.request_next(prepare)
                    next_request = now + 400_000_000
            if now - last_health >= SECOND_NS:
                last_health = now
                report.update(published_body_packets=sink.published_packets,
                              observation_ages=observation_ages(source, now))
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
            cleanup(save_epoch)
        if source:
            cleanup(source.close)
        if hands:
            cleanup(hands.close)
            report['hand_commands_sent'] = hands.sent_packets
        if sink:
            cleanup(sink.close)
            report['published_body_packets'] = sink.published_packets
        worker.shutdown(wait=False, cancel_futures=True)
        for sig, handler in handlers.items():
            signal.signal(sig, handler)
        save_json(output / 'report.json', report)
    return 0 if report['publisher_completed'] and not report.get('cleanup_errors') else 1
