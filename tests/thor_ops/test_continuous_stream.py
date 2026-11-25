from concurrent.futures import Future
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'src'))
from md_wla_thor.md_wla_stream_runtime import (
    InferencePump, attach_rtc_prefix, hand_plan_summary, plan_prefix_rows,
)
from md_wla_thor.md_wla_live_control import ClockMapping, MemorySink
from md_wla_thor.md_wla_plan_bridge import BridgeError
from md_wla_thor.md_wla_continuous_control import hand_body_ready, revoke_hands
from md_wla_thor.wla.wla_model_selection import REVO2_TAIL12_CONTRACT


class Selection:
    bundle_id = 'test-bundle'
    # The sender reads the chunk length and rate from the selected contract.
    contract = SimpleNamespace(request_schema='test.request', response_schema='test.response',
                               valid_steps=30, control_hz=30, control_period_ns=20_000_000,
                               codec='g1-revo2-native-action128-v1')
    def validate_receipt(self, value):
        assert value == {'bundle_id': self.bundle_id}


def test_hand_diagnostics_distinguish_a_missed_grasp_from_remaining_targets():
    rows = tuple((1.0,) * 6 if index < 10 else (0.1,) * 6 for index in range(30))
    plan = SimpleNamespace(left_radians=rows, right_radians=rows)
    report = hand_plan_summary(plan, 17)
    assert report['left']['all_max'] == [1.0] * 6
    assert report['left']['remaining_max'] == [0.1] * 6
    assert plan.left_radians is rows  # Diagnostics cannot alter the motor plan.


class Immediate:
    def submit(self, function, *args):
        future = Future()
        try:
            future.set_result(function(*args))
        except Exception as error:
            future.set_exception(error)
        return future

    def shutdown(self, **kwargs):
        pass


def request(anchor):
    def prepare(session, seq):
        return dict(schema='test.request', bundle_id='test-bundle', session_id=session,
                    request_id='request-' + str(seq), seq=seq, anchor_ns=anchor,
                    history_times_ns=[anchor - 300000000, anchor - 200000000, anchor - 100000000, anchor],
                    history_valid=[True] * 4, history_id='f' * 64, reset=seq == 0)
    return prepare


def response(req):
    return dict(schema='test.response', status='ok', bundle_id=req['bundle_id'],
                session_id=req['session_id'], plan_id=req['request_id'], history_id=req['history_id'],
                anchor_ns=req['anchor_ns'], valid_until_ns=req['anchor_ns'] + 1000000000,
                receipt={'bundle_id': req['bundle_id']}, motion=[[0.] * 64 for _ in range(30)],
                left_radians=[[0.] * 6 for _ in range(30)], right_radians=[[0.] * 6 for _ in range(30)])


def fixture(infer=response):
    sink = MemorySink()
    mapping = ClockMapping(1000000000, 121000000000, 0, 0, 'robot')
    pump = InferencePump('a' * 32, mapping, sink, selection=Selection(),
                         robot_boot_id='robot', infer=infer, executor=Immediate(), continuous=True)
    return pump, sink


def wire(packet):
    return json.loads(packet[8:1288].rstrip(b'\0'))['wla']


def test_gap_returns_no_token_then_recovers_without_stop_or_old_row_reissue():
    pump, sink = fixture()
    now = 2000000000
    pump.request_next(request(now))
    assert pump.step(now_ns=lambda: now) is None
    assert pump.step(now_ns=lambda: now + 1000000)['index'] == 0
    count = len(sink.packets)
    assert pump.step(now_ns=lambda: now + 2000000000) is None
    assert len(sink.packets) == count and not pump.closed
    now += 3000000000
    pump.request_next(request(now))
    pump.step(now_ns=lambda: now)
    assert pump.step(now_ns=lambda: now + 1000000) is not None
    assert all(not wire(packet)['stop'] for packet in sink.packets)
    pump.stop('duration_elapsed', now_ns=lambda: now + 10000000)
    assert all(not wire(packet)['stop'] for packet in sink.packets)


def test_no_stop_packet_can_be_emitted_on_the_protocol_v4_wire():
    """A stop-shaped packet would be decoded as motion, so it must not exist."""
    pump, sink = fixture()
    assert not hasattr(pump.stream, 'send_explicit_stop')
    pump.request_next(request(2000000000))
    pump.step(now_ns=lambda: 2000000000)
    pump.step(now_ns=lambda: 2001000000)
    count = len(sink.packets)
    pump.stop('operator_requested', now_ns=lambda: 2002000000)
    assert len(sink.packets) == count
    assert all(not wire(packet)['stop'] for packet in sink.packets)


