"""Dataset replay must refuse ambiguity, avoid transport and stay time-honest.

These tests use a synthetic replay package: no dataset, no video decoder, no
model service, no socket. Encoders/frame readers are injected so the timing,
validation and gating logic is what is actually exercised.
"""
import json
import socket
import sys
import time
import types
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts'))

import md_wla_dataset_replay as replay  # noqa: E402
import md_wla_dataset_source as source  # noqa: E402
from md_wla_live_control import PACKET_BYTES, TOPIC, ClockMapping, MemorySink, encode_v4_packet  # noqa: E402

SECOND = 1_000_000_000
START_NS = 1_000_000_000_000


class FakeClock:
    """Deterministic monotonic clock; sleeping advances it and yields briefly."""

    def __init__(self, start=START_NS):
        self.value = start

    def now(self):
        return self.value

    def sleep(self, seconds):
        self.value += max(1, int(round(seconds * SECOND)))
        time.sleep(0.0002)


def _anchor(index, grid_ns, *, view_index=None, history=(0, 1, 2, 3)):
    return {
        'view_index': index if view_index is None else view_index,
        'grid_ns': grid_ns,
        'history_times_ns': [grid_ns + offset for offset in source.HISTORY_OFFSETS_NS],
        'history_view_indices': list(history),
        'history_video_indices': list(history),
        'history_state': [[0.01 * value] * 41 for value in history],
        'motion_token': [[0.0] * 64 for _ in range(30)],
        'left_revo2': [[0.2] * 6 for _ in range(30)],
        'right_revo2': [[0.8] * 6 for _ in range(30)],
        'action_valid': [1] * 30,
        'channel_valid': [[1] * 12 for _ in range(30)],
    }


