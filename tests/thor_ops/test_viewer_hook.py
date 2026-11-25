"""Sender-side viewer hook: wire layout, fail-open behaviour, no extra sockets.

The hook may only observe. These tests pin the token offset to the real packet
format and prove a broken viewer can never interrupt publication.
"""
import ast
import math
from pathlib import Path
import struct
import sys
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / 'src/md_wla_thor/md_wla_continuous_control.py'
sys.path.insert(0, str(ROOT / 'src'))


def load_control():
    from md_wla_thor import md_wla_continuous_control
    return md_wla_continuous_control


def packet(token, frame_index=7, *, topic=b'wla_pose', header_bytes=1280):
    """Build a v4 packet exactly as md_wla_live_control does."""
    header = b'{"v":4,"endian":"le","count":1}'.ljust(header_bytes, b'\0')
    return topic + header + struct.pack('<64fq', *token, frame_index)


def test_the_token_offset_matches_the_real_packet_layout():
    control = load_control()
    token = [float(index) * 0.5 for index in range(64)]
    decoded = control.viewer_token(packet(token).hex())
    assert decoded == pytest.approx(token)
    assert len(packet(token)) == 8 + 1280 + 264


def test_a_packet_from_another_topic_is_ignored():
    control = load_control()
    other = packet([0.0] * 64, topic=b'other_tp')
    assert control.viewer_token(other.hex()) is None


def test_a_truncated_or_malformed_packet_is_ignored():
    control = load_control()
    assert control.viewer_token(None) is None
    assert control.viewer_token('not hex at all') is None
    assert control.viewer_token(packet([1.0] * 64)[:1000].hex()) is None


def test_a_non_finite_token_is_refused_rather_than_shown():
    control = load_control()
    token = [0.0] * 64
    token[3] = float('nan')
    assert control.viewer_token(packet(token).hex()) is None


def test_measured_body_and_hands_are_read_from_the_existing_subscriptions():
    control = load_control()
    body_sample = [0.1] * 29
    hand_sample = SimpleNamespace(hands={
        'left': SimpleNamespace(position_norm=[0.1] * 6),
        'right': SimpleNamespace(position_norm=[0.2] * 6),
    })
    source = SimpleNamespace(sensors=SimpleNamespace(
        body=[(1, body_sample)], hands=[(2, hand_sample)],
        body_status=({'state': 'enabled'}, 12345)))
    assert control.viewer_body_measured(source) == ([0.1] * 29, None)
    assert control.viewer_hand_measured(source)['left'] == [0.1] * 6
    assert control.viewer_body_state(source) == 'enabled'


def test_real_observation_body_cache_reaches_the_viewer():
    from md_wla_thor.md_wla_observations import FIXED_BINDING_SCHEMA, R3SensorMixin
    from md_wla_thor.md_wla_viewer import ViewerStore

    control = load_control()
    sensors = R3SensorMixin()
    sensors.body = []
    sensors.body_index = -1
    sensors.binding = {'schema': FIXED_BINDING_SCHEMA,
                       'body_transport_mode': 'fixed_endpoint',
                       'controller_boot_id': 'test-controller'}
    joint_names = ['joint_' + str(index) for index in range(29)]
    sensors.config = {'body_joint_names': joint_names}
    sensors._time = lambda source_ns, received_ns, kind: source_ns
    measured_positions = [index / 100 for index in range(29)]
    sensors._body({
        'schema': 'md_wla.body_observation.v1',
        'action_session_matching': False,
        'controller_boot_id': 'test-controller',
        'timestamp_semantics': 'robot_monotonic_dds_receive',
        'sensor_capture_time_verified': False,
        'body_joint_names': joint_names,
        'body_q_unit': 'radian',
        'body_dq_unit': 'radian_per_second',
        'index': 0,
        'source_monotonic_ns': 100,
        'published_monotonic_ns': 101,
        'body_q': measured_positions,
        'body_dq': [0.2] * 29,
    }, received_ns=102)
    store = ViewerStore()
    control.publish_viewer_sample(SimpleNamespace(store=store),
                                  SimpleNamespace(sensors=sensors), None, None, 102)
    snapshot = store.snapshot()
    assert snapshot['has_body'] is True
    assert snapshot['body']['q'] == pytest.approx(measured_positions)
    assert snapshot['body']['dq'] is None


def test_absent_sensor_data_yields_none_rather_than_zeros():
    control = load_control()
    empty = SimpleNamespace(sensors=SimpleNamespace())
    assert control.viewer_body_measured(empty) == (None, None)
    assert control.viewer_hand_measured(empty) is None
    assert control.viewer_body_state(empty) is None
    assert control.viewer_camera(empty) is None