def test_plan_rows_are_never_replayed_past_their_own_second():
    pump, sink = fixture()
    anchor = 2000000000
    pump.request_next(request(anchor))
    pump.step(now_ns=lambda: anchor)
    assert pump.step(now_ns=lambda: anchor + 700000000)['index'] == 21
    # Row 29 is the last legitimate row of this plan.
    assert pump.step(now_ns=lambda: anchor + 980000000)['index'] == 29
    count = len(sink.packets)
    # Past the plan's own one-second window nothing is published, and the
    # session stays open for the next plan instead of being torn down.
    assert pump.step(now_ns=lambda: anchor + 1350000000) is None
    assert pump.step(now_ns=lambda: anchor + 1980000000) is None
    assert len(sink.packets) == count and not pump.closed
    assert pump.session.expired_rows >= 1


@pytest.mark.parametrize('latency_ms, expected_gap_ms, first_row', [(300, 0, 9), (600, 200, 18)])
def test_coverage_reports_latency_gaps_without_retiming_plans(latency_ms, expected_gap_ms, first_row):
    pump, sink = fixture()
    anchor = 2_000_000_000
    latency = latency_ms * 1_000_000
    pump.request_next(request(anchor))
    pump.step(now_ns=lambda: anchor)
    assert pump.step(now_ns=lambda: anchor + latency)['index'] == first_row
    pump.request_next(request(anchor + latency))
    pump.step(now_ns=lambda: anchor + latency)
    pump.step(now_ns=lambda: anchor + 2 * latency)
    stats = pump.coverage_stats
    assert stats['responses'] == 2
    assert stats['response_age_ms_max'] == latency_ms
    assert stats['plan_gaps'] == int(expected_gap_ms > 0)
    assert stats['plan_gap_ms_total'] == expected_gap_ms
    assert stats['plan_gap_ms_max'] == expected_gap_ms
    assert stats['boundary_token_l2'] == 0
    event = [e for e in pump.events if e['event'] == 'response'][-1]
    assert event['previous_plan_gap_ms'] == expected_gap_ms
    assert event['first_row_index'] == first_row
    assert pump.session.active_plan.valid_until_ns == anchor + latency + 1_000_000_000


def test_ongoing_gap_is_reported_before_recovery_and_survives_stop():
    pump, sink = fixture()
    anchor = 2_000_000_000
    pump.request_next(request(anchor))
    pump.step(now_ns=lambda: anchor)
    pump.step(now_ns=lambda: anchor + 20_000_000)
    count = len(sink.packets)
    assert pump.step(now_ns=lambda: anchor + 1_200_000_000) is None
    coverage = pump.coverage()
    assert coverage['plan_gaps'] == 1
    assert coverage['ongoing_plan_gap_ms'] == coverage['plan_gap_ms_total'] == 200
    assert len(sink.packets) == count
    pump.stop('test_finished', now_ns=lambda: anchor + 1_200_000_000)
    assert pump.coverage() == coverage


def test_boundary_difference_uses_the_tokens_actually_sent():
    def infer(req):
        plan = response(req)
        plan['motion'] = [[req['seq'] * 100.0 + i] * 64 for i in range(30)]
        return plan
    pump, _ = fixture(infer)
    anchor = 2_000_000_000
    pump.request_next(request(anchor))
    pump.step(now_ns=lambda: anchor)
    pump.step(now_ns=lambda: anchor + 20_000_000)
    pump.step(now_ns=lambda: anchor + 220_000_000)  # Previous token = row 6.
    pump.request_next(request(anchor + 225_000_000))
    pump.step(now_ns=lambda: anchor + 225_000_000)
    assert pump.step(now_ns=lambda: anchor + 230_000_000) is None  # Before send grid.
    assert pump.coverage()['boundary_token_l2'] is None
    assert pump.coverage()['overlap_token_l2'] == (100 - 6) * 8
    assert pump.step(now_ns=lambda: anchor + 260_000_000)['index'] == 1
    assert pump.coverage()['boundary_token_l2'] == (101 - 6) * 8


@pytest.mark.parametrize('known_anchor', [False, True])
def test_wait_for_new_camera_anchor_without_aborting_or_repeating_inference(known_anchor):
    calls = []
    def infer(req):
        calls.append(req)
        return response(req)
    pump, _ = fixture(infer)
    anchor = 2_000_000_000
    pump.request_next(request(anchor))
    pump.step(now_ns=lambda: anchor)
    pump.step(now_ns=lambda: anchor + 100_000_000)
    prepare = request(anchor)
    if known_anchor:
        prepare.anchor_ns = anchor
        assert pump.request_next(prepare) is False
    else:
        pump.request_next(prepare)
        pump.step(now_ns=lambda: anchor + 120_000_000)
    assert len(calls) == 1 and not pump.closed and pump.future is None
    pump.request_next(request(anchor + 150_000_000))
    pump.step(now_ns=lambda: anchor + 150_000_000)
    pump.step(now_ns=lambda: anchor + 250_000_000)
    assert len(calls) == 2 and calls[-1]['seq'] == 1


