"""CSV replay must distinguish policy actions from absolute joint targets."""
from pathlib import Path
import importlib.util
import json
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
PREPARE = ROOT / 'src/md_wla_deploy_kit/prepare_viewer_replay.py'
sys.path.insert(0, str(ROOT / 'scripts'))

HEADER = 'index,time_ms,time_realtime_ms,time_monotonic_ms,ros_timestamp'


def load_prepare():
    specification = importlib.util.spec_from_file_location('prepare_viewer_replay', PREPARE)
    module = importlib.util.module_from_spec(specification)
    specification.loader.exec_module(module)
    return module


def write_signal(path, prefix, ticks, width, *, offset=0.0, start_ms=1000.0):
    """Write one CSV in the native writer's own column order."""
    columns = [f'{prefix}_{index}' for index in range(width)]
    lines = [','.join([HEADER] + columns)]
    for row, tick in enumerate(ticks):
        values = [str(tick * 0.01 + offset + index * 0.001) for index in range(width)]
        stamp = start_ms + row * 20.0
        lines.append(','.join([str(tick), f'{stamp:.3f}', f'{stamp:.3f}',
                               f'{stamp:.3f}', '0.0'] + values))
    path.write_text('\n'.join(lines) + '\n')


def test_the_two_body_streams_are_aligned_on_the_index_column(tmp_path):
    prepare = load_prepare()
    write_signal(tmp_path / 'q.csv', 'q', list(range(5)), 29, offset=0.0)
    write_signal(tmp_path / 'action.csv', 'act', list(range(5)), 29, offset=0.5)
    payload = prepare.build(tmp_path)
    assert payload['schema'] == 'md_wla.viewer_replay.v1'
    assert payload['ticks'] == 5
    assert [row['i'] for row in payload['rows']] == [0, 1, 2, 3, 4]
    # Measured and model must stay distinguishable, not merged.
    assert payload['rows'][2]['q'][0] == pytest.approx(0.02)
    assert payload['rows'][2]['m'][0] == pytest.approx(0.52)
    assert payload['model_spread'] > 0


def test_ticks_missing_from_either_file_are_dropped_not_interpolated(tmp_path):
    prepare = load_prepare()
    write_signal(tmp_path / 'q.csv', 'q', [0, 1, 2, 3], 29)
    write_signal(tmp_path / 'action.csv', 'act', [0, 2, 3, 9], 29, offset=1.0)
    payload = prepare.build(tmp_path)
    # Tick 1 has no action and tick 9 has no measurement: both are skipped.
    assert [row['i'] for row in payload['rows']] == [0, 2, 3]


def test_a_missing_action_csv_is_refused_with_the_reason(tmp_path):
    prepare = load_prepare()
    write_signal(tmp_path / 'q.csv', 'q', [0, 1], 29)
    with pytest.raises(prepare.ReplayError, match='action.csv is required'):
        prepare.build(tmp_path)


def test_a_csv_without_the_controller_columns_is_refused(tmp_path):
    prepare = load_prepare()
    (tmp_path / 'q.csv').write_text('a,b,c\n1,2,3\n')
    (tmp_path / 'action.csv').write_text('a,b,c\n1,2,3\n')
    with pytest.raises(prepare.ReplayError, match='controller log'):
        prepare.build(tmp_path)


def test_a_short_value_column_set_is_refused(tmp_path):
    prepare = load_prepare()
    write_signal(tmp_path / 'q.csv', 'q', [0, 1], 28)   # wrong width
    write_signal(tmp_path / 'action.csv', 'act', [0, 1], 29)
    with pytest.raises(prepare.ReplayError, match='missing columns'):
        prepare.build(tmp_path)


def test_a_repeated_index_is_refused(tmp_path):
    prepare = load_prepare()
    write_signal(tmp_path / 'q.csv', 'q', [0, 1], 29)
    lines = (tmp_path / 'q.csv').read_text().splitlines()
    (tmp_path / 'q.csv').write_text('\n'.join(lines + [lines[-1]]) + '\n')
    write_signal(tmp_path / 'action.csv', 'act', [0, 1], 29)
    with pytest.raises(prepare.ReplayError, match='repeats tick'):
        prepare.build(tmp_path)


def test_hand_streams_are_optional_and_absent_ones_stay_absent(tmp_path):
    prepare = load_prepare()
    write_signal(tmp_path / 'q.csv', 'q', [0, 1], 29)
    write_signal(tmp_path / 'action.csv', 'act', [0, 1], 29)
    payload = prepare.build(tmp_path)
    assert 'hand_measured_left' not in payload['rows'][0]
    write_signal(tmp_path / 'left_hand_q.csv', 'left_hand_q', [0, 1], 6, offset=0.2)
    payload = prepare.build(tmp_path)
    assert payload['rows'][0]['hand_measured_left'][0] == pytest.approx(0.2)


def test_the_replay_feed_publishes_both_body_poses():
    import threading
    from md_wla_viewer import ViewerStore, replay_feed

    timeline = {'schema': 'md_wla.viewer_replay.v1', 'ticks': 2, 'duration_s': 0.02,
                'body_model_representation': 'absolute_joint_radians_hardware_order',
                'rows': [
                    {'i': 0, 't': 0.0, 'q': [0.1] * 29, 'm': [0.9] * 29},
                    {'i': 1, 't': 20.0, 'q': [0.2] * 29, 'm': [0.8] * 29},
                ]}
    store = ViewerStore(mode='replay')
    stop = threading.Event()
    worker = threading.Thread(target=replay_feed,
                              kwargs={'store': store, 'timeline': timeline,
                                      'stop': stop, 'loop': False})
    worker.start()
    worker.join(timeout=3.0)
    snapshot = store.snapshot()
    assert snapshot['mode'] == 'replay'
    assert snapshot['body']['q'] == pytest.approx([0.2] * 29)
    assert snapshot['body']['model_q'] == pytest.approx([0.8] * 29)
    assert snapshot['replay']['tick'] == 1
    assert snapshot['replay']['ticks'] == 2


def test_legacy_raw_decoder_actions_are_not_rendered_as_radians():
    import threading
    from md_wla_viewer import ViewerStore, replay_feed

    timeline = {'rows': [{'i': 0, 't': 0.0, 'q': [0.1] * 29, 'm': [9.0] * 29}]}
    store = ViewerStore(mode='replay')
    replay_feed(store, timeline, threading.Event(), loop=False)
    assert store.snapshot()['body']['q'] == [0.1] * 29
    assert store.snapshot()['body']['model_q'] is None


def test_a_live_sample_never_invents_a_model_body_target():
    from md_wla_viewer import ViewerStore

    store = ViewerStore()
    store.update(body_q=[0.1] * 29)
    assert store.snapshot()['body']['model_q'] is None
    assert store.snapshot()['replay'] is None


def test_the_page_offers_a_body_model_overlay_only_when_data_exists():
    page = (ROOT / 'scripts/viewer_static/index.html').read_text()
    assert 'id="show-body-model"' in page
    assert 'id="show-body-commanded"' in page
    app = (ROOT / 'scripts/viewer_static/app.mjs').read_text()
    assert 'bodyModel' in app
    assert 'snapshot?.body?.model_q' in app
    assert 'ROBOT LOG REPLAY' in app
    # The overlay must share parsed geometry instead of downloading it twice.
    assert 'geometries: state.body.geometries' in app