def test_a_broken_viewer_never_breaks_the_control_loop():
    control = load_control()

    class Exploding:
        store = None

        def __getattr__(self, name):
            raise RuntimeError('viewer is broken')

    source = SimpleNamespace(sensors=SimpleNamespace())
    # Must return quietly: the caller publishes tokens immediately after this.
    assert control.publish_viewer_sample(Exploding(), source, None, None, 0) is None


def test_the_hook_is_a_no_op_when_the_viewer_is_disabled():
    control = load_control()
    source = SimpleNamespace(sensors=SimpleNamespace())
    assert control.publish_viewer_sample(None, source, None, None, 0) is None


def test_a_sample_reaches_the_store_through_the_hook():
    control = load_control()
    from md_wla_thor import md_wla_viewer as viewer_module

    store = viewer_module.ViewerStore()
    viewer = SimpleNamespace(store=store)
    body_sample = [0.3] * 29
    source = SimpleNamespace(sensors=SimpleNamespace(
        body=[(1, body_sample)],
        hands=[(2, SimpleNamespace(hands={
            'left': SimpleNamespace(position_norm=[0.4] * 6),
            'right': SimpleNamespace(position_norm=[0.5] * 6)}))],
        body_status=({'state': 'enabled'}, 12345)))
    row = {'now_ns': 0, 'frame_index': 11,
           'packet_hex': packet([1.0] * 64).hex(),
           'left_radians': [0.6] * 6, 'right_radians': [0.7] * 6}
    control.publish_viewer_sample(viewer, source, None, row, 10)
    snapshot = store.snapshot()
    assert snapshot['body']['q'][0] == 0.3
    assert snapshot['hands']['measured']['left'] == [0.4] * 6
    assert snapshot['hands']['model']['right'] == [0.7] * 6
    assert snapshot['token']['frame_index'] == 11
    assert snapshot['token']['norm'] == pytest.approx(8.0)


def test_the_viewer_opens_no_zstream_or_zmq_socket_of_its_own():
    control = load_control()
    tree = ast.parse(SOURCE.read_text())
    viewer_functions = {'viewer_token', 'viewer_hand_measured', 'viewer_body_state',
                        'viewer_body_measured', 'viewer_camera',
                        'publish_viewer_sample'}
    forbidden = ('zmp', 'zsock', 'socket', 'Publisher', 'send', 'publish', 'connect')
    for node in ast.walk(tree):
        if not isinstance(node, ast.FunctionDef) or node.name not in viewer_functions:
            continue
        # Identifiers and attribute names only: a docstring naming the sender is
        # not a socket. This keeps the check about code, not prose.
        used = set()
        for inner in ast.walk(node):
            if isinstance(inner, ast.Name):
                used.add(inner.id)
            elif isinstance(inner, ast.Attribute):
                used.add(inner.attr)
        for word in forbidden:
            # Exact identifier names only: a field called 'published' is
            # bookkeeping, whereas a name called 'publish' is a transport call.
            assert word not in used, f'{node.name} must not use {word}'


def test_the_viewer_flag_defaults_to_off():
    control = load_control()
    assert control.run.__code__.co_varnames  # module imported cleanly
    source = SOURCE.read_text()
    assert "getattr(args, 'viewer', False)" in source


def test_counters_degrade_to_none_instead_of_raising():
    control = load_control()
    empty = control.viewer_counters(None, None, None)
    assert empty == {'discarded_expired_rows': None,
                     'published_body_packets': None,
                     'hand_commands_sent': None,
                     'timing': None}
    filled = control.viewer_counters(
        SimpleNamespace(session=SimpleNamespace(expired_rows=4)),
        SimpleNamespace(published_packets=9),
        SimpleNamespace(sent_packets=12))
    assert filled == {'discarded_expired_rows': 4,
                      'published_body_packets': 9,
                      'hand_commands_sent': 12,
                      'timing': None}


def test_measured_hands_are_read_through_a_read_only_mapping():
    """The feedback contract exposes ``hands`` as a MappingProxyType, not a dict.

    A dict isinstance check silently reported every hand as unavailable on a live
    robot, so the viewer would have shown nothing to compare against the model.
    """
    from types import MappingProxyType

    control = load_control()
    packet = SimpleNamespace(hands=MappingProxyType({
        'left': MappingProxyType({'position_norm': [0.1] * 6}),
        'right': SimpleNamespace(position_norm=[0.2] * 6),
    }))
    source = SimpleNamespace(sensors=SimpleNamespace(hands=[(1, packet)]))
    measured = control.viewer_hand_measured(source)
    assert measured == {'left': [0.1] * 6, 'right': [0.2] * 6}