def test_fresh_plan_replaces_an_exhausted_one_without_reviving_old_rows():
    pump, sink = fixture()
    anchor = 2000000000
    pump.request_next(request(anchor))
    pump.step(now_ns=lambda: anchor)
    pump.step(now_ns=lambda: anchor + 700000000)
    pump.request_next(request(anchor + 750000000))
    # The exhausted plan contributes nothing while the new response is still
    # being accepted; it is never extended to cover that gap.
    assert pump.step(now_ns=lambda: anchor + 1100000000) is None
    fresh = pump.step(now_ns=lambda: anchor + 1110000000)
    assert fresh['plan_id'] == 'request-1' and fresh['index'] == 10
    assert wire(sink.packets[-1])['anchor_ns'] == anchor + 750000000


def test_http_loss_retries_new_request_without_closing_body_stream():
    pump, sink = fixture(infer=lambda _: (_ for _ in ()).throw(TimeoutError('link lost')))
    pump.request_next(request(2000000000))
    pump.step(now_ns=lambda: 2000000000)
    assert pump.step(now_ns=lambda: 2001000000) is None
    assert not pump.closed and pump.future is None and pump.session.pending is None
    pump.infer = response
    pump.request_next(request(3000000000))
    pump.step(now_ns=lambda: 3000000000)
    assert pump.step(now_ns=lambda: 3001000000) is not None


@pytest.mark.parametrize('failure', ['timeout', 'warming_up', 'unchanged_observation'])
def test_retryable_inference_outcome_does_not_skip_a_valid_body_tick(failure):
    pump, _ = fixture()
    anchor = 2_000_000_000
    pump.request_next(request(anchor))
    pump.step(now_ns=lambda: anchor)
    pump.step(now_ns=lambda: anchor + 20_000_000)
    if failure == 'unchanged_observation':
        pump.request_next(request(anchor))
        due = anchor + 40_000_000
    else:
        if failure == 'timeout':
            pump.infer = lambda _: (_ for _ in ()).throw(TimeoutError('link lost'))
        else:
            pump.infer = lambda _: {'status': 'warming_up', 'reason': 'history'}
        pump.request_next(request(anchor + 40_000_000))
        pump.step(now_ns=lambda: anchor + 40_000_000)
        due = anchor + 60_000_000
    row = pump.step(now_ns=lambda: due)
    assert row is not None and row['plan_id'] == 'request-0'
    assert not pump.closed and pump.session.pending is None
    assert pump.session.active_plan.valid_until_ns == anchor + 1_000_000_000


def test_overdue_worker_is_not_replaced_until_it_finishes():
    class DeferredInfer(Immediate):
        pending = None
        calls = 0
        def submit(self, function, *args):
            if args[0] == 'infer':
                assert self.pending is None
                self.calls += 1
                self.pending = Future()
                self.result = lambda: function(*args)
                return self.pending
            return super().submit(function, *args)

    from md_wla_thor.md_wla_plan_bridge import BridgeError
    pump, sink = fixture()
    worker = DeferredInfer()
    pump.executor = worker
    anchor = 2_000_000_000
    pump.request_next(request(anchor))
    pump.step(now_ns=lambda: anchor)
    assert pump.step(now_ns=lambda: anchor + 1_100_000_000) is None
    with pytest.raises(BridgeError, match='only one'):
        pump.request_next(request(anchor + 1_100_000_000))
    assert worker.calls == 1 and sink.packets == []
    worker.pending.set_result(worker.result())
    worker.pending = None
    assert pump.step(now_ns=lambda: anchor + 1_200_000_000) is None
    assert pump.late_responses == 1 and pump.session.pending is None
    pump.executor = Immediate()
    pump.request_next(request(anchor + 1_200_000_000))
    pump.step(now_ns=lambda: anchor + 1_200_000_000)
    fresh = pump.step(now_ns=lambda: anchor + 1_220_000_000)
    assert fresh['plan_id'] == 'request-1'
    assert len(sink.packets) == 1


def test_late_input_encoding_does_not_fault_continuous_session():
    pump, sink = fixture()
    pump.request_next(request(2000000000))
    assert pump.step(now_ns=lambda: 4000000000) is None
    assert not pump.closed and pump.future is None


