#!/usr/bin/env python3
"""Turn the controller's own CSV logs into a viewer replay timeline.

The native controller writes one CSV per signal when started with
``--enable-csv-logs --logs-dir <path>``. These are distinct signals:

    q.csv       measured body joint positions, 29 per tick
    action.csv  raw decoder action in policy order, 29 per tick (not radians)

Raw decoder actions need the exact controller permutation, scale and default
angles to become joint targets. This converter preserves those raw values and
does not authorize them for FK. Live body_targets telemetry already supplies
absolute hardware-order radians and avoids this ambiguity.

Rows are aligned on the ``index`` column, which both files write per control
tick, so no interpolation or nearest-neighbour matching enters the payload.

Nothing here opens a device or starts a process; it reads CSVs and writes JSON.
"""
from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path
import sys

BODY_JOINTS = 29
HAND_CHANNELS = 6
METADATA_COLUMNS = ('index', 'time_ms', 'time_realtime_ms', 'time_monotonic_ms',
                    'ros_timestamp')


class ReplayError(ValueError):
    """A log directory cannot produce a faithful replay."""


def fail(message):
    raise ReplayError(message)


def read_signal(path, prefix, width, *, required=True):
    """Read one CSV sink into ``{index: [values]}`` and its time column.

    The native writer emits ``index,time_*,<prefix>_0..<prefix>_N-1``, so the
    columns are located by header name rather than by position.
    """
    path = Path(path)
    if not path.is_file():
        if required:
            fail(f'missing log file: {path}')
        return None, None
    with path.open(newline='') as stream:
        reader = csv.reader(stream)
        try:
            header = next(reader)
        except StopIteration:
            fail(f'{path.name} is empty')
        for column in METADATA_COLUMNS:
            if column not in header:
                fail(f'{path.name} has no {column!r} column; is this a controller log?')
        value_columns = [f'{prefix}_{index}' for index in range(width)]
        missing = [name for name in value_columns if name not in header]
        if missing:
            fail(f'{path.name} is missing columns {missing[:5]} (expected {prefix}_0..'
                 f'{prefix}_{width - 1}); pass the prefix explicitly for other signals')
        positions = [header.index(name) for name in value_columns]
        index_at, time_at = header.index('index'), header.index('time_ms')
        values, times = {}, {}
        for row in reader:
            if not row:
                continue
            try:
                tick = int(row[index_at])
                stamp = float(row[time_at])
                numbers = [float(row[position]) for position in positions]
            except (ValueError, IndexError) as error:
                fail(f'{path.name} has an unreadable row: {error}')
            if tick in values:
                fail(f'{path.name} repeats tick {tick}')
            values[tick], times[tick] = numbers, stamp
    if not values:
        fail(f'{path.name} has a header but no rows')
    return values, times


def ordered(values, times):
    ticks = sorted(values)
    return ticks, [times[tick] for tick in ticks]


def build(logs, *, hand_left='left_hand_q', hand_right='right_hand_q',
          hand_model_left='left_hand_act', hand_model_right='right_hand_act'):
    """Combine the available signals into one timeline, or refuse to guess."""
    measured, times = read_signal(Path(logs) / 'q.csv', 'q', BODY_JOINTS)
    # Check existence first so a missing file gets an actionable message rather
    # than a bare path: this one is easy to forget when starting the controller.
    model, model_times = read_signal(Path(logs) / 'action.csv', 'act', BODY_JOINTS,
                                     required=False)
    if model is None:
        fail('action.csv is required: it carries the raw decoder action. Start the '
             'controller with --enable-csv-logs to record it.')

    # The body comparison is only honest when both files describe the same ticks.
    common = sorted(set(measured) & set(model))
    if not common:
        fail('q.csv and action.csv share no index; they are not from the same run')
    missing_measured = len(model) - len(common)
    if missing_measured:
        print(f'warning: {missing_measured} action ticks have no measured row and are '
              'skipped rather than paired with a neighbour', file=sys.stderr)

    hands = {}
    for name, prefix in (('hand_measured_left', hand_left),
                         ('hand_measured_right', hand_right),
                         ('hand_model_left', hand_model_left),
                         ('hand_model_right', hand_model_right)):
        try:
            values, _ = read_signal(Path(logs) / f'{prefix}.csv', prefix, HAND_CHANNELS,
                                    required=False)
        except ReplayError as error:
            print(f'warning: {error}; that hand stream stays unavailable', file=sys.stderr)
            values = None
        hands[name] = values

    rows = []
    for tick in common:
        row = {'i': tick, 't': times[tick],
               'q': [round(value, 6) for value in measured[tick]],
               'm': [round(value, 6) for value in model[tick]]}
        for name, values in hands.items():
            if values is not None and tick in values:
                row[name] = [round(value, 6) for value in values[tick]]
        rows.append(row)

    # A replay that starts mid-motion is fine; a replay with a constant target is
    # almost always a logging mistake, so report the ranges instead of hiding them.
    def spread(axis):
        low = min(min(row[axis]) for row in rows)
        high = max(max(row[axis]) for row in rows)
        return round(high - low, 4)

    return {
        'schema': 'md_wla.viewer_replay.v1',
        'source': {
            'logs': str(Path(logs).resolve()),
            'measured': 'q.csv (robot feedback)',
            'model': 'action.csv (decoder action on the robot)',
            'hand_measured': hand_left + '.csv / ' + hand_right + '.csv',
            'hand_model': hand_model_left + '.csv / ' + hand_model_right + '.csv',
            'alignment': 'shared index column, no interpolation',
            'robot_command_sockets': 0,
        },
        'body_joints': BODY_JOINTS,
        'body_model_representation': 'raw_decoder_action_policy_order',
        'ticks': len(rows),
        'duration_s': round((rows[-1]['t'] - rows[0]['t']) / 1000.0, 3),
        'measured_spread': spread('q'),
        'model_spread': spread('m'),
        'rows': rows,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--logs', type=Path, required=True,
                        help='directory containing q.csv and action.csv')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--hand-left', default='left_hand_q')
    parser.add_argument('--hand-right', default='right_hand_q')
    parser.add_argument('--hand-model-left', default='left_hand_act')
    parser.add_argument('--hand-model-right', default='right_hand_act')
    args = parser.parse_args(argv)
    if not args.logs.is_dir():
        parser.error(f'--logs is not a directory: {args.logs}')
    if args.output.exists():
        parser.error('--output already exists; choose a new path')
    try:
        payload = build(args.logs, hand_left=args.hand_left, hand_right=args.hand_right,
                        hand_model_left=args.hand_model_left,
                        hand_model_right=args.hand_model_right)
    except ReplayError as error:
        raise SystemExit('replay refused: ' + str(error))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(payload, separators=(',', ':')) + '\n')
    summary = {'output': str(args.output)}
    summary.update({key: payload[key] for key in
                    ('ticks', 'duration_s', 'measured_spread', 'model_spread')})
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
