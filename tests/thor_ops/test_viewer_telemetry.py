"""Optional telemetry is unit-checked, request-bound and never control input."""
import copy
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'src'))
sys.path.insert(0, str(ROOT / 'src/md_wla_thor'))
from md_wla_viewer import ViewerStore
from md_wla_viewer_telemetry import (
    TARGET_MAX_AGE_NS, accepted_body_targets, body_target_fields, canonical_body_row,
)

NOW = 2_000_000_000
JOINT_NAMES = ['joint_' + str(index) for index in range(29)]


def target_packet():
    return {
        'schema': 'md_wla.body_targets.v1', 'joint_names': JOINT_NAMES,
        'unit': 'radian', 'timestamp_semantics': 'robot_monotonic_control',
        'command_acknowledgement': 'dds_write_accepted_not_actuator_ack',
        'decoded': {'q': [0.0] * 29, 'source_monotonic_ns': NOW - 100_000_000,
                    'source': 'thor_token', 'index': 42},
        'commanded': {'q': [0.2] * 29, 'source_monotonic_ns': NOW - 10_000_000,
                      'source': 'thor_token', 'index': 430},
    }


def accepted(raw):
    return accepted_body_targets(raw, JOINT_NAMES, NOW,
                                 lambda source_ns, received_ns, kind: source_ns)


def canonical_plan():
    return {
        'plan_id': 'plan-one', 'anchor_ns': NOW - 500_000_000,
        'valid_until_ns': NOW + 500_000_000,
        'canonical_body': {
            'schema': 'md_wla.canonical_body.diagnostic.v1', 'status': 'ok',
            'canonical_slice': [78, 107],
            'representation': 'raw_canonical_model_output_before_decode',
            'raw_values': [[float(index)] * 29 for index in range(50)],
            'active_mask': [[False] * 29 for _ in range(50)],
            'time_mask': [True] * 30 + [False] * 20,
        },
    }


def test_targets_keep_distinct_original_timestamps_and_expire_independently():
    packet = target_packet()
    sensors = SimpleNamespace(viewer_body_targets=accepted(packet))
    fields = body_target_fields(sensors, NOW)
    assert fields['body_model_q'] == [0.0] * 29
    assert fields['body_commanded_q'] == [0.2] * 29
    assert fields['body_model_age_ms'] == 100.0
    assert fields['body_commanded_age_ms'] == 10.0
    assert fields['body_model_index'] == 42
    later = NOW + 450_000_000
    fields = body_target_fields(sensors, later)
    assert 'body_model_q' not in fields
    assert fields['body_commanded_age_ms'] == 460.0
    assert body_target_fields(sensors, NOW + TARGET_MAX_AGE_NS) == {}


@pytest.mark.parametrize('field,value', [
    ('unit', 'normalized'), ('joint_names', JOINT_NAMES[::-1]),
    ('schema', 'unknown'), ('command_acknowledgement', 'actuator_ack'),
])
def test_wrong_units_order_or_ack_contract_is_not_a_pose(field, value):
    packet = target_packet()
    packet[field] = value
    assert accepted(packet) is None


@pytest.mark.parametrize('field,value', [
    ('q', [1.0] * 28), ('q', [float('nan')] * 29),
    ('source_monotonic_ns', NOW + 1), ('source_monotonic_ns', NOW - TARGET_MAX_AGE_NS),
    ('index', True), ('source', 'unrecognized'),
])
def test_malformed_target_drops_only_that_optional_stream(field, value):
    packet = target_packet()
    packet['decoded'][field] = value
    assert accepted(packet)['decoded'] is None
    assert accepted(packet)['commanded'] is not None


def test_unknown_startup_command_is_not_claimed_as_a_thor_target():
    packet = target_packet()
    packet['decoded'] = None
    packet['commanded']['source'] = None
    result = accepted(packet)
    assert result['decoded'] is None
    assert result['commanded']['source'] == 'unknown'


def test_optional_timestamp_mapping_failure_does_not_escape_to_control():
    def invalid_mapping(*arguments):
        raise ValueError('clock no longer valid')

    result = accepted_body_targets(target_packet(), JOINT_NAMES, NOW, invalid_mapping)
    assert result['decoded'] is None and result['commanded'] is None


def test_inactive_canonical_values_are_visible_but_never_body_poses():
    plan = canonical_plan()
    before = copy.deepcopy(plan)
    canonical = canonical_body_row(plan, NOW)
    assert canonical['frame_index'] == 15
    assert canonical['values'] == [15.0] * 29
    assert canonical['active_mask'] == [False] * 29
    store = ViewerStore()
    store.update(canonical_body=canonical)
    snapshot = store.snapshot()
    assert snapshot['canonical_body']['status'] == 'available'
    assert snapshot['canonical_body']['unit'] == 'unknown'
    assert snapshot['body']['q'] is None
    assert snapshot['body']['model_q'] is None
    assert snapshot['body']['commanded_q'] is None
    assert store.history()['rows'] == []
    assert plan == before