def test_model_warming_up_is_retried_instead_of_faulting_the_session():
    """The first requests after a restart have no history yet; that is not an error."""
    pump, _sink = fixture(infer=lambda _req: {'status': 'warming_up', 'reason': 'history'})
    pump.request_next(request(2000000000))
    pump.step(now_ns=lambda: 2000000000)
    assert pump.step(now_ns=lambda: 2001000000) is None
    assert not pump.closed
    assert pump.future is None and pump.session.pending is None
    assert pump.warming_up_responses == 1
    assert pump.events[-1]['event'] == 'model_warming_up'
    # Once history exists the next attempt is accepted normally.
    pump.infer = response
    pump.request_next(request(3000000000))
    pump.step(now_ns=lambda: 3000000000)
    assert pump.step(now_ns=lambda: 3001000000) is not None


def test_a_rejected_response_reports_the_reason_instead_of_a_missing_key():
    pump, _sink = fixture(infer=lambda _req: {'status': 'rejected', 'reason': 'bad history_id'})
    pump.request_next(request(2000000000))
    pump.step(now_ns=lambda: 2000000000)
    with pytest.raises(Exception) as raised:
        pump.step(now_ns=lambda: 2001000000)
    message = str(raised.value)
    assert 'rejected' in message and 'bad history_id' in message
    assert 'valid_until_ns' not in message


def test_hand_permission_expires_and_revoke_drops_cached_targets():
    source = SimpleNamespace(sensors=SimpleNamespace(body_status=(dict(state='enabled', estop=False, fault=''), 100)))
    assert hand_body_ready(source, 110)
    assert not hand_body_ready(source, 200000101)
    modes = []
    hands = SimpleNamespace(mode='enable', last_row={'target': 1}, is_alive=lambda: True,
                            request_mode=lambda mode: modes.append(mode))
    revoke_hands(hands)
    assert modes == ['disarm'] and hands.mode is None and hands.last_row is None


