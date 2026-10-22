"""Inference speed reporting: the pump measures, the store normalises, the page shows.

The numbers an operator needs are latency per plan and the rate plans actually
arrive at. Both are measured inside the worker threads rather than by the 2 ms
control loop, because polling would quantise them to the loop period.
"""
from collections import deque
import importlib.util
from pathlib import Path
import sys
import threading
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts'))


def load_viewer():
    specification = importlib.util.spec_from_file_location(
        'md_wla_viewer_timing', ROOT / 'scripts/md_wla_viewer.py')
    module = importlib.util.module_from_spec(specification)
    specification.loader.exec_module(module)
    return module


def load_control():
    specification = importlib.util.spec_from_file_location(
        'md_wla_continuous_control_timing',
        ROOT / 'scripts/md_wla_continuous_control.py')
    module = importlib.util.module_from_spec(specification)
    specification.loader.exec_module(module)
    return module


def forge_pump():
    """A pump with only the timing state, avoiding a live session and sink."""
    from md_wla_stream_runtime import InferencePump
    pump = object.__new__(InferencePump)
    pump._timing_lock = threading.Lock()
    pump.prepare_samples_ns = deque(maxlen=32)
    pump.infer_samples_ns = deque(maxlen=32)
    pump.accepted_ns = deque(maxlen=64)
    pump.phase = None
    pump.phase_started_ns = None
    pump.late_responses = 0
    return pump


def boom():
    raise RuntimeError('inference failed')


# --------------------------------------------------------------------- pump
def test_timing_reports_nothing_before_a_stage_finishes():
    timing = forge_pump().timing(now_ns=0)
    assert timing['phase'] == 'idle'
    assert timing['infer_ms'] is None
    assert timing['infer_ms_avg'] is None
    assert timing['prepare_ms'] is None
    assert timing['plan_hz'] is None
    assert timing['samples'] == 0


def test_a_worker_stage_is_timed_and_its_result_is_returned():
    pump = forge_pump()
    assert pump._timed('prepare', lambda value: value * 2, 21) == 42
    assert len(pump.prepare_samples_ns) == 1
    assert pump.infer_samples_ns == deque(maxlen=32)


def test_a_failing_stage_is_still_timed():
    """A timeout is the case where a latency number matters most."""
    pump = forge_pump()
    with pytest.raises(RuntimeError):
        pump._timed('infer', boom)
    assert len(pump.infer_samples_ns) == 1
    assert pump.infer_samples_ns[0] > 0


def test_latency_reports_last_and_average_in_milliseconds():
    pump = forge_pump()
    for value in (10_000_000, 20_000_000, 30_000_000):
        pump.infer_samples_ns.append(value)
    timing = pump.timing(now_ns=0)
    assert timing['infer_ms'] == pytest.approx(30.0)
    assert timing['infer_ms_avg'] == pytest.approx(20.0)
    assert timing['samples'] == 3


def test_plan_rate_comes_from_accepted_timestamps():
    pump = forge_pump()
    for index in range(5):
        pump.accepted_ns.append(index * 100_000_000)   # one every 100 ms
    assert pump.timing(now_ns=0)['plan_hz'] == pytest.approx(10.0)


def test_a_single_accepted_plan_cannot_produce_a_rate():
    pump = forge_pump()
    pump.accepted_ns.append(5_000_000_000)
    assert pump.timing(now_ns=0)['plan_hz'] is None


def test_phase_elapsed_time_is_reported_while_a_stage_runs():
    pump = forge_pump()
    pump.phase = 'infer'
    pump.phase_started_ns = 1_000_000_000
    timing = pump.timing(now_ns=1_040_000_000)
    assert timing['phase'] == 'infer'
    assert timing['phase_ms'] == pytest.approx(40.0)


def test_late_plans_are_counted():
    pump = forge_pump()
    pump.late_responses = 3
    assert pump.timing(now_ns=0)['plans_late'] == 3


