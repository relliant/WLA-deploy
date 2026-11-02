"""Viewer store: bounded history, monotonic revisions, and no invented zeros.

The central rule is that an absent stream stays null. Zero is a valid joint
angle and a valid hand channel, so substituting it would show a plausible robot
that is not the one being controlled.
"""
import importlib.util
import json
import math
from pathlib import Path
import threading

import pytest

ROOT = Path(__file__).resolve().parents[2]
VIEWER = ROOT / 'scripts/md_wla_viewer.py'


def load_module():
    specification = importlib.util.spec_from_file_location('md_wla_viewer_module', VIEWER)
    module = importlib.util.module_from_spec(specification)
    specification.loader.exec_module(module)
    return module


def test_a_fresh_store_reports_everything_as_unavailable():
    viewer = load_module()
    snapshot = viewer.ViewerStore().snapshot()
    assert snapshot['body']['q'] is None
    assert snapshot['body']['dq'] is None
    assert snapshot['hands']['measured']['left'] is None
    assert snapshot['hands']['model']['right'] is None
    assert snapshot['token']['frame_index'] is None
    assert snapshot['camera']['available'] is False
    assert snapshot['read_only'] is True


def test_zero_is_preserved_and_missing_stays_missing():
    viewer = load_module()
    store = viewer.ViewerStore()
    store.update(body_q=[0.0] * 29, hand_measured={'left': [0.0] * 6, 'right': None})
    snapshot = store.snapshot()
    assert snapshot['body']['q'][0] == 0.0
    assert snapshot['hands']['measured']['left'] == [0.0] * 6
    assert snapshot['hands']['measured']['right'] is None


def test_a_wrong_width_vector_is_refused_rather_than_padded():
    viewer = load_module()
    store = viewer.ViewerStore()
    store.update(body_q=[0.1] * 28)
    assert store.snapshot()['body']['q'] is None
    store.update(body_q=[0.1] * 30)
    assert store.snapshot()['body']['q'] is None


def test_non_finite_values_are_not_rendered_as_numbers():
    viewer = load_module()
    store = viewer.ViewerStore()
    store.update(body_q=[float('nan')] + [0.0] * 28)
    assert store.snapshot()['body']['q'] is None
    store.update(hand_measured={'left': [0.1, 0.2, 0.3, 0.4, 0.5, float('inf')],
                                'right': [0.0] * 6})
    assert store.snapshot()['hands']['measured']['left'] is None


def test_revisions_increase_and_history_is_ordered():
    viewer = load_module()
    store = viewer.ViewerStore()
    for step in range(5):
        store.update(body_q=[float(step)] * 29)
    assert store.snapshot()['revision'] == 5
    history = store.history()
    assert [row['seq'] for row in history['rows']] == [1, 2, 3, 4, 5]
    assert history['rows'][3]['q'][0] == 3.0


def test_history_is_bounded_and_drops_the_oldest_rows():
    viewer = load_module()
    store = viewer.ViewerStore(history_rows=4)
    for step in range(10):
        store.update(body_q=[float(step)] * 29)
    history = store.history()
    assert len(history['rows']) == 4
    assert [row['q'][0] for row in history['rows']] == [6.0, 7.0, 8.0, 9.0]
    assert history['cursor'] == 10


def test_history_after_cursor_returns_only_new_rows():
    viewer = load_module()
    store = viewer.ViewerStore()
    for step in range(3):
        store.update(body_q=[float(step)] * 29)
    newer = store.history(after=2)
    assert [row['seq'] for row in newer['rows']] == [3]


def test_a_sample_without_body_positions_adds_no_history_row():
    viewer = load_module()
    store = viewer.ViewerStore()
    store.update(hand_measured={'left': [0.0] * 6, 'right': [0.0] * 6})
    assert store.history()['rows'] == []


def test_capped_history_pages_do_not_skip_rows_and_reset_after_restart():
    viewer = load_module()
    store = viewer.ViewerStore(history_rows=3000)
    for step in range(3000):
        store.update(body_q=[float(step)] * 29)
    cursor, sequences = 0, []
    while cursor < 3000:
        page = store.history(cursor, limit=viewer.MAX_HISTORY_PAGE_ROWS)
        assert 0 < len(page['rows']) <= 128
        assert page['reset'] is False
        cursor = page['cursor']
        sequences.extend(row['seq'] for row in page['rows'])
    assert sequences == list(range(1, 3001))
    assert store.history(cursor, limit=128)['rows'] == []
    restarted = viewer.ViewerStore()
    restarted.update(body_q=[1.0] * 29)
    page = restarted.history(cursor, limit=128)
    assert page['reset'] is True
    assert page['cursor'] == 1 and len(page['rows']) == 1