@pytest.mark.parametrize('enable_hands', [False, True])
def test_full_publisher_runs_past_120_seconds_and_renews_without_stop(monkeypatch, tmp_path, enable_hands):
    from md_wla_thor import md_wla_continuous_control as live
    from md_wla_thor import md_wla_viewer
    from md_wla_thor.md_wla_observations import accepted_hand_sessions
    clock_ns = [2_000_000_000]
    def now():
        clock_ns[0] += 1_000_000
        return clock_ns[0]
    class Event:
        def is_set(self): return False
        def set(self): pass
        def wait(self, seconds): clock_ns[0] += 20_000_000
    sources = []
    class Source:
        def __init__(self, *args, **kwargs):
            self.ready_at = clock_ns[0] + (2_000_000_000 if sources else 0)
            self.sensors = SimpleNamespace(accepted_hand_sessions=accepted_hand_sessions(
                {'hand_session_id': 'bound-session'}, kwargs['hand_command_session']))
            sources.append(self)
        def poll(self): pass
        def frozen_prepare(self, stamp):
            if stamp < self.ready_at:
                raise LookupError('warming observation history')
            return request(stamp)
        def close(self): pass
    class Console:
        def __init__(self, **kwargs): pass
        def poll(self): return None
    class Sink(MemorySink):
        endpoint = 'tcp://127.0.0.1:5556'
        def __init__(self, *args, **kwargs): super().__init__()
        @property
        def published_packets(self): return len(self.packets)
    sink = Sink()
    modes = []
    class Hands:
        def __init__(self, endpoint, *, session_id, **kwargs):
            self.session_id = session_id
            self.mode = None
            self.last_row = None
            self.sent_packets = 0
            self.sent_by_mode = {}
            self.dropped_packets = 0
            self.target_source = None
            self.held_targets = None
        def start(self): return self
        def is_alive(self): return True
        def request_mode(self, mode):
            modes.append((self.session_id, mode))
            self.mode = mode
        def offer_row(self, row, **kwargs): self.last_row = row
        def set_measured_hold_target(self, targets, **kwargs): pass
        def tick(self, **kwargs): return None
        def close(self): pass
    monkeypatch.setattr(live, 'Revo2HandCommandSender', Hands)
    monkeypatch.setattr(live, 'ZmqBodySink', lambda *a, **k: sink)
    monkeypatch.setattr(live, 'ShadowSource', Source)
    monkeypatch.setattr(live, 'ConsoleCommands', Console)
    monkeypatch.setattr(live, 'ThreadPoolExecutor', lambda **k: Immediate())
    monkeypatch.setattr(live, 'threading', SimpleNamespace(Event=Event))
    monkeypatch.setattr(live.time, 'monotonic_ns', now)
    monkeypatch.setattr(live, 'validate_transport', lambda a: True)
    monkeypatch.setattr(live, 'history_not_ready_types', lambda s: (LookupError,))
    monkeypatch.setattr(live, 'http_call', lambda route: {'bundle_id': 'test-bundle'})
    mapping = ClockMapping(1_000_000_000, 121_000_000_000, 0, 0, 'robot')
    monkeypatch.setattr(live, 'load_clock', lambda *a, **k: mapping)
    # InferencePump's default clock call is captured at import time; pass the
    # deterministic clock through its real step for this no-network integration.
    pumps = []
    class Pump(InferencePump):
        def __init__(self, *a, **k):
            super().__init__(*a, **k, infer=response, executor=Immediate())
            pumps.append(self)
        def step(self): return super().step(now_ns=now)
    monkeypatch.setattr(live, 'InferencePump', Pump)
    viewer_samples = []
    class Viewer:
        def __init__(self, *a, **k):
            self.url, self.bind = 'read-only-test', '127.0.0.1'
            self.store = md_wla_viewer.ViewerStore()
            self.store.update(body_q=[0.1] * 29, body_sample_ns=123,
                              operator_paused=True, ages={'body_ms': 0})
        def start(self): pass
        def close(self): pass
    monkeypatch.setattr(md_wla_viewer, 'ViewerServer', Viewer)
    monkeypatch.setattr(live, 'publish_viewer_sample',
                        lambda v, s, h, r, stamp, *a, **k: viewer_samples.append((stamp, r)))
    import hashlib
    artifact = tmp_path / 'artifact.json'
    artifact.write_text('{}')
    digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
    args = SimpleNamespace(permit_body_actuation=True, permit_hand_actuation=enable_hands,
        hand_command_endpoint='tcp://127.0.0.1:5560',
        duration_s=140, site=artifact, site_sha256=digest,
        observation_binding=artifact, observation_binding_sha256=digest,
        clock_map=artifact, clock_evidence=artifact, robot_boot_id='robot',
        observation_lease_ms=500, hand_state_hold_ms=0,
        body_bind=Sink.endpoint, output=tmp_path/'output', viewer=enable_hands, viewer_port=19077)
    renewals = []
    def refresh():
        start = now()
        renewals.append(start)
        return ClockMapping(start, start + 120_000_000_000, 0, 0, 'robot'), artifact, artifact
    assert live.run(args, selection=Selection(), refresh_clock=refresh) == 0
    report = json.loads((args.output/'report.json').read_text())
    assert report['clock_epochs'] >= 3 and len(renewals) >= 2
    assert len(sink.packets) > 100
    assert all(not wire(packet)['stop'] for packet in sink.packets)
    assert report['discarded_expired_rows'] >= 0
    packets = [wire(packet) for packet in sink.packets]
    assert max(b['sent_ns'] - a['sent_ns'] for a, b in zip(packets, packets[1:])) < 100_000_000
    assert all(b['plan_seq'] >= a['plan_seq'] for a, b in zip(packets, packets[1:]))
    assert report['clock_warmup_ms'] >= 2000
    # Fast inference is no longer throttled to a fixed 400 ms period.
    requests = list(pumps[0].requests)
    assert max(b['anchor_ns'] - a['anchor_ns'] for a, b in zip(requests, requests[1:])) < 200_000_000
    assert report['plan_coverage']['plan_gaps'] == 0
    if enable_hands:
        history = json.loads((args.output/'viewer_history.json').read_text())
        assert history['schema'] == 'md_wla.viewer_history.v1'
        assert history['rows'][0]['q_t'] == 123
        assert history['rows'][0]['operator_paused'] is True
        assert 100 < len(viewer_samples) < len(sink.packets)
        assert min(b[0] - a[0] for a, b in zip(viewer_samples, viewer_samples[1:])) >= 50_000_000
        assert all(row is not None for _, row in viewer_samples[2:])
    else:
        assert viewer_samples == []
    if enable_hands:
        # Clock renewal does not rotate the hand session. Normal cleanup sends
        # one explicit stop instead of silently abandoning cached hand targets.
        assert len(modes) == 1 and modes[0][1] == 'stop'
        assert len({session for session, mode in modes}) == 1
        for source in sources:
            assert isinstance(source.sensors.accepted_hand_sessions, frozenset)
            # 'none' plus the bound hand session plus this run's one session,
            # which is reused across every epoch.
            assert len(source.sensors.accepted_hand_sessions) == 3
        assert len({frozenset(source.sensors.accepted_hand_sessions) for source in sources}) == 1


def test_clock_renewal_preserves_an_emitted_plans_original_mapping():
    pump, sink = fixture()
    anchor = 2_000_000_000
    pump.request_next(request(anchor))
    pump.step(now_ns=lambda: anchor)
    pump.step(now_ns=lambda: anchor + 20_000_000)
    before = wire(sink.packets[-1])
    pump.stream.renew_clock(ClockMapping(anchor + 30_000_000, 122_030_000_000,
                                        7_000_000, 1_000_000, 'robot'))
    pump.step(now_ns=lambda: anchor + 40_000_000)
    after = wire(sink.packets[-1])
    for key in ('anchor_ns', 'expires_ns', 'uncertainty_ns', 'clock_valid_until_ns'):
        assert before[key] == after[key]
    pump.request_next(request(anchor + 100_000_000))
    pump.step(now_ns=lambda: anchor + 100_000_000)
    pump.step(now_ns=lambda: anchor + 120_000_000)
    assert wire(sink.packets[-1])['anchor_ns'] == anchor + 107_000_000