# -------------------------------------------------------------------- store
def test_the_store_reports_timing_as_null_when_no_model_runs():
    viewer = load_viewer()
    store = viewer.ViewerStore(mode='demo')
    assert store.snapshot()['timing'] is None


def test_the_store_normalises_timing_and_keeps_absent_fields_null():
    viewer = load_viewer()
    store = viewer.ViewerStore()
    store.update(timing={'phase': 'infer', 'infer_ms': 12.5, 'plan_hz': 9.0})
    timing = store.snapshot()['timing']
    assert timing['phase'] == 'infer'
    assert timing['infer_ms'] == 12.5
    assert timing['prepare_ms'] is None


def test_a_non_finite_timing_value_becomes_null():
    viewer = load_viewer()
    store = viewer.ViewerStore()
    store.update(timing={'phase': 'infer', 'infer_ms': float('nan'),
                         'infer_ms_avg': float('inf')})
    timing = store.snapshot()['timing']
    assert timing['infer_ms'] is None
    assert timing['infer_ms_avg'] is None


def test_a_rate_needs_a_full_window_before_it_is_published():
    """Publishing on every sample would pin the span at one control period."""
    viewer = load_viewer()
    clock = [0]
    store = viewer.ViewerStore(clock=lambda: clock[0])
    store.update(published_body_packets=0)
    clock[0] = 200_000_000
    store.update(published_body_packets=10)
    assert store.snapshot()['status']['publish_hz'] is None
    clock[0] = 800_000_000
    store.update(published_body_packets=40)
    assert store.snapshot()['status']['publish_hz'] == pytest.approx(50.0)


def test_a_counter_that_restarts_clears_the_rate_instead_of_going_negative():
    viewer = load_viewer()
    clock = [0]
    store = viewer.ViewerStore(clock=lambda: clock[0])
    store.update(published_body_packets=0)
    clock[0] = 800_000_000
    store.update(published_body_packets=40)
    assert store.snapshot()['status']['publish_hz'] == pytest.approx(50.0)
    clock[0] = 1_600_000_000
    store.update(published_body_packets=3)
    assert store.snapshot()['status']['publish_hz'] is None


def test_hand_command_rate_is_derived_the_same_way():
    viewer = load_viewer()
    clock = [0]
    store = viewer.ViewerStore(clock=lambda: clock[0])
    store.update(hand_commands_sent=0)
    clock[0] = 800_000_000
    store.update(hand_commands_sent=8)
    assert store.snapshot()['status']['hand_hz'] == pytest.approx(10.0)


# ------------------------------------------------------------------- sender
def test_the_sender_forwards_pump_timing_into_the_store():
    control = load_control()
    timing = {'phase': 'infer', 'infer_ms': 11.0}
    counters = control.viewer_counters(SimpleNamespace(timing=lambda: timing), None, None)
    assert counters['timing'] == timing


def test_a_pump_without_timing_still_yields_counters():
    control = load_control()
    counters = control.viewer_counters(SimpleNamespace(), None, None)
    assert counters['timing'] is None
    assert counters['published_body_packets'] is None


def test_a_broken_timing_call_cannot_break_the_control_loop():
    class Exploding:
        def timing(self):
            raise RuntimeError('timing unavailable')
    control = load_control()
    # Must degrade to None rather than raise: this runs beside token publication.
    assert control.viewer_counters(Exploding(), None, None)['timing'] is None


# --------------------------------------------------------------------- page
def test_the_page_has_an_inference_panel_and_draws_it():
    page = (ROOT / 'scripts/viewer_static/index.html').read_text()
    assert 'id="infer-table"' in page
    assert 'id="infer-spark"' in page
    app = (ROOT / 'scripts/viewer_static/app.mjs').read_text()
    assert 'renderInference' in app
    assert 'drawSpark' in app
    # It must be refreshed by the same poll as every other panel.
    assert 'renderInference(snapshot)' in app