def test_snapshot_is_a_copy_that_callers_cannot_mutate():
    viewer = load_module()
    store = viewer.ViewerStore()
    store.update(body_q=[0.25] * 29)
    snapshot = store.snapshot()
    snapshot['body']['q'][0] = 99.0
    assert store.snapshot()['body']['q'][0] == 0.25


def test_camera_is_held_rather_than_re_encoded():
    viewer = load_module()
    store = viewer.ViewerStore()
    payload = b'\xff\xd8looks-like-a-jpeg\xff\xd9'
    store.set_camera(payload, frame_number=7)
    held, content_type, frame = store.camera()
    assert held == payload
    assert content_type == 'image/jpeg'
    assert frame == 7
    store.set_camera(b'')
    assert store.camera()[0] == payload


def test_a_stale_stream_reports_its_age_without_becoming_zero():
    viewer = load_module()
    store = viewer.ViewerStore()
    store.update(ages={'body_ms': 850.0}, body_q=[0.0] * 29)
    assert store.snapshot()['body']['age_ms'] == 850.0
    store.update(body_q=[0.0] * 29)
    assert store.snapshot()['body']['age_ms'] is None


def test_counters_survive_a_sample_that_has_no_streams():
    viewer = load_module()
    store = viewer.ViewerStore()
    store.update(published_body_packets=12, discarded_expired_rows=3)
    status = store.snapshot()['status']
    assert status['published_body_packets'] == 12
    assert status['discarded_expired_rows'] == 3
    assert status['body_state'] is None


def test_concurrent_writes_and_reads_never_observe_a_torn_snapshot():
    viewer = load_module()
    store = viewer.ViewerStore(history_rows=64)
    stop = threading.Event()
    failures = []

    def writer():
        step = 0
        while not stop.is_set() and step < 400:
            store.update(body_q=[step * 0.001] * 29,
                         hand_measured={'left': [0.0] * 6, 'right': [0.0] * 6})
            step += 1

    def reader():
        for _ in range(400):
            snapshot = store.snapshot()
            if snapshot['body']['q'] is None:
                continue
            values = snapshot['body']['q']
            if len(set(values)) != 1:
                failures.append('torn vector')
            if snapshot['hands']['measured']['left'] != [0.0] * 6:
                failures.append('mixed sample')

    threads = [threading.Thread(target=writer), threading.Thread(target=reader),
               threading.Thread(target=reader)]
    for thread in threads:
        thread.start()
    for thread in threads[:1]:
        thread.join()
    stop.set()
    for thread in threads[1:]:
        thread.join()
    assert failures == []


def test_default_port_is_the_policy_port_plus_one_thousand():
    viewer = load_module()
    assert viewer.default_port(8848) == 9848
    assert viewer.default_port(18077) == 19077
    assert viewer.default_port(65000) is None
    assert viewer.default_port('not a port') is None


def test_the_store_reports_which_mode_it_is_in():
    viewer = load_module()
    assert viewer.ViewerStore().snapshot()['mode'] == 'live'
    assert viewer.ViewerStore(mode='demo').snapshot()['mode'] == 'demo'
    with pytest.raises(ValueError):
        viewer.ViewerStore(mode='guess')


def test_an_empty_page_can_tell_that_no_body_sample_arrived():
    """A blank canvas must be explainable: demo-not-yet vs no-measurement."""
    viewer = load_module()
    store = viewer.ViewerStore(mode='demo')
    assert store.snapshot()['has_body'] is False
    store.update(body_q=[0.0] * 29)
    snapshot = store.snapshot()
    assert snapshot['has_body'] is True
    assert snapshot['mode'] == 'demo'


def test_a_hand_only_sample_still_reports_no_body():
    viewer = load_module()
    store = viewer.ViewerStore()
    store.update(hand_measured={'left': [0.0] * 6, 'right': [0.0] * 6})
    assert store.snapshot()['has_body'] is False