def test_robot_pause_holds_hands_until_fresh_resume_and_respects_disarm():
    from md_wla_thor.md_wla_continuous_control import BodyPauseHands
    gate = BodyPauseHands()
    source = SimpleNamespace(sensors=SimpleNamespace(body_operator_paused=(True, 100)))
    class Hands:
        mode = 'enable'
        def request_mode(self, mode): self.mode = mode
        def can_enable(self, now): return True
    hands = Hands()
    assert gate.update(source, hands, 101)
    assert hands.mode == 'hold'
    source.sensors.body_operator_paused = (False, 0)  # Stale cannot release hold.
    assert gate.update(source, hands, 600_000_000)
    source.sensors.body_operator_paused = (False, 600_000_000)
    assert not gate.update(source, hands, 600_000_001)
    gate.resume(hands, True, 600_000_001)
    assert hands.mode == 'enable'
    source.sensors.body_operator_paused = (True, 600_000_002)
    gate.update(source, hands, 600_000_003, 'disarm')
    hands.request_mode('disarm')
    source.sensors.body_operator_paused = (False, 600_000_004)
    gate.update(source, hands, 600_000_005)
    gate.resume(hands, True, 600_000_005)
    assert hands.mode == 'disarm'
    assert gate.auto_enable_blocked  # Resume cannot undo an explicit disarm.
    gate.update(source, hands, 600_000_006, 'arm')
    assert not gate.auto_enable_blocked


def test_measured_hand_targets_reads_the_pinned_mapping_contract():
    """The feedback contract exposes hands as MappingProxyType, not a dict.

    An isinstance(dict) check silently returned None for every real packet, so
    --enable-at-measured-hold always fell back to demanding a plan row.
    """
    from types import MappingProxyType
    from md_wla_thor.md_wla_continuous_control import measured_hand_targets

    class Hand:
        position_norm = (0.1, 0.2, 0.3, 0.4, 0.5, 0.6)

    class Packet:
        hands = MappingProxyType({'left': Hand(), 'right': Hand()})

    class Sensors:
        hands = [(1, Packet(), (1, 1))]

    class Source:
        sensors = Sensors()

    assert not isinstance(Packet.hands, dict)  # the shape that broke the old code
    assert measured_hand_targets(Source()) == {
        'left': [0.1, 0.2, 0.3, 0.4, 0.5, 0.6],
        'right': [0.1, 0.2, 0.3, 0.4, 0.5, 0.6],
    }


def test_measured_hand_targets_fails_closed_on_unusable_feedback():
    from md_wla_thor.md_wla_continuous_control import measured_hand_targets

    class Short:
        position_norm = (0.1, 0.2)
    class NonNumeric:
        position_norm = ('a', 'b', 'c', 'd', 'e', 'f')
    class Good:
        position_norm = (0.1, 0.2, 0.3, 0.4, 0.5, 0.6)

    def source_with(hands, samples=True):
        class Packet:
            pass
        Packet.hands = hands
        class Sensors:
            pass
        Sensors.hands = [(1, Packet, (1, 1))] if samples else []
        class Source:
            pass
        Source.sensors = Sensors
        return Source

    import collections
    assert measured_hand_targets(source_with({'left': Short(), 'right': Good()})) is None
    assert measured_hand_targets(source_with({'left': NonNumeric(), 'right': Good()})) is None
    assert measured_hand_targets(source_with({'left': Good()})) is None
    assert measured_hand_targets(source_with({}, samples=False)) is None
    plain = collections.OrderedDict([('left', Good()), ('right', Good())])
    assert measured_hand_targets(source_with(plain)) == {
        'left': [0.1, 0.2, 0.3, 0.4, 0.5, 0.6],
        'right': [0.1, 0.2, 0.3, 0.4, 0.5, 0.6],
    }


def test_can_enable_matches_request_mode_preconditions():
    """A compatibility enable probe must match request-mode preconditions."""
    revo2 = pytest.importorskip('md_wla_thor.md_wla_revo2_live')
    sender = revo2.Revo2HandCommandSender(
        revo2.COMMAND_ENDPOINT, session_id='a' * 32,
        permit_actuation=True, zmq_module=_FakeZMQ(), validator=lambda packet: packet)
    sender.start()
    try:
        assert sender.can_enable(1_000) is False      # no row, no measured hold
    finally:
        sender.close()