def test_a_hand_packet_without_position_norm_stays_unavailable():
    from types import MappingProxyType

    control = load_control()
    packet = SimpleNamespace(hands=MappingProxyType({
        'left': MappingProxyType({'position_norm': [0.1] * 6}),
        'right': MappingProxyType({}),
    }))
    source = SimpleNamespace(sensors=SimpleNamespace(hands=[(1, packet)]))
    assert control.viewer_hand_measured(source) is None


def test_body_state_is_read_through_a_mapping_too():
    from types import MappingProxyType

    control = load_control()
    source = SimpleNamespace(sensors=SimpleNamespace(
        body_status=(MappingProxyType({'state': 'enabled'}), 1)))
    assert control.viewer_body_state(source) == 'enabled'


def test_live_measurement_ages_expire_cached_poses_even_with_fresh_camera():
    from md_wla_thor.md_wla_viewer import ViewerStore

    control = load_control()
    now = 2_000_000_000
    packet = SimpleNamespace(hands={
        side: SimpleNamespace(position_norm=[0.1] * 6) for side in ('left', 'right')})
    sensors = SimpleNamespace(
        body=[(now - 20_000_000, [0.2] * 29)],
        hands=[(now - 10_000_000, packet, (now - 30_000_000, now - 10_000_000))],
        freshness=lambda _: {'body_accepted_ms': 20, 'hands_accepted_ms': 10},
        body_operator_paused=(False, now),
        last_camera_jpeg=b'jpeg', last_camera_jpeg_ns=now)
    store = ViewerStore()
    viewer, source = SimpleNamespace(store=store), SimpleNamespace(sensors=sensors)
    control.publish_viewer_sample(viewer, source, None, None, now)
    snapshot = store.snapshot()
    assert snapshot['body']['age_ms'] == 20
    assert snapshot['hands']['measured']['age_ms'] == 30
    assert snapshot['has_body']
    assert snapshot['status']['operator_paused'] is False

    # No body/hand packet arrives, while camera receipts continue.
    later = now + 600_000_000
    sensors.last_camera_jpeg_ns = later
    control.publish_viewer_sample(viewer, source, None, None, later)
    snapshot = store.snapshot()
    assert snapshot['body']['age_ms'] == 620
    assert snapshot['hands']['measured']['age_ms'] == 630
    assert snapshot['body']['q'] is None
    assert not snapshot['has_body']
    assert snapshot['hands']['measured']['left'] is None
    assert snapshot['status']['operator_paused'] is None


def test_one_stale_hand_and_paused_model_targets_are_not_shown_as_live():
    from md_wla_thor.md_wla_viewer import ViewerStore

    control = load_control()
    now = 2_000_000_000
    packet = SimpleNamespace(hands={
        side: SimpleNamespace(position_norm=[0.1] * 6) for side in ('left', 'right')})
    sensors = SimpleNamespace(
        hands=[(now, packet, (now - 600_000_000, now))],
        body_operator_paused=(True, now))
    row = {'now_ns': now, 'frame_index': 1, 'packet_hex': None,
           'left_radians': [0.6] * 6, 'right_radians': [0.7] * 6}
    store = ViewerStore()
    control.publish_viewer_sample(SimpleNamespace(store=store),
                                  SimpleNamespace(sensors=sensors), None, row, now)
    snapshot = store.snapshot()
    assert snapshot['hands']['measured']['left'] is None
    assert snapshot['hands']['model']['left'] is None
    assert snapshot['status']['operator_paused'] is True

    sensors.body_operator_paused = (False, now)
    control.publish_viewer_sample(SimpleNamespace(store=store),
                                  SimpleNamespace(sensors=sensors), None, row,
                                  now + 600_000_000)
    assert store.snapshot()['hands']['model']['left'] is None


def test_publication_pause_suppresses_model_without_overriding_robot_pause():
    from md_wla_thor.md_wla_viewer import ViewerStore

    control = load_control()
    now = 2_000_000_000
    row = {'now_ns': now, 'frame_index': 1, 'packet_hex': None,
           'left_radians': [0.6] * 6, 'right_radians': [0.7] * 6}
    sensors = SimpleNamespace(body_operator_paused=(True, now))
    store = ViewerStore()
    control.publish_viewer_sample(SimpleNamespace(store=store),
                                  SimpleNamespace(sensors=sensors), None, row, now,
                                  publication_paused=False)
    assert store.snapshot()['status']['operator_paused'] is True

    sensors.body_operator_paused = (False, now)
    control.publish_viewer_sample(SimpleNamespace(store=store),
                                  SimpleNamespace(sensors=sensors), None, row, now,
                                  publication_paused=True)
    snapshot = store.snapshot()
    assert snapshot['status']['operator_paused'] is False
    assert snapshot['hands']['model']['left'] is None