def test_canonical_plan_alignment_deadline_and_missing_service_support():
    plan = canonical_plan()
    assert canonical_body_row(None, NOW)['reason']
    assert canonical_body_row({}, NOW)['reason']
    assert 'expired' in canonical_body_row(plan, plan['valid_until_ns'])['reason']
    row = {'plan_id': 'different-plan', 'index': 15}
    assert 'match' in canonical_body_row(plan, NOW, row)['reason']
    row = {'plan_id': plan['plan_id'], 'index': 16}
    assert canonical_body_row(plan, NOW, row)['values'] == [16.0] * 29
    plan['canonical_body']['active_mask'][16][0] = 1
    assert canonical_body_row(plan, NOW, row).get('values') is None


def test_history_preserves_three_streams_and_null_gaps_without_aliasing():
    store = ViewerStore()
    store.update(body_q=[0.1] * 29, body_model_q=[0.2] * 29,
                 body_commanded_q=[0.3] * 29)
    store.update(body_q=[0.4] * 29)
    history = store.history()['rows']
    assert history[0]['q'] == [0.1] * 29
    assert history[0]['model_q'] == [0.2] * 29
    assert history[0]['commanded_q'] == [0.3] * 29
    assert history[1]['model_q'] is None
    assert history[1]['commanded_q'] is None
    history[0]['model_q'][0] = 99.0
    assert store.history()['rows'][0]['model_q'][0] == 0.2


def test_history_retains_source_times_and_does_not_retimestamp_cached_targets():
    clock = iter([NOW, NOW + 10, NOW + 20, NOW + 30])
    store = ViewerStore(clock=lambda: next(clock))
    sample = {'body_q': [0.1] * 29, 'body_sample_ns': NOW - 1,
              'body_model_q': [0.2] * 29, 'body_model_sample_ns': NOW - 100,
              'body_commanded_q': [0.3] * 29, 'body_commanded_sample_ns': NOW - 10}
    store.update(**sample)
    store.update(**sample)
    assert len(store.history()['rows']) == 1
    sample['body_sample_ns'] = NOW + 1
    store.update(**sample)
    history = store.history()['rows']
    assert history[1]['t'] == NOW + 20
    assert history[1]['q_t'] == NOW + 1
    assert history[1]['model_q_t'] == NOW - 100
    assert history[1]['commanded_q_t'] == NOW - 10
    store.update()
    assert store.history()['rows'][-1]['model_q'] is None
    assert store.history()['rows'][-1]['q'] is None


def test_observation_to_sender_to_snapshot_keeps_all_sources_distinct():
    from md_wla_continuous_control import publish_viewer_sample
    from md_wla_observations import FIXED_BINDING_SCHEMA, R3SensorMixin

    sensors = R3SensorMixin()
    sensors.body = []
    sensors.body_index = -1
    sensors.binding = {'schema': FIXED_BINDING_SCHEMA,
                       'body_transport_mode': 'fixed_endpoint',
                       'controller_boot_id': 'test-controller'}
    sensors.config = {'body_joint_names': JOINT_NAMES}
    sensors._time = lambda source_ns, received_ns, kind: source_ns
    raw = {
        'schema': 'md_wla.body_observation.v1', 'action_session_matching': False,
        'controller_boot_id': 'test-controller', 'index': 0,
        'timestamp_semantics': 'robot_monotonic_dds_receive',
        'sensor_capture_time_verified': False,
        'body_joint_names': JOINT_NAMES, 'body_q_unit': 'radian',
        'body_dq_unit': 'radian_per_second', 'source_monotonic_ns': NOW - 1,
        'published_monotonic_ns': NOW, 'body_q': [0.1] * 29, 'body_dq': [0.0] * 29,
        'body_targets': target_packet(),
    }
    sensors._body(raw, NOW)
    store = ViewerStore()
    source = SimpleNamespace(sensors=sensors)
    pump = SimpleNamespace(responses=[canonical_plan()])
    publish_viewer_sample(SimpleNamespace(store=store), source, None, None, NOW, pump=pump)
    snapshot = store.snapshot()
    assert snapshot['body']['q'] == pytest.approx([0.1] * 29)
    assert snapshot['body']['model_q'] == [0.0] * 29
    assert snapshot['body']['commanded_q'] == [0.2] * 29
    assert snapshot['body']['model_age_ms'] == 100.0
    assert snapshot['body']['commanded_age_ms'] == 10.0
    assert snapshot['canonical_body']['values'] == [15.0] * 29
    assert snapshot['canonical_body']['active_mask'] == [False] * 29
    # An older controller omits the extension: measured input still advances.
    raw.pop('body_targets')
    raw.update(index=1, source_monotonic_ns=NOW + 1, published_monotonic_ns=NOW + 2)
    sensors._body(raw, NOW + 2)
    publish_viewer_sample(SimpleNamespace(store=store), source, None, None, NOW + 2)
    assert store.snapshot()['body']['q'] == pytest.approx([0.1] * 29)
    assert store.snapshot()['body']['model_q'] is None
    assert store.snapshot()['body']['commanded_q'] is None