def plan_document(*, rows=35, period_ns=20_000_000, anchor_times=(0.0, 0.5),
                  token_valid=None):
    times = START_NS + np.arange(rows, dtype=np.int64) * period_ns
    document = {
        'schema': source.PLAN_SCHEMA,
        'dataset': {'raw_root': '/dataset/raw', 'view_root': '/dataset/view',
                    'view_manifest_hash': 'c' * 64, 'dataset_id': 'g1_revo2_native_v1',
                    'raw_episode_index': 0, 'view_episode_index': 0,
                    'source_episode_id': 'source-episode', 'capture_session_id': 'session',
                    'task': 'Pick up the white block and place it on the blue plate.',
                    'raw_fps': 50, 'view_fps': 30,
                    'window_start_ns': int(times[0]),
                    'window_end_ns': int(times[-1]) + 1},
        'provenance': {'sonic_commit': '8c779b2dc57b782e6bf17d3466c71656f3b012ca',
                       'revo2_commit': 'e06eb61e6cbd792e0e6b841d3a97ccb99175515e',
                       'decoder_sha256': None, 'decoder_status': 'unresolved'},
        'video': {'path': 'episode.mp4', 'sha256': None, 'fps': 30},
        'ground_truth': {
            'times_ns': [int(value) for value in times],
            'video_frame_index': [int(index // 2) for index in range(rows)],
            'motion_token': [[0.0] * 64 for _ in range(rows)],
            'left_revo2': [[0.25] * 6 for _ in range(rows)],
            'right_revo2': [[0.75] * 6 for _ in range(rows)],
            'channel_valid': [[1] * 12 for _ in range(rows)],
            'token_valid': token_valid if token_valid is not None else [1] * rows,
            'measured_state': [[0.0] * 41 for _ in range(rows)],
        },
        'anchors': [_anchor(index, int(times[0]) + int(round(offset * SECOND)))
                    for index, offset in enumerate(anchor_times)],
    }
    return document


def write_package(tmp_path, document, *, name='package'):
    directory = tmp_path / name
    directory.mkdir()
    (directory / 'plan.json').write_text(json.dumps(document) + '\n')
    (directory / 'episode.mp4').write_bytes(b'not-a-real-video')
    return directory


def load_plan(tmp_path, **overrides):
    return source.load_replay_plan(write_package(tmp_path, plan_document(**overrides)))


def test_plan_rejects_malformed_ground_truth(tmp_path):
    document = plan_document()
    document['ground_truth']['motion_token'] = [[0.0] * 63 for _ in range(35)]
    with pytest.raises(source.ReplayError):
        source.load_replay_plan(write_package(tmp_path, document))


@pytest.mark.parametrize('value', [1.5, -1.5, float('nan')])
def test_plan_rejects_tokens_outside_the_fsq_range(tmp_path, value):
    document = plan_document()
    document['anchors'][0]['motion_token'][0][0] = value
    with pytest.raises(source.ReplayError):
        source.load_replay_plan(write_package(tmp_path, document))


def test_plan_rejects_history_that_does_not_end_at_the_anchor(tmp_path):
    document = plan_document()
    document['anchors'][0]['history_times_ns'] = [
        value - 1 for value in document['anchors'][0]['history_times_ns']]
    with pytest.raises(source.ReplayError):
        source.load_replay_plan(write_package(tmp_path, document))


def test_plan_rejects_non_monotonic_ground_truth_times(tmp_path):
    document = plan_document()
    times = document['ground_truth']['times_ns']
    times[3] = times[2]
    with pytest.raises(source.ReplayError):
        source.load_replay_plan(write_package(tmp_path, document))


def test_ground_truth_window_keeps_recorded_cadence(tmp_path):
    plan = load_plan(tmp_path)
    window = plan.ground_truth.window(plan.dataset_start_ns,
                                      plan.dataset_start_ns + 100_000_000)
    assert window.rows == 5
    assert np.all(np.diff(window.times_ns) == 20_000_000)
    with pytest.raises(source.ReplayError):
        plan.ground_truth.window(plan.dataset_end_ns + 1, plan.dataset_end_ns + 2)


def test_metrics_exclude_masked_slots_instead_of_scoring_zero():
    metrics = source.ActionMetrics()
    predicted = np.zeros((2, source.SOURCE_ACTION_WIDTH))
    expected = np.ones((2, source.SOURCE_ACTION_WIDTH))
    mask = np.zeros((2, source.SOURCE_ACTION_WIDTH), dtype=bool)
    mask[0, :64] = True          # token row 0 only
    mask[1, 64:70] = True        # left hand row 1 only
    metrics.add(predicted, expected, mask)
    record = metrics.as_record()
    assert record['rows'] == 2
    assert record['groups']['token']['elements'] == 64
    assert record['groups']['token']['mae'] == pytest.approx(1.0)
    assert record['groups']['left']['elements'] == 6
    assert record['groups']['right']['elements'] == 0
    assert record['groups']['right']['mae'] is None


def test_packet_encoder_keeps_the_production_v4_envelope():
    packet = encode_v4_packet([0.0] * 64, 7, wla={'source': 'dataset_ground_truth'})
    assert len(packet) == PACKET_BYTES == 1552
    assert packet.startswith(TOPIC)
    header = json.loads(packet[len(TOPIC):len(TOPIC) + 1280].rstrip(b'\0'))
    assert header['v'] == 4 and header['wla']['source'] == 'dataset_ground_truth'


def _truth_from(tmp_path, **overrides):
    return source.load_replay_plan(write_package(tmp_path, plan_document(**overrides),
                                                 name='stream-package'))


def test_ground_truth_stream_emits_recorded_rows_without_catch_up(tmp_path):
    plan = _truth_from(tmp_path)
    clock = FakeClock()
    mapping = ClockMapping(clock.value, clock.value + 10 * SECOND, 0, 0, 'TEST-REPLAY')
    timeline = replay.PlaybackTimeline(plan.dataset_start_ns, clock.value)
    sink = MemorySink()
    stream = replay.GroundTruthTokenStream(
        plan.ground_truth, timeline, sink, session_id='0' * 32, plan_id='gt-test',
        clock=mapping, robot_boot_id=mapping.robot_boot_id)
    rows = []
    for _ in range(6):
        row = stream.emit_once(now_ns=clock.now)
        if row is not None:
            rows.append(row['row'])
        clock.sleep(0.02)
    assert rows == sorted(rows)
    assert len(set(rows)) == len(rows)
    # A long stall jumps to the current row and counts what it did not replay.
    clock.sleep(0.30)
    row = stream.emit_once(now_ns=clock.now)
    assert row is not None
    assert stream.skipped_rows > 0
    assert len(sink.packets) == stream.sent_packets
    assert stream.sent_packets == len(rows) + 1


def test_ground_truth_stream_stops_on_an_invalid_recorded_row(tmp_path):
    token_valid = [1] * 35
    token_valid[4] = 0
    plan = _truth_from(tmp_path, token_valid=token_valid)
    clock = FakeClock()
    mapping = ClockMapping(clock.value, clock.value + 10 * SECOND, 0, 0, 'TEST-REPLAY')
    timeline = replay.PlaybackTimeline(plan.dataset_start_ns, clock.value)
    stream = replay.GroundTruthTokenStream(
        plan.ground_truth, timeline, MemorySink(), session_id='0' * 32,
        plan_id='gt-test', clock=mapping, robot_boot_id=mapping.robot_boot_id)
    with pytest.raises(source.ReplayError, match='no valid SONIC token'):
        for _ in range(10):
            stream.emit_once(now_ns=clock.now)
            clock.sleep(0.02)


def test_ground_truth_stop_never_emits_a_stop_packet(tmp_path):
    plan = _truth_from(tmp_path)
    clock = FakeClock()
    mapping = ClockMapping(clock.value, clock.value + 10 * SECOND, 0, 0, 'TEST-REPLAY')
    timeline = replay.PlaybackTimeline(plan.dataset_start_ns, clock.value)
    sink = MemorySink()
    stream = replay.GroundTruthTokenStream(
        plan.ground_truth, timeline, sink, session_id='0' * 32, plan_id='gt-test',
        clock=mapping, robot_boot_id=mapping.robot_boot_id)
    stream.emit_once(now_ns=clock.now)
    before = len(sink.packets)
    stream.stop('operator stop')
    assert len(sink.packets) == before
    assert sink.closed is True
    with pytest.raises(source.ReplayError):
        stream.emit_once(now_ns=clock.now)


class FakeSelection:
    bundle_id = 'b' * 64
    bundle_path = Path('/nonexistent-bundle')
    contract = types.SimpleNamespace(state_field='raw_state41', state_width=41,
                                     request_schema='test.request',
                                     response_schema='test.response', name='fake')

    def as_record(self):
        return {'bundle_id': self.bundle_id, 'contract': 'fake'}

    def validate_receipt(self, receipt):
        assert receipt == {'ok': True}

    def observation_module(self):
        raise AssertionError('the test injects every training helper')


def _frames(path, indices):
    return np.zeros((4, 2, 2, 3), dtype=np.uint8)


def _encode(frames):
    return 'encoded-frames'


def _history_identity(frames, states, times, task):
    return 'a' * 64


def _service(request):
    return {
        'schema': 'test.response', 'status': 'ok', 'bundle_id': FakeSelection.bundle_id,
        'session_id': request['session_id'], 'plan_id': request['request_id'],
        'history_id': request['history_id'], 'anchor_ns': request['anchor_ns'],
        'valid_until_ns': request['anchor_ns'] + SECOND, 'receipt': {'ok': True},
        'motion': [[0.0] * 64 for _ in range(30)],
        'left_radians': [[0.25] * 6 for _ in range(30)],
        'right_radians': [[0.75] * 6 for _ in range(30)],
    }


def _capture_args(tmp_path, source_mode):
    return types.SimpleNamespace(
        output=tmp_path / 'experiments' / 'replay', source=source_mode,
        viewer=False, viewer_port=19079, viewer_assets=None, noise_seed=0,
        decoder_evidence=None, sonic_payload=None)


def test_anchor_source_advances_monotonically_and_never_reuses_an_anchor(tmp_path):
    plan = load_plan(tmp_path)
    clock = FakeClock()
    timeline = replay.PlaybackTimeline(plan.dataset_start_ns, clock.value)
    anchors = replay.DatasetAnchorSource(plan, selection=FakeSelection(), timeline=timeline,
                                         frame_reader=_frames, frame_encoder=_encode,
                                         history_identity=_history_identity)
    first = anchors.prepare('0' * 32, 0, now_ns=clock.now)
    assert first['history_times_ns'][-1] == first['anchor_ns']
    assert [first['history_times_ns'][index + 1] - first['history_times_ns'][index]
            for index in range(3)] == [500_000_000] * 3
    assert anchors.peek(clock.now()) is None
    clock.sleep(0.60)
    assert anchors.peek(clock.now()) is not None
    second = anchors.prepare('0' * 32, 1, now_ns=clock.now)
    assert second['request_id'] != first['request_id']
    assert anchors.used == [0, 1]
    with pytest.raises(source.ReplayError):
        anchors.prepare('0' * 32, 2, now_ns=clock.now)
    assert not hasattr(anchors, 'sensors'), 'recorded input must not offer live sensors'


def test_prediction_capture_scores_without_creating_a_transport(tmp_path, monkeypatch):
    def forbid_socket(*args, **kwargs):
        raise AssertionError('capture must not create a socket')

    monkeypatch.setattr(socket, 'socket', forbid_socket)
    monkeypatch.setattr(replay, 'http_call', lambda path, payload=None: {'ok': True})
    clock = FakeClock()
    plan = load_plan(tmp_path)
    compatibility = source.DecoderCompatibility('unresolved', 'test', 'commit', None,
                                                None, None)
    report = replay.run_capture(
        _capture_args(tmp_path, 'prediction'), plan=plan, selection=FakeSelection(),
        frame_reader=_frames, frame_encoder=_encode, history_identity=_history_identity,
        infer=_service, now_ns=clock.now, sleep=clock.sleep,
        decoder_compatibility=compatibility)
    assert report['passed'] is True, report.get('error')
    assert report['robot_command_sockets'] == 0
    assert report['robot_commands_sent'] == 0
    assert report['published_packets'] == 0
    assert report['responses_received'] >= 1
    metrics = report['metrics']
    # The fake service returns 0.25/0.75, the recorded anchor expects 0.2/0.8.
    assert metrics['groups']['left']['mae'] == pytest.approx(0.05)
    assert metrics['groups']['right']['mae'] == pytest.approx(0.05)
    assert metrics['groups']['token']['elements'] > 0
    requests = sorted((tmp_path / 'experiments' / 'replay').glob('request-*.json'))
    assert requests, 'capture must keep the submitted requests'
    saved = json.loads(requests[0].read_text())
    assert 'frames_rgb_sha256' in saved and 'frames_rgb' not in saved


def test_ground_truth_capture_sends_no_robot_command(tmp_path):
    clock = FakeClock()
    plan = load_plan(tmp_path)
    compatibility = source.DecoderCompatibility('unresolved', 'test', 'commit', None,
                                                None, None)
    report = replay.run_capture(
        _capture_args(tmp_path, 'ground-truth'), plan=plan, selection=FakeSelection(),
        now_ns=clock.now, sleep=clock.sleep, decoder_compatibility=compatibility)
    assert report['passed'] is True, report.get('error')
    assert report['robot_commands_sent'] == 0
    assert report['recorded_rows_sent'] > 0
    assert report['published_packets'] == 0
    assert report['metrics'] is None
    assert report['physical_execution']['status'] == 'not_attempted'


def test_hands_are_gated_by_the_live_body_heartbeat():
    class Hands:
        mode = 'enable'
        last_row = {'index': 1}
        rows, ticks, modes = [], 0, []

        def offer_row(self, row):
            self.rows.append(row)

        def tick(self):
            self.ticks += 1

        def request_mode(self, mode, now_ns=0):
            self.modes.append(mode)

    class Guard:
        def __init__(self, ready):
            self.ready = ready

        def body_ready(self, now):
            return self.ready

    row = {'index': 1, 'frame_index': 1, 'left_radians': [0.2] * 6,
           'right_radians': [0.8] * 6}
    hands = Hands()
    replay.publish_replay_hands(hands, Guard(False), row, None, object(), START_NS)
    assert hands.rows == [] and hands.ticks == 0
    assert hands.modes == ['disarm'], 'losing readiness must disarm, not hold'

    hands = Hands()
    replay.publish_replay_hands(hands, Guard(True), row, None, object(), START_NS)
    assert hands.rows == [row] and hands.ticks == 1


class AutoHands:
    """Records the mode requests the automatic arm/enable interlock would send."""

    def __init__(self, *, mode=None, can_enable=False):
        self.mode = mode
        self.last_row = None
        self.requests = []
        self.can_enable = lambda now: can_enable
        self.target_source = 'plan_row'
        self.rows = []
        self.ticks = 0

    def offer_row(self, row):
        self.rows.append(row)

    def tick(self):
        self.ticks += 1

    def request_mode(self, mode, now_ns=0):
        self.requests.append(mode)
        self.mode = None if mode == 'disarm' else mode


def _agent_source(accepted_mode, fault=None):
    packet = types.SimpleNamespace(accepted_mode=accepted_mode, global_fault=fault)
    return types.SimpleNamespace(
        sensors=types.SimpleNamespace(latest_feedback=(packet, 0)))


class AlwaysReadyGuard:
    def body_ready(self, now):
        return True


def test_auto_hand_sequence_arms_then_enables_after_a_rejected_arm():
    """The standard Thor entry auto-arms, so replay must offer the same path."""
    row = {'index': 1, 'frame_index': 1, 'left_radians': [0.2] * 6,
           'right_radians': [0.8] * 6}
    hands = AutoHands(mode=None)
    state = {'next_ns': 0, 'block': None}
    lines = []

    def publish(source, now=START_NS):
        return replay.publish_replay_hands(
            hands, AlwaysReadyGuard(), row, None, source, now,
            print_line=lines.append, auto=state)

    publish(_agent_source('disarm'))
    assert hands.requests == ['arm']

    # A first arm can be rejected while the heartbeat settles: the agent still
    # reports disarm, so arm is re-sent rather than matched by nothing.
    state['next_ns'] = 0
    publish(_agent_source('disarm'))
    assert hands.requests == ['arm', 'arm']

    # Enable waits for a live target instead of raising during an ordinary gap.
    state['next_ns'] = 0
    publish(_agent_source('arm'))
    assert hands.requests == ['arm', 'arm']
    assert state['block'] == 'no_target'

    hands.can_enable = lambda now: True
    state['next_ns'] = 0
    publish(_agent_source('arm'))
    assert hands.requests == ['arm', 'arm', 'enable']
    assert any('automatic' in line for line in lines)


def test_a_typed_command_overrides_the_automatic_hand_sequence():
    row = {'index': 1, 'frame_index': 1, 'left_radians': [0.2] * 6,
           'right_radians': [0.8] * 6}
    hands = AutoHands(mode='enable')
    state = {'next_ns': 0, 'block': None}
    replay.publish_replay_hands(hands, AlwaysReadyGuard(), row, 'disarm',
                                _agent_source('disarm'), START_NS,
                                print_line=lambda line: None, auto=state)
    assert hands.requests == ['disarm'], 'the operator command must win'
    assert hands.mode is None


def test_auto_hands_do_nothing_without_the_body_heartbeat():
    class NotReadyGuard:
        def body_ready(self, now):
            return False

    hands = AutoHands(mode=None)
    state = {'next_ns': 0, 'block': None}
    replay.publish_replay_hands(hands, NotReadyGuard(), None, None,
                                _agent_source('disarm'), START_NS,
                                print_line=lambda line: None, auto=state)
    assert hands.requests == []


def test_live_replay_refuses_when_the_body_permission_is_withdrawn(tmp_path):
    """The permits default on, so withdrawing one is the explicit act."""
    args = types.SimpleNamespace(output=tmp_path / 'experiments' / 'live',
                                 permit_body_actuation=False)
    with pytest.raises(source.ReplayError, match='no-permit-body-actuation'):
        replay.run_live(args, plan=object(), selection=object())
    assert not (tmp_path / 'experiments' / 'live').exists()


def _live_argv(*extra):
    return ['live', '--root', '/deploy/root', '--package', 'pkg', '--bundle', 'bundle',
            '--source', 'prediction', '--output', '/deploy/root/experiments/x',
            '--clock-map', 'clock.json', '--clock-evidence', 'evidence.json', *extra]


def test_live_defaults_keep_the_startup_command_short():
    """Auto arm and the reviewed paths are defaults, not startup noise."""
    args = replay.build_parser().parse_args(_live_argv())
    assert args.auto_hand_sequence is True
    assert args.permit_body_actuation is True, 'consent lives in the reviewed entry'
    assert args.permit_hand_actuation is True
    assert args.hand_controller_id == replay.DEFAULT_HAND_CONTROLLER_ID
    assert args.body_bind == replay.DEFAULT_BODY_BIND
    assert args.site is None and args.observation_binding is None
    replay.resolve_live_paths(args)
    assert args.site == Path('/deploy/root/deploy/site.json')
    assert args.observation_binding == Path('/deploy/root/service/observation-binding.json')

    manual = replay.build_parser().parse_args(_live_argv('--no-auto-hand-sequence'))
    assert manual.auto_hand_sequence is False, 'manual control must stay reachable'
    withheld = replay.build_parser().parse_args(
        _live_argv('--no-permit-body-actuation', '--no-permit-hand-actuation'))
    assert withheld.permit_body_actuation is False
    assert withheld.permit_hand_actuation is False


def test_optional_pins_are_recorded_not_required(tmp_path, monkeypatch):
    monkeypatch.setattr(
        replay, 'resolve_decoder_compatibility',
        lambda *args, **kwargs: source.DecoderCompatibility(
            'unresolved', 'report only', 'commit', None, None, None))
    monkeypatch.setattr(
        replay, 'load_clock',
        lambda *args, **kwargs: (_ for _ in ()).throw(
            source.ReplayError('clock sentinel')))
    site = tmp_path / 'site.json'
    site.write_text('{}')
    binding = tmp_path / 'binding.json'
    # Only the boot identity is read before the (patched) clock loader runs.
    binding.write_text(json.dumps({'robot_boot_id': 'robot-boot-1'}))
    args = types.SimpleNamespace(
        output=tmp_path / 'experiments' / 'live', permit_body_actuation=True,
        permit_hand_actuation=False, source='ground-truth',
        decoder_evidence=None, sonic_payload=None,
        site=site, site_sha256=None,
        observation_binding=binding, observation_binding_sha256=None,
        clock_map=tmp_path / 'clock.json', clock_evidence=tmp_path / 'e.json')
    plan = load_plan(tmp_path)
    # Reaching the clock means both optional pins were skipped, not compared.
    with pytest.raises(source.ReplayError, match='clock sentinel'):
        replay.run_live(args, plan=plan, selection=FakeSelection())


def test_live_replay_reports_an_unresolved_decoder_without_blocking(tmp_path, monkeypatch,
                                                                   capsys):
    """Decoder identity is an operator decision, not a gate."""
    monkeypatch.setattr(
        replay, 'resolve_decoder_compatibility',
        lambda *args, **kwargs: source.DecoderCompatibility(
            'unresolved', 'capture records no decoder', 'commit', None, 'd' * 64, 'd' * 64))
    site = tmp_path / 'site.json'
    site.write_text('{}')
    args = types.SimpleNamespace(
        output=tmp_path / 'experiments' / 'live', permit_body_actuation=True,
        permit_hand_actuation=False, source='ground-truth',
        # Supplying a payload is what asks the question, so the answer is echoed.
        decoder_evidence=None, sonic_payload=tmp_path,
        site=site, site_sha256='0' * 64,
        observation_binding=tmp_path / 'binding.json',
        observation_binding_sha256='0' * 64,
        clock_map=tmp_path / 'clock.json', clock_evidence=tmp_path / 'clock-evidence.json')
    plan = load_plan(tmp_path)
    # It now proceeds past the decoder question and stops on the site hash, which
    # proves the decoder identity no longer refuses the run.
    with pytest.raises(source.ReplayError, match='site profile changed'):
        replay.run_live(args, plan=plan, selection=FakeSelection())
    assert 'WARNING: decoder identity is unresolved' in capsys.readouterr().err


def test_decoder_compatibility_requires_all_three_identities(tmp_path):
    bundle = tmp_path / 'bundle'
    bundle.mkdir()
    decoder = 'd' * 64
    (bundle / 'resolved_config.json').write_text(json.dumps({'decoder_sha256': decoder}))
    (bundle / 'fingerprints.json').write_text(json.dumps({'decoder': decoder}))
    payload = tmp_path / 'payload'
    payload.mkdir()
    (payload / 'model_decoder.onnx').write_bytes(b'decoder-bytes')
    payload_decoder = source.sha256_file(payload / 'model_decoder.onnx')
    plan = load_plan(tmp_path)

    unresolved = source.resolve_decoder_compatibility(
        plan, bundle_root=bundle, payload_dir=payload)
    assert unresolved.status == 'unresolved'

    evidence = tmp_path / 'evidence.json'
    evidence.write_text(json.dumps({
        'schema': source.EVIDENCE_SCHEMA,
        'capture_sonic_commit': plan.provenance['sonic_commit'],
        'decoder_sha256': payload_decoder,
        'source': 'capture-side SONIC release asset hash',
        'recorded_at_utc': '2026-10-30T00:00:00Z'}))
    mismatch = source.resolve_decoder_compatibility(
        plan, bundle_root=bundle, payload_dir=payload, evidence_path=evidence)
    assert mismatch.status == 'mismatch', 'bundle and payload must agree with the evidence'

    (bundle / 'resolved_config.json').write_text(json.dumps({'decoder_sha256': payload_decoder}))
    (bundle / 'fingerprints.json').write_text(json.dumps({'decoder': payload_decoder}))
    verified = source.resolve_decoder_compatibility(
        plan, bundle_root=bundle, payload_dir=payload, evidence_path=evidence)
    assert verified.verified is True

    wrong_commit = tmp_path / 'wrong.json'
    wrong_commit.write_text(json.dumps({
        'schema': source.EVIDENCE_SCHEMA, 'capture_sonic_commit': 'f' * 40,
        'decoder_sha256': payload_decoder, 'source': 'elsewhere',
        'recorded_at_utc': '2026-10-30T00:00:00Z'}))
    rejected = source.resolve_decoder_compatibility(
        plan, bundle_root=bundle, payload_dir=payload, evidence_path=wrong_commit)
    assert rejected.status == 'mismatch'


def test_replay_modules_are_published_to_thor():
    from src.md_wla_deploy_kit import sync_deployment

    assert 'md_wla_dataset_replay.py' in sync_deployment.THOR_FILES
    assert 'md_wla_dataset_source.py' in sync_deployment.THOR_FILES


def test_plan_builder_uses_causal_history_and_refuses_padding():
    """The generator must reproduce the training reader's floor selection."""
    import prepare_revo2_replay as prepare

    # A view row is always selected causally, so its measured tick is at or
    # before its grid time.
    grid = np.array([0, 500_000_000, 1_000_000_000, 1_500_000_000], dtype=np.int64)
    ticks = np.array([0, 490_000_000, 980_000_000, 1_490_000_000], dtype=np.int64)
    history = prepare._history_rows(ticks, grid, 3)
    # Targets are 0, 0.5, 1.0 and 1.5 s; the measured rows stay at or before
    # them, so a target never selects a future sample.
    assert [int(value) for value in history] == [0, 1, 2, 3]
    with pytest.raises(source.ReplayError, match='no full 1.5 s history'):
        prepare._history_rows(ticks, grid, 0)


def test_plan_builder_maps_rows_to_recorded_video_frames():
    import prepare_revo2_replay as prepare

    native = prepare._video_index_map({'source.video_frame_index': [0, 0, 1, 2]}, 4)
    assert list(native) == [0, 0, 1, 2]
    transcoded = prepare._video_index_map({}, 3)
    assert list(transcoded) == [0, 1, 2], 'a 30 Hz view indexes its own frames'


def test_package_video_is_verified_against_its_recorded_hash(tmp_path):
    import hashlib

    document = plan_document()
    video = tmp_path / 'video-package'
    video.mkdir()
    (video / 'episode.mp4').write_bytes(b'real-bytes')
    document['video'] = {
        'path': 'episode.mp4',
        'sha256': hashlib.sha256(b'real-bytes').hexdigest(), 'fps': 30}
    (video / 'plan.json').write_text(json.dumps(document) + '\n')
    plan = source.load_replay_plan(video)
    assert plan.video['sha256'] == hashlib.sha256(b'real-bytes').hexdigest()

    (video / 'episode.mp4').write_bytes(b'edited-bytes')
    with pytest.raises(source.ReplayError, match='does not match its recorded SHA-256'):
        source.load_replay_plan(video)
