from concurrent.futures import Future
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))
from md_wla_stream_runtime import InferencePump
from md_wla_live_control import ClockMapping, MemorySink
from md_wla_continuous_control import hand_body_ready, revoke_hands


class Selection:
    bundle_id = 'test-bundle'
    contract = SimpleNamespace(request_schema='test.request', response_schema='test.response')
    def validate_receipt(self, value):
        assert value == {'bundle_id': self.bundle_id}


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


def test_late_input_encoding_does_not_fault_continuous_session():
    pump, sink = fixture()
    pump.request_next(request(2000000000))
    assert pump.step(now_ns=lambda: 4000000000) is None
    assert not pump.closed and pump.future is None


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
    import md_wla_continuous_control as live
    from md_wla_observations import accepted_hand_sessions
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
            self.sensors = SimpleNamespace(accepted_hand_sessions=accepted_hand_sessions(
                {'hand_session_id': 'bound-session'}, kwargs['hand_command_session']))
            sources.append(self)
        def poll(self): pass
        def frozen_prepare(self, stamp): return request(stamp)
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
    monkeypatch.setattr(live.threading, 'Event', Event)
    monkeypatch.setattr(live.time, 'monotonic_ns', now)
    monkeypatch.setattr(live, 'validate_transport', lambda a: True)
    monkeypatch.setattr(live, 'history_not_ready_types', lambda s: (LookupError,))
    monkeypatch.setattr(live, 'http_call', lambda route: {'bundle_id': 'test-bundle'})
    mapping = ClockMapping(1_000_000_000, 121_000_000_000, 0, 0, 'robot')
    monkeypatch.setattr(live, 'load_clock', lambda *a, **k: mapping)
    # InferencePump's default clock call is captured at import time; pass the
    # deterministic clock through its real step for this no-network integration.
    class Pump(InferencePump):
        def __init__(self, *a, **k):
            super().__init__(*a, **k, infer=response, executor=Immediate())
        def step(self): return super().step(now_ns=now)
    monkeypatch.setattr(live, 'InferencePump', Pump)
    import hashlib
    artifact = tmp_path / 'artifact.json'
    artifact.write_text('{}')
    digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
    args = SimpleNamespace(permit_body_actuation=True, permit_hand_actuation=enable_hands,
        hand_command_endpoint='tcp://127.0.0.1:5560', hand_controller_id='test-hands',
        duration_s=140, site=artifact, site_sha256=digest,
        observation_binding=artifact, observation_binding_sha256=digest,
        clock_map=artifact, clock_evidence=artifact, robot_boot_id='robot',
        observation_lease_ms=500, hand_state_hold_ms=0,
        body_bind=Sink.endpoint, output=tmp_path/'output')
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
    if enable_hands:
        # A clock renewal only re-pairs observations. It must not rotate the
        # session and must not disarm the hands: the body ignores both fields on
        # this wire, so a renewal is not a stop.
        assert modes == []
        for source in sources:
            assert isinstance(source.sensors.accepted_hand_sessions, frozenset)
            # 'none' plus the bound hand session plus this run's one session,
            # which is reused across every epoch.
            assert len(source.sensors.accepted_hand_sessions) == 3
        assert len({frozenset(source.sensors.accepted_hand_sessions) for source in sources}) == 1


def test_measured_hand_targets_reads_the_pinned_mapping_contract():
    """The feedback contract exposes hands as MappingProxyType, not a dict.

    An isinstance(dict) check silently returned None for every real packet, so
    --enable-at-measured-hold always fell back to demanding a plan row.
    """
    from types import MappingProxyType
    from md_wla_continuous_control import measured_hand_targets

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
    from md_wla_continuous_control import measured_hand_targets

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
    """Auto-start must be able to ask before raising."""
    revo2 = pytest.importorskip('md_wla_revo2_live')
    sender = revo2.Revo2HandCommandSender(
        revo2.COMMAND_ENDPOINT, controller_id='c' * 8, session_id='a' * 32,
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


def test_auto_hand_sequence_survives_a_token_gap_without_aborting():
    """An enable with no live target must be skipped, never raised.

    request_mode('enable') raises when it has nothing legitimate to send. During
    an ordinary token gap that used to abort the whole transmitter.
    """
    revo2 = pytest.importorskip('md_wla_revo2_live')
    sender = revo2.Revo2HandCommandSender(
        revo2.COMMAND_ENDPOINT, controller_id='c' * 8, session_id='a' * 32,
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


def test_arm_is_resent_while_the_agent_still_reports_disarm():
    """A rejected first arm must not deadlock the sequence.

    The old logic required hands.mode == 'arm' AND reported == 'arm'; a rejected
    arm left mode='arm' with reported='disarm', matching neither branch.
    """
    import inspect
    import md_wla_continuous_control as live
    source = inspect.getsource(live.run)
    block = source.split("getattr(args, 'auto_hand_sequence'", 1)[1].split(
        'if pump.future is None', 1)[0]
    assert "hands.mode in (None, 'arm') and reported == 'disarm'" in block
    assert 'hands.can_enable(now)' in block
    assert 'AUTO_HAND_RETRY_NS' in block
    # The raising call must sit behind the guard.
    assert block.index('hands.can_enable(now)') < block.index("request_mode('enable')")
