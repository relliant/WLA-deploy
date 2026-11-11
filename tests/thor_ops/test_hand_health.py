"""Pure fake-packet tests for the unified hand health probe."""
import importlib.util
from pathlib import Path
import sys

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / 'src/md_wla_robot/md_wla_hand_health.py'
spec = importlib.util.spec_from_file_location('md_wla_hand_health_test', SCRIPT)
health = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = health
spec.loader.exec_module(health)


def packet(*, seq=1, now=1_000_000_000, boot='boot-a', stamps=None):
    stamps = stamps or (now - 10_000_000, now - 9_000_000)
    return {
        'schema': 'revo2.feedback.v3',
        'capabilities': dict(health.CAPABILITIES),
        'agent_boot_id': boot,
        'feedback_seq': seq,
        'agent_monotonic_ns': now,
        'global_fault': '',
        'actuated_sides': ['left', 'right'],
        'hands': {
            side: {
                'measured_agent_monotonic_ns': stamp,
                'fault': '',
                'state': 'disarmed',
                'position_norm': [0.0, 0.2, 0.4, 0.6, 0.8, 1.0],
            }
            for side, stamp in zip(('left', 'right'), stamps)
        },
    }


@pytest.mark.parametrize('value', [None, [], {}, {'schema': 'old'}])
def test_malformed_feedback_is_rejected(value):
    with pytest.raises(ValueError, match='expected unified'):
        health.feedback_identity(value)


def test_known_unified_capability_values_are_required():
    missing = packet()
    del missing['capabilities']['direct_enable']
    with pytest.raises(ValueError, match='capabilities'):
        health.feedback_identity(missing)

    wrong = packet()
    wrong['capabilities']['body_control_interlock'] = True
    with pytest.raises(ValueError, match='capabilities'):
        health.feedback_identity(wrong)

    extra = packet()
    extra['capabilities']['legacy_mode'] = True
    assert health.feedback_identity(extra)[0] == 'boot-a'


@pytest.mark.parametrize('key,value', [('', True), ('new_mode', 1), ('new_mode', 'true')])
def test_extra_capabilities_require_nonempty_string_keys_and_real_booleans(key, value):
    value_packet = packet()
    value_packet['capabilities'][key] = value
    with pytest.raises(ValueError, match='capabilities'):
        health.feedback_identity(value_packet)


def test_stale_or_future_measurements_are_rejected():
    now = 1_000_000_000
    stale = packet(now=now, stamps=(now - health.MAX_AGE_NS, now - 1))
    with pytest.raises(ValueError, match='left measurement is stale'):
        health.feedback_identity(stale)

    future = packet(now=now, stamps=(now + 1, now - 1))
    with pytest.raises(ValueError, match='left measurement is stale'):
        health.feedback_identity(future)


def test_health_requires_two_quickly_arriving_advancing_samples():
    window = health.HealthWindow()
    first = packet(seq=7, now=1_000_000_000,
                   stamps=(990_000_000, 991_000_000))
    second = packet(seq=8, now=1_020_000_000,
                    stamps=(1_010_000_000, 1_011_000_000))
    assert window.observe(first, 5_000_000_000) is False
    assert window.observe(second, 5_050_000_000) is True

    # A repeated sample and a new agent boot cannot establish freshness.
    assert window.observe(second, 5_060_000_000) is False
    restarted = packet(seq=1, now=1_030_000_000, boot='boot-b',
                       stamps=(1_020_000_000, 1_021_000_000))
    assert window.observe(restarted, 5_070_000_000) is False


def test_invalid_sample_resets_the_advancement_window():
    window = health.HealthWindow()
    assert window.observe(packet(), 5_000_000_000) is False
    bad = packet(seq=2, now=1_010_000_000)
    bad['hands']['right']['position_norm'][0] = float('nan')
    with pytest.raises(ValueError, match='positions are invalid'):
        window.observe(bad, 5_010_000_000)
    assert window.previous is None and window.received_ns is None
