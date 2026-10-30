#!/usr/bin/env python3
"""Prepare a self-contained dataset replay package from an immutable raw capture.

Runs where the raw capture, the derived 30 Hz training view and the installed
training package all exist (for example the H100 that holds the dataset). The
result is ``plan.json`` plus the episode's ego video, small enough to copy to the
replay host; that host then needs neither PyArrow nor the training reader.

Three subcommands, each writing something new and never overwriting:

* ``inspect``  inventory and provenance of a raw capture, plus the decoder
  identity question that decides whether hardware replay can ever be allowed.
* ``view``     publish the training-owned 30 Hz view (no reimplementation here).
* ``plan``     extract one episode window: recorded ground truth at its original
  cadence, and the 30 Hz anchors with the exact history rows a training sample
  would use. ``--verify-training-loader`` compares that selection against the
  installed reader's own answer.

Nothing in this tool contacts a model, a robot or the network.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import shutil
import sys
import time

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from md_wla_dataset_source import (HISTORY_OFFSETS_NS, PLAN_SCHEMA, RAW_STATE_WIDTH,
                                   ReplayError, _find_decoder_identity, sha256_file)

TOKEN_WIDTH = 64
HANDS_PER_SIDE = 6
CHANNEL_WIDTH = HANDS_PER_SIDE * 2
VALID_STEPS = 30


def _read_json(path):
    with Path(path).open('rb') as stream:
        return json.loads(stream.read())


def _write_new(path, payload):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('x', encoding='utf-8') as stream:
        json.dump(payload, stream, indent=2, ensure_ascii=False, allow_nan=False)
        stream.write('\n')


def _episode_records(raw_root):
    lines = (Path(raw_root) / 'meta/episodes.jsonl').read_text().splitlines()
    return [json.loads(line) for line in lines if line.strip()]


def _raw_paths(info, episode_index):
    substitutions = {'episode_index': episode_index,
                     'episode_chunk': episode_index // info.get('chunks_size', 1000),
                     'video_key': 'observation.images.ego_view'}
    return (info.get('data_path',
                     'data/chunk-{episode_chunk:03d}/episode_{episode_index:06d}.parquet'
                     ).format(**substitutions),
            info.get('video_path',
                     'videos/chunk-{episode_chunk:03d}/{video_key}/'
                     'episode_{episode_index:06d}.mp4').format(**substitutions))


def inspect(args):
    """Summarize a raw capture without converting or writing anything."""
    raw = Path(args.raw).resolve()
    info = _read_json(raw / 'meta/info.json')
    records = _episode_records(raw)
    tasks = [json.loads(line) for line in
             (raw / 'meta/tasks.jsonl').read_text().splitlines() if line.strip()]
    lineages = {}
    for record in records:
        path = raw / f"sidecars/revo2/episodes/episode_{record['episode_index']:06d}.json"
        lineages[record['episode_index']] = _read_json(path)
    first = lineages[records[0]['episode_index']]
    code = (first.get('capture_context', {}).get('document', {}).get('code', {})
            if isinstance(first.get('capture_context'), dict) else {})
    decoder = _find_decoder_identity(first)
    report = {
        'schema': 'md_wla.dataset_replay.inspect.v1',
        'raw_root': str(raw),
        'codebase_version': info.get('codebase_version'),
        'robot_type': info.get('robot_type'),
        'fps': info.get('fps'),
        'episodes': len(records),
        'total_frames': info.get('total_frames'),
        'capture_episode_layout': info.get('capture_episode_layout'),
        'capture_camera_layout': info.get('capture_camera_layout'),
        'training_reader_contract': info.get('training_reader_contract'),
        'tasks': [task.get('task') for task in tasks],
        'features': sorted(name for name in info.get('features', {})
                           if name.startswith('action.') or name == 'observation.state'),
        'capture_evidence': {
            'capture_session_ids': sorted({lineage.get('capture_session_id')
                                           for lineage in lineages.values()}),
            'sonic_commit': code.get('sonic_commit'),
            'revo2_commit': code.get('revo2_commit'),
            'source_manifest_sha256': first.get('source_manifest_sha256'),
        },
        'decoder_identity': {
            'status': 'recorded' if decoder else 'unresolved',
            'capture_decoder_sha256': decoder[0] if decoder else None,
            'location': decoder[1] if decoder else None,
            'note': ('capture records no SONIC decoder SHA-256; hardware replay stays '
                     'refused until --decoder-evidence names one'
                     if not decoder else 'capture names a decoder; compare it with the '
                                         'bundle and the installed payload'),
        },
        'hardware_replay': 'refused until capture, bundle and payload name one decoder',
    }
    print(json.dumps(report, indent=2))
    return report


def build_view(args):
    """Publish the training-owned 30 Hz view; never reimplement its selection."""
    from md_wla.data.revo2_prepare import prepare_revo2_view

    output = Path(args.output).resolve()
    manifest = prepare_revo2_view(
        Path(args.raw).resolve(), output,
        annotations_root=Path(args.annotations).resolve() if args.annotations else None,
        holdout_fraction=0.0,
        include_results=tuple(args.include_result),
        max_gap_s=args.max_gap_s,
        dataset_id=args.dataset_id)
    print(json.dumps({
        'schema': 'md_wla.dataset_replay.view.v1',
        'view_root': str(output),
        'manifest_hash': manifest['manifest_hash'],
        'episodes': len(manifest['episodes']),
        'excluded': manifest['excluded'],
        'include_results': manifest['include_results'],
        'normalization_note': 'the view refits training statistics; deployment inference '
                              'still normalizes with the selected bundle descriptor',
    }, indent=2))
    return manifest


def _episode_view(view_root, raw_episode_index):
    manifest = _read_json(Path(view_root) / 'meta/revo2_view.json')
    candidates = [record for record in manifest['episodes']
                  if record.get('raw_episode_index') == raw_episode_index]
    if not candidates:
        available = sorted({record.get('raw_episode_index')
                            for record in manifest['episodes']})
        raise ReplayError(f'the view has no episode for raw index {raw_episode_index}; '
                          f'available: {available}')
    return manifest, candidates


def _history_rows(ticks, grid, anchor):
    """The training reader's causal four-frame selection.

    ``Revo2NativeDataset.__getitem__`` takes the floor of each canonical target
    against the measured capture times, clamped to the anchor. Padding is refused
    rather than repeated, because a fabricated history is a different input.
    """
    targets = grid[anchor] + np.asarray(HISTORY_OFFSETS_NS, dtype=np.int64)
    history = np.searchsorted(ticks[:anchor + 1], targets, side='right') - 1
    if bool(np.any(history < 0)):
        raise ReplayError(f'anchor {anchor} has no full 1.5 s history')
    return history


def _video_index_map(view_columns, rows):
    """Map each view row to the ego-video frame it must display."""
    if 'source.video_frame_index' in view_columns:
        return np.asarray(view_columns['source.video_frame_index'], dtype=np.int64)
    return np.arange(rows, dtype=np.int64)


def _validate_action_columns(view_columns, rows):
    for name, width in (('action.motion_token', TOKEN_WIDTH),
                        ('action.left_revo2', HANDS_PER_SIDE),
                        ('action.right_revo2', HANDS_PER_SIDE),
                        ('control.revo2_channel_actuation_mask', CHANNEL_WIDTH)):
        if name not in view_columns:
            raise ReplayError(f'the view is missing {name}')
        values = np.asarray(view_columns[name], dtype=np.float64)
        if values.shape != (rows, width):
            raise ReplayError(f'unexpected {name} shape {values.shape}')
        if not np.isfinite(values).all():
            raise ReplayError(f'{name} contains a nonfinite value')
    token = np.asarray(view_columns['action.motion_token'], dtype=np.float64)
    if token.min() < -1 or token.max() > 15 / 16:
        raise ReplayError('SONIC tokens are outside the FSQ range')
    for name in ('action.left_revo2', 'action.right_revo2'):
        values = np.asarray(view_columns[name], dtype=np.float64)
        if values.min() < 0 or values.max() > 1:
            raise ReplayError(f'{name} must be SDK-normalized 0..1')


def build_plan(args):
    """Extract one episode window into a replay package."""
    import pyarrow.parquet as pq
    from md_wla.data.revo2_native import legal_anchors

    raw = Path(args.raw).resolve()
    view = Path(args.view).resolve()
    output = Path(args.output).resolve()
    if output.exists():
        raise ReplayError(f'replay package already exists: {output}')
    info = _read_json(raw / 'meta/info.json')
    manifest, candidates = _episode_view(view, args.episode)
    record = (candidates[args.block]
              if 0 <= args.block < len(candidates) else None)
    if record is None:
        raise ReplayError(f'episode {args.episode} has {len(candidates)} view block(s); '
                          f'--block {args.block} does not exist')
    view_columns = pq.read_table(view / record['data_path']).to_pydict()
    raw_path, _ = _raw_paths(info, args.episode)
    raw_columns = pq.read_table(raw / raw_path).to_pydict()
    if 'source.grid_capture_ns' not in view_columns:
        raise ReplayError('the view does not carry measured grid times')

    ticks = np.asarray(view_columns['source.selected_capture_ns'], dtype=np.int64)
    grid = np.asarray(view_columns['source.grid_capture_ns'], dtype=np.int64)
    rows = len(ticks)
    if len(grid) != rows:
        raise ReplayError('view grid and selected tick counts differ')
    _validate_action_columns(view_columns, rows)
    states = np.asarray(view_columns['observation.state'], dtype=np.float64)
    if states.shape != (rows, RAW_STATE_WIDTH) or not np.isfinite(states).all():
        raise ReplayError(f'unexpected view observation.state {states.shape}')
    anchors_all = legal_anchors(view_columns, max_gap_s=manifest['max_gap_s'])
    if len(anchors_all) != record['usable_anchors']:
        raise ReplayError('view legal anchors differ from the manifest; the view is '
                          'inconsistent with the training reader')
    if not anchors_all:
        raise ReplayError('this episode has no full-history anchor')

    raw_ticks = np.asarray(raw_columns['control.capture_monotonic_ns'], dtype=np.int64)
    raw_start_ns = int(raw_ticks[0])
    window_start_ns = raw_start_ns if args.start_s is None else \
        raw_start_ns + int(round(args.start_s * 1e9))
    window_end_ns = int(raw_ticks[-1]) + 1 if args.duration_s is None else \
        min(int(raw_ticks[-1]) + 1, window_start_ns + int(round(args.duration_s * 1e9)))
    if window_end_ns <= window_start_ns:
        raise ReplayError('the requested window is empty')
    selected = [anchor for anchor in anchors_all
                if window_start_ns <= int(grid[anchor]) < window_end_ns]
    if not selected:
        raise ReplayError('the window contains no 30 Hz anchor with a full history')
    stride_ns = int(round(args.anchor_stride_s * 1e9))
    plan_anchors = []
    last_grid = None
    for anchor in selected:
        if last_grid is not None and int(grid[anchor]) - last_grid < stride_ns:
            continue
        last_grid = int(grid[anchor])
        plan_anchors.append(anchor)
    # A window that starts before the first legal anchor would spend that time
    # replaying frames the model can never be asked about. Start both streams at
    # the first anchor instead, and say so in the report.
    requested_start_ns = window_start_ns
    window_start_ns = max(window_start_ns, int(grid[plan_anchors[0]]))
    if window_start_ns != requested_start_ns:
        plan_anchors = [anchor for anchor in plan_anchors if int(grid[anchor])
                        >= window_start_ns]
    in_window = (raw_ticks >= window_start_ns) & (raw_ticks < window_end_ns)
    if not in_window.any():
        raise ReplayError('the requested window contains no recorded control row')
    raw_rows = np.flatnonzero(in_window)
    view_video = _video_index_map(view_columns, rows)
    token = np.asarray(view_columns['action.motion_token'], dtype=np.float64)
    left = np.asarray(view_columns['action.left_revo2'], dtype=np.float64)
    right = np.asarray(view_columns['action.right_revo2'], dtype=np.float64)
    channel = np.asarray(view_columns['control.revo2_channel_actuation_mask'],
                         dtype=np.int64)
    if 'source.grid_action_valid' in view_columns:
        action_valid = np.asarray(view_columns['source.grid_action_valid'],
                                  dtype=np.int64).reshape(-1)
    else:
        action_valid = np.ones(rows, dtype=np.int64)

    anchors = []
    for anchor in plan_anchors:
        if anchor + VALID_STEPS > rows:
            raise ReplayError(f'anchor {anchor} has no 30-row action horizon')
        history = _history_rows(ticks, grid, anchor)
        anchors.append({
            'view_index': int(anchor),
            'grid_ns': int(grid[anchor]),
            'history_times_ns': [int(grid[anchor] + offset)
                                 for offset in HISTORY_OFFSETS_NS],
            'history_view_indices': [int(value) for value in history],
            'history_video_indices': [int(view_video[value]) for value in history],
            'history_state': [[float(value) for value in states[value]]
                              for value in history],
            'motion_token': token[anchor:anchor + VALID_STEPS].tolist(),
            'left_revo2': left[anchor:anchor + VALID_STEPS].tolist(),
            'right_revo2': right[anchor:anchor + VALID_STEPS].tolist(),
            'action_valid': [int(value) for value in
                             action_valid[anchor:anchor + VALID_STEPS]],
            'channel_valid': channel[anchor:anchor + VALID_STEPS].tolist(),
        })

    # Ground truth keeps the original measured cadence, not the 30 Hz view.
    raw_token = np.asarray(raw_columns['action.motion_token'], dtype=np.float64)[raw_rows]
    raw_left = np.asarray(raw_columns['action.left_revo2'], dtype=np.float64)[raw_rows]
    raw_right = np.asarray(raw_columns['action.right_revo2'], dtype=np.float64)[raw_rows]
    raw_channel = np.asarray(raw_columns['control.revo2_channel_actuation_mask'],
                             dtype=np.int64)[raw_rows]
    raw_state = np.asarray(raw_columns['observation.state'], dtype=np.float64)[raw_rows]
    if 'control.motion_token_valid' in raw_columns:
        token_valid = np.asarray(raw_columns['control.motion_token_valid'],
                                 dtype=np.int64).reshape(-1)[raw_rows]
    elif 'action.valid_mask' in raw_columns:
        mask = np.asarray(raw_columns['action.valid_mask'])[raw_rows]
        token_valid = (np.asarray(mask)[:, :TOKEN_WIDTH].min(axis=1) > 0).astype(np.int64)
    else:
        raise ReplayError('the raw capture records no token validity mask')
    if 'control.camera.ego_view.video_frame_index' in raw_columns:
        raw_video = np.asarray(raw_columns['control.camera.ego_view.video_frame_index'],
                               dtype=np.int64).reshape(-1)
    else:
        raw_video = np.arange(len(raw_ticks), dtype=np.int64)
    ground_truth = {
        'times_ns': [int(value) for value in raw_ticks[raw_rows]],
        'video_frame_index': [int(value) for value in raw_video[raw_rows]],
        'motion_token': raw_token.tolist(),
        'left_revo2': raw_left.tolist(),
        'right_revo2': raw_right.tolist(),
        'channel_valid': raw_channel.tolist(),
        'token_valid': [int(value) for value in token_valid],
        'measured_state': raw_state.tolist(),
    }
    lineage = record.get('capture_provenance') or {}
    code = (lineage.get('capture_context', {}).get('document', {}).get('code', {})
            if isinstance(lineage.get('capture_context'), dict) else {})
    decoder = _find_decoder_identity(lineage)
    video_name = 'episode.mp4'
    video_record = {'path': video_name if args.copy_video else None,
                    'source_path': record['video_path'],
                    'sha256': record.get('video_sha256'),
                    'fps': 30}
    plan = {
        'schema': PLAN_SCHEMA,
        'created_at_utc': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
        'dataset': {
            'raw_root': str(raw), 'view_root': str(view),
            'view_manifest_hash': manifest['manifest_hash'],
            'dataset_id': manifest.get('dataset_id'),
            'raw_episode_index': int(args.episode),
            'view_episode_index': int(record['episode_index']),
            'source_episode_id': record['source_episode_id'],
            'capture_session_id': record['capture_session_id'],
            'task': record['task']['instruction'],
            'raw_fps': info.get('fps'), 'view_fps': manifest.get('fps'),
            'window_start_ns': int(window_start_ns),
            'window_end_ns': int(window_end_ns),
            'requested_window_start_ns': int(requested_start_ns),
            'window_recorded_rows': int(len(raw_rows)),
            'window_anchors': len(anchors),
        },
        'provenance': {
            'sonic_commit': code.get('sonic_commit'),
            'revo2_commit': code.get('revo2_commit'),
            'capture_source_manifest_sha256': record.get('capture_provenance', {})
            .get('source_manifest_sha256'),
            'capture_context_sha256': (
                (lineage.get('capture_context') or {}).get('sha256')
                if isinstance(lineage.get('capture_context'), dict) else None),
            'decoder_sha256': decoder[0] if decoder else None,
            'decoder_status': 'recorded' if decoder else 'unresolved',
            'decoder_reason': (f'capture provenance records {decoder[1]}' if decoder else
                               'capture records no SONIC decoder SHA-256; hardware replay '
                               'requires --decoder-evidence'),
            'view_converter_sha256': manifest.get('converter_sha256'),
            'action_sampling': manifest.get('action_sampling'),
        },
        'video': video_record,
        'ground_truth': ground_truth,
        'anchors': anchors,
    }
    output.mkdir(parents=True)
    if args.copy_video:
        shutil.copyfile(view / record['video_path'], output / video_name)
        copied = sha256_file(output / video_name)
        if record.get('video_sha256') and copied != record['video_sha256']:
            raise ReplayError('copied episode video differs from the view manifest hash')
        video_record['sha256'] = copied
    _write_new(output / 'plan.json', plan)
    report = {
        'schema': 'md_wla.dataset_replay.prepare.v1',
        'package': str(output),
        'plan_sha256': sha256_file(output / 'plan.json'),
        'ground_truth_rows': len(raw_rows),
        'anchors': len(anchors),
        'anchor_stride_s': args.anchor_stride_s,
        'window_start_ns': int(window_start_ns),
        'window_end_ns': int(window_end_ns),
        'requested_window_start_ns': int(requested_start_ns),
        'start_shifted_to_first_anchor': bool(window_start_ns != requested_start_ns),
        'decoder': plan['provenance']['decoder_status'],
    }
    if args.verify_training_loader:
        report['training_loader'] = verify_training_loader(
            view, manifest, record, plan_anchors, anchors, limit=args.verify_limit)
    _write_new(output / 'prepare-report.json', report)
    print(json.dumps(report, indent=2))
    return report


def verify_training_loader(view_root, manifest, record, anchor_positions, anchors, *, limit=3):
    """Compare our anchor/history selection with the installed training reader.

    Only the mapping-free parts are compared: which anchor a training index
    resolves to and which four source rows it picks. That is where a silent
    divergence would change the model input.
    """
    from md_wla.data.revo2_native import Revo2NativeDataset

    dataset = Revo2NativeDataset(_path(view_root), split=record['split'])
    records = dataset.records
    position = next(index for index, item in enumerate(records)
                    if item['episode_index'] == record['episode_index'])
    offset = sum(item['usable_anchors'] for item in records[:position])
    checked = []
    for anchor, expected in list(zip(anchor_positions, anchors))[:limit]:
        sample = dataset[offset + int(anchor)]
        indices = sample.source_indices
        if list(indices.selected_frame_indices) != expected['history_view_indices']:
            raise ReplayError(
                f'anchor {anchor}: training reader selected '
                f'{list(indices.selected_frame_indices)}, plan selected '
                f'{expected["history_view_indices"]}')
        if int(indices.frame_index) != expected['view_index']:
            raise ReplayError(f'anchor {anchor}: training anchor index differs')
        if not all(indices.history_valid):
            raise ReplayError(f'anchor {anchor}: training reader marked history invalid')
        if abs(float(indices.anchor_timestamp) - expected['view_index'] / 30.0) > 1e-6:
            raise ReplayError(f'anchor {anchor}: training anchor timestamp differs')
        checked.append({'anchor': int(anchor),
                        'selected_frame_indices': list(indices.selected_frame_indices)})
    return {'status': 'verified', 'anchors_checked': len(checked), 'samples': checked}


def _path(value):
    return Path(value)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    modes = parser.add_subparsers(dest='mode', required=True)

    inspect_parser = modes.add_parser('inspect')
    inspect_parser.add_argument('--raw', type=Path, required=True)

    view_parser = modes.add_parser('view')
    view_parser.add_argument('--raw', type=Path, required=True)
    view_parser.add_argument('--output', type=Path, required=True,
                             help='new directory for the immutable 30 Hz view')
    view_parser.add_argument('--annotations', type=Path)
    view_parser.add_argument('--include-result', action='append',
                             choices=('success', 'failure', 'unknown'),
                             default=None,
                             help='repeatable; defaults to success, failure and unknown')
    view_parser.add_argument('--max-gap-s', type=float, default=0.08)
    view_parser.add_argument('--dataset-id', default='g1_revo2_native_v1')

    plan_parser = modes.add_parser('plan')
    plan_parser.add_argument('--raw', type=Path, required=True)
    plan_parser.add_argument('--view', type=Path, required=True)
    plan_parser.add_argument('--episode', type=int, required=True,
                             help='raw episode_index, not the view episode_index')
    plan_parser.add_argument('--block', type=int, default=0,
                             help='view block when one raw episode produced several')
    plan_parser.add_argument('--output', type=Path, required=True,
                             help='new replay package directory')
    plan_parser.add_argument('--start-s', type=float)
    plan_parser.add_argument('--duration-s', type=float)
    plan_parser.add_argument('--anchor-stride-s', type=float, default=1.0)
    plan_parser.add_argument('--no-copy-video', dest='copy_video', action='store_false')
    plan_parser.add_argument('--verify-training-loader', action='store_true')
    plan_parser.add_argument('--verify-limit', type=int, default=3)

    args = parser.parse_args(argv)
    if args.mode == 'inspect':
        inspect(args)
        return 0
    if args.mode == 'view':
        if args.include_result is None:
            args.include_result = ['success', 'failure', 'unknown']
        build_view(args)
        return 0
    if args.anchor_stride_s <= 0:
        raise SystemExit('--anchor-stride-s must be positive')
    build_plan(args)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