class _FakeZMQ:
    class Again(Exception):
        pass

    XPUB = LINGER = SNDHWM = RCVHWM = SNDTIMEO = XPUB_NODROP = DONTWAIT = 'opt'

    class _Socket:
        def setsockopt(self, *a, **k): pass
        def bind(self, *a, **k): pass
        def recv(self, *a, **k): raise _FakeZMQ.Again
        def send(self, *a, **k): pass
        def close(self, *a, **k): pass

    def Context(self): return self
    def socket(self, kind): return self._Socket()
    def term(self): pass


def test_compatibility_enable_without_a_target_fails_closed():
    """An explicit compatibility enable cannot synthesize a target during a gap."""
    revo2 = pytest.importorskip('md_wla_thor.md_wla_revo2_live')
    sender = revo2.Revo2HandCommandSender(
        revo2.COMMAND_ENDPOINT, session_id='a' * 32,
        permit_actuation=True, zmq_module=_FakeZMQ(), validator=lambda packet: packet)
    sender.start()
    try:
        assert sender.request_mode('arm', now_ns=lambda: 0) is not None
        sender.mode = 'arm'
        # No row offered and no measured hold: can_enable is False, and calling
        # request_mode anyway is what must be avoided by the caller.
        assert sender.can_enable(1_000) is False
        with pytest.raises(revo2.BridgeError):
            sender.request_mode('enable', now_ns=lambda: 1_000)
    finally:
        sender.close()


def test_fresh_rows_are_not_gated_by_body_or_agent_handshake():
    import inspect
    from md_wla_thor import md_wla_continuous_control as live
    source = inspect.getsource(live.run)
    hand_block = source.split('if hands:', 1)[1].split('if pump.future is None', 1)[0]
    assert 'hands.offer_row(row)' in hand_block
    assert 'hand_body_ready' not in hand_block
    assert "request_mode('arm')" not in hand_block
    assert 'auto_hand_sequence' not in hand_block


def test_rtc_prefix_adapts_real_tail12_selection_contract():
    """Exercise the actual bridge encoder, not a duplicate of its slot mapping."""
    pytest.importorskip('md_wla.deploy.revo2.contract')
    plan = SimpleNamespace(
        binding=SimpleNamespace(anchor_ns=0),
        motion=[[float(row)] * 64 for row in range(50)],
        left_radians=[[0.25] * 6 for _ in range(50)],
        right_radians=[[0.75] * 6 for _ in range(50)],
    )
    request = {'anchor_ns': 333_000_000}

    result = attach_rtc_prefix(
        request, plan, (6, 18), contract=REVO2_TAIL12_CONTRACT,
    )

    assert result is request
    assert result['rtc_prefix_length'] == 10
    assert len(result['rtc_prefix_actions']) == 1
    wire = result['rtc_prefix_actions'][0]
    assert len(wire) == 50 and all(len(row) == 128 for row in wire)
    assert wire[0][:64] == [17.0] * 64
    assert wire[0][107:113] == [-0.5] * 6
    assert wire[0][113:119] == [0.5] * 6
    assert wire[10] == [0.0] * 128
    assert all(value == 0.0 for row in wire[10:] for value in row)
    assert wire[0][65:71] == [0.0] * 6
    assert wire[0][72:78] == [0.0] * 6


@pytest.mark.parametrize('tail12', [False, True])
def test_rtc_prefix_real_bundle_contract(tail12):
    bridge = pytest.importorskip('md_wla.deploy.revo2.contract')
    contract = bridge.BundleContract(
        bundle_id='test-bundle', _assets_json='{}',
        valid_steps=50 if tail12 else 30, native_hz=50 if tail12 else 30,
        codec_name=bridge.TAIL12_CODEC if tail12 else bridge.CODEC,
    )
    plan = SimpleNamespace(
        binding=SimpleNamespace(anchor_ns=0),
        motion=[[0.25] * 64 for _ in range(30)],
        left_radians=[[0.25] * 6 for _ in range(30)],
        right_radians=[[0.75] * 6 for _ in range(30)],
    )
    result = attach_rtc_prefix({'anchor_ns': 0}, plan, (6, 18), contract=contract)
    wire = result['rtc_prefix_actions'][0]
    left, right = (107, 113) if tail12 else (65, 72)
    assert wire[0][:64] == [0.25] * 64
    assert wire[0][left:left + 6] == [-0.5] * 6
    assert wire[0][right:right + 6] == [0.5] * 6
    assert all(value == 0.0 for row in wire[10:] for value in row)


def test_second_rtc_request_uses_real_tail12_encoder(monkeypatch):
    pytest.importorskip('md_wla.deploy.revo2.contract')
    from md_wla_thor import md_wla_stream_runtime as runtime

    # Bundle policy loading and HTTP are outside this in-memory regression;
    # the real pump, selection contract and RTC encoder remain in use.
    monkeypatch.setattr(runtime, 'rtc_prefix_limit', lambda selection: (6, 18))
    selection = Selection()
    selection.contract = REVO2_TAIL12_CONTRACT
    sent = []

    def prepare(anchor):
        def build(session, seq):
            value = request(anchor)(session, seq)
            value['schema'] = selection.contract.request_schema
            return value
        return build

    def infer(req):
        sent.append(req)
        value = response(req)
        value.update(
            schema=selection.contract.response_schema,
            motion=[[float(row)] * 64 for row in range(50)],
            left_radians=[[0.25] * 6 for _ in range(50)],
            right_radians=[[0.75] * 6 for _ in range(50)],
        )
        return value

    anchor = 2_000_000_000
    mapping = ClockMapping(1_000_000_000, 121_000_000_000, 0, 0, 'robot')
    pump = InferencePump(
        'a' * 32, mapping, MemorySink(), selection=selection,
        robot_boot_id='robot', infer=infer, executor=Immediate(),
        continuous=True, rtc=True,
    )
    try:
        pump.request_next(prepare(anchor))
        pump.step(now_ns=lambda: anchor)
        pump.step(now_ns=lambda: anchor + 1_000_000)
        assert 'rtc_prefix_actions' not in sent[0]
        assert pump.session.active_plan is not None

        next_anchor = anchor + 333_000_000
        pump.request_next(prepare(next_anchor))
        pump.step(now_ns=lambda: next_anchor)
        pump.step(now_ns=lambda: next_anchor + 1_000_000)
        assert len(sent) == 2
        assert sent[1]['rtc_prefix_length'] == 10
        wire = sent[1]['rtc_prefix_actions'][0]
        assert len(wire) == 50 and all(len(row) == 128 for row in wire)
        assert wire[0][:64] == [17.0] * 64
        assert wire[0][107:113] == [-0.5] * 6
        assert wire[0][113:119] == [0.5] * 6
        assert all(value == 0.0 for row in wire[10:] for value in row)
        assert pump.session.active_plan.binding.anchor_ns == next_anchor
    finally:
        pump.stop('test_finished', now_ns=lambda: anchor + 400_000_000)


def test_rtc_prefix_preserves_bundle_style_contract(monkeypatch):
    bundle_contract = SimpleNamespace(codec_name='g1-revo2-native-action128-v1')
    captured = []

    def encode(motion, left, right, *, length, contract):
        captured.append(contract)
        return [[0.0] * 128 for _ in range(50)]

    monkeypatch.setitem(
        sys.modules, 'md_wla.deploy.revo2.contract',
        SimpleNamespace(encode_rtc_prefix=encode),
    )
    plan = SimpleNamespace(
        binding=SimpleNamespace(anchor_ns=0),
        motion=[[0.0] * 64 for _ in range(30)],
        left_radians=[[0.0] * 6 for _ in range(30)],
        right_radians=[[0.0] * 6 for _ in range(30)],
    )

    attach_rtc_prefix({'anchor_ns': 333_000_000}, plan, (6, 18),
                      contract=bundle_contract)

    assert captured == [bundle_contract]


def test_rtc_prefix_rejects_contract_without_codec(monkeypatch):
    monkeypatch.setitem(
        sys.modules, 'md_wla.deploy.revo2.contract',
        SimpleNamespace(encode_rtc_prefix=lambda *args, **kwargs: None),
    )
    plan = SimpleNamespace(
        binding=SimpleNamespace(anchor_ns=0),
        motion=[[0.0] * 64 for _ in range(30)],
        left_radians=[[0.0] * 6 for _ in range(30)],
        right_radians=[[0.0] * 6 for _ in range(30)],
    )

    with pytest.raises(BridgeError, match='RTC contract does not declare a codec'):
        attach_rtc_prefix({'anchor_ns': 333_000_000}, plan, (6, 18),
                          contract=SimpleNamespace())


def test_rtc_prefix_stays_inside_the_trained_row_range():
    """A prefix is only sent when training sampled that exact length."""
    from md_wla_thor.md_wla_stream_runtime import SECOND_NS
    plan = SimpleNamespace(binding=SimpleNamespace(anchor_ns=0))

    def at(ms):
        return plan_prefix_rows(plan, int(ms * 1_000_000), (6, 18))

    assert at(0) == (0, 10)          # fresh plan: commit the deployment's 10 rows
    assert at(333) == (10, 10)       # 3 Hz replan: next chunk starts at row 10
    assert at(800) == (24, 6)        # only six rows of the old chunk still unforced
    assert at(834) is None           # fewer than the trained minimum: send no prefix
    assert plan_prefix_rows(None, 0, (6, 18)) is None
    assert plan_prefix_rows(plan, 0, None) is None
    assert SECOND_NS == 1_000_000_000
