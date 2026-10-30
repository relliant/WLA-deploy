#!/usr/bin/env python3
"""Validated Revo2 dataset replay input: plan loading, ground truth, scoring.

A replay plan is produced off-line by ``prepare_revo2_replay.py`` on a host that
has the immutable raw capture, the derived 30 Hz training view and the installed
training package. It is a plain JSON document plus the episode's ego video, so
the replay host never needs the dataset, PyArrow or the training reader.

This module is the single place that decides what a plan must contain. It never
decodes video, opens a socket or talks to the model service; it only validates
numbers and provenance so the runtime can rely on them.

Three results are kept strictly apart and must never be merged into one verdict:

* deployment parity - does the served model reproduce the training-side forward?
  Not measurable here; ``capture`` reports it as unverified unless a reference
  environment is supplied.
* prediction quality - how far the model's tokens and hand targets are from the
  recorded demonstration. Reported as errors, never as task success.
* physical execution - needs native target telemetry and the robot's own
  feedback. A token, a DDS write and an actuator position are different things.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import math
from pathlib import Path
import sys

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from md_wla_plan_bridge import BridgeError, read_json

PLAN_SCHEMA = 'md_wla.dataset_replay.plan.v1'
EVIDENCE_SCHEMA = 'md_wla.replay.decoder_evidence.v1'

TOKEN_WIDTH = 64
HANDS_PER_SIDE = 6
BODY_WIDTH = 29
RAW_STATE_WIDTH = 41
SOURCE_ACTION_WIDTH = TOKEN_WIDTH + HANDS_PER_SIDE * 2
HISTORY_FRAMES = 4
# The training loader's canonical history targets, in nanoseconds before anchor.
HISTORY_OFFSETS_NS = (-1_500_000_000, -1_000_000_000, -500_000_000, 0)
VALID_STEPS = 30
# SONIC FSQ tokens live in this closed range; anything else is not a token.
TOKEN_MIN = -1.0
TOKEN_MAX = 15 / 16
MAX_PLAN_BYTES = 256 * 1024 * 1024


class ReplayError(BridgeError):
    """A replay input or state that must stop the run, not be repaired."""


def _identity(value, name, *, digest=False):
    if not isinstance(value, str) or not value or len(value) > 256:
        raise ReplayError(f'invalid {name}')
    if digest and (len(value) != 64 or any(c not in '0123456789abcdef' for c in value)):
        raise ReplayError(f'{name} must be a SHA-256')
    return value


def _matrix(value, shape, name, *, low=None, high=None, dtype=np.float64):
    """Copy a JSON matrix into an ndarray and refuse anything ambiguous."""
    try:
        array = np.asarray(value, dtype=dtype)
    except (TypeError, ValueError) as error:
        raise ReplayError(f'{name} is not a numeric matrix') from error
    if array.shape != shape:
        raise ReplayError(f'{name} must have shape {list(shape)}, got {list(array.shape)}')
    if not np.isfinite(array).all():
        raise ReplayError(f'{name} contains a nonfinite value')
    if low is not None and bool(np.any(array < low)):
        raise ReplayError(f'{name} has a value below {low}')
    if high is not None and bool(np.any(array > high)):
        raise ReplayError(f'{name} has a value above {high}')
    return array


def _vector(value, length, name, *, kind=int, low=None, high=None, dtype=None):
    try:
        array = np.asarray(value, dtype=dtype or kind)
    except (TypeError, ValueError) as error:
        raise ReplayError(f'{name} is not a numeric vector') from error
    if array.shape != (length,):
        raise ReplayError(f'{name} must have length {length}, got {array.shape}')
    if low is not None and bool(np.any(array < low)):
        raise ReplayError(f'{name} has a value below {low}')
    if high is not None and bool(np.any(array > high)):
        raise ReplayError(f'{name} has a value above {high}')
    return array


def _monotonic(times, name):
    if len(times) < 2:
        return
    if bool(np.any(np.diff(times) <= 0)):
        raise ReplayError(f'{name} must strictly increase')


@dataclass(frozen=True)
class GroundTruth:
    """One measured sample per recorded control row of the selected window."""

    times_ns: np.ndarray
    video_frame_index: np.ndarray
    motion_token: np.ndarray
    left: np.ndarray
    right: np.ndarray
    channel_valid: np.ndarray
    token_valid: np.ndarray
    measured_state: np.ndarray

    @property
    def rows(self):
        return len(self.times_ns)

    def source_action(self, index):
        return np.concatenate((self.motion_token[index], self.left[index], self.right[index]))

    def valid_mask(self, index, steps=1):
        """Which of the 76 source slots may be compared for these rows."""
        rows = min(steps, self.rows - index)
        hands = np.asarray(self.channel_valid[index:index + rows], dtype=bool)
        mask = np.ones((rows, SOURCE_ACTION_WIDTH), dtype=bool)
        mask[:, TOKEN_WIDTH:] = hands
        mask &= np.asarray(self.token_valid[index:index + rows], dtype=bool)[:, None]
        return mask

    def window(self, start_ns, end_ns):
        """Rows inside [start_ns, end_ns); never interpolate or pad."""
        keep = (self.times_ns >= start_ns) & (self.times_ns < end_ns)
        if not keep.any():
            raise ReplayError('the selected window contains no measured ground-truth row')
        indices = np.flatnonzero(keep)
        return GroundTruth(self.times_ns[keep], self.video_frame_index[keep],
                           self.motion_token[indices], self.left[indices],
                           self.right[indices], self.channel_valid[indices],
                           self.token_valid[indices], self.measured_state[indices])


@dataclass(frozen=True)
class ReplayAnchor:
    """One 30 Hz planning anchor taken directly from the training view.

    ``history_state`` holds the four causal raw_state41 rows the training reader
    would have produced, and ``history_video_indices`` the exact ego-video frames.
    """

    index: int
    view_index: int
    grid_ns: int
    history_times_ns: np.ndarray
    # View row of each causal history frame, as the training reader selects it.
    history_view_indices: np.ndarray
    history_state: np.ndarray
    # Actual ego-video frame for each history entry (identical to the view row
    # when the view indexes the original native video).
    history_video_indices: np.ndarray
    motion_token: np.ndarray
    left: np.ndarray
    right: np.ndarray
    action_valid: np.ndarray
    channel_valid: np.ndarray

    def expected(self):
        return np.concatenate((self.motion_token, self.left, self.right), axis=1)

    def valid_mask(self):
        mask = np.ones((VALID_STEPS, SOURCE_ACTION_WIDTH), dtype=bool)
        mask[:, TOKEN_WIDTH:] = np.asarray(self.channel_valid, dtype=bool)
        mask &= np.asarray(self.action_valid, dtype=bool)[:, None]
        return mask


@dataclass(frozen=True)
class ReplayPlan:
    path: Path
    document: dict
    dataset: dict
    provenance: dict
    video: dict
    ground_truth: GroundTruth
    anchors: tuple
    plan_sha256: str
    root: Path = field(default=None)

    @property
    def task(self):
        return self.dataset['task']

    @property
    def start_body_radians(self):
        """Measured body pose at the first recorded row; a safety comparison only."""
        return np.asarray(self.ground_truth.measured_state[0, :BODY_WIDTH], dtype=np.float64)

    @property
    def dataset_start_ns(self):
        return int(self.dataset['window_start_ns'])

    @property
    def dataset_end_ns(self):
        return int(self.dataset['window_end_ns'])

    def video_path(self):
        if self.root is None or not self.video.get('path'):
            raise ReplayError('the replay package has no episode video')
        return self.root / self.video['path']

    def anchor_for_request(self, request_id):
        for anchor in self.anchors:
            if f'-a{anchor.index:06d}' in request_id:
                return anchor
        return None

    def as_record(self):
        return {
            'schema': PLAN_SCHEMA,
            'plan_sha256': self.plan_sha256,
            'dataset': self.dataset,
            'provenance': self.provenance,
            'video': self.video,
            'ground_truth_rows': self.ground_truth.rows,
            'anchors': len(self.anchors),
        }


def load_replay_plan(path):
    """Read and fully validate one replay package plan; refuse anything else."""
    path = Path(path)
    if path.is_dir():
        path = path / 'plan.json'
    if not path.is_file() or path.is_symlink():
        raise ReplayError(f'replay plan must be a regular file: {path}')
    if path.stat().st_size > MAX_PLAN_BYTES:
        raise ReplayError('replay plan exceeds the byte limit')
    try:
        document = read_json(path)
    except BridgeError as error:
        raise ReplayError(f'replay plan is not strict JSON: {error}') from error
    if document.get('schema') != PLAN_SCHEMA:
        raise ReplayError('unexpected replay plan schema')
    dataset = document.get('dataset')
    provenance = document.get('provenance')
    video = document.get('video')
    ground_truth = document.get('ground_truth')
    anchors = document.get('anchors')
    for value, name in ((dataset, 'dataset'), (provenance, 'provenance'),
                        (video, 'video'), (ground_truth, 'ground_truth')):
        if not isinstance(value, dict):
            raise ReplayError(f'replay plan needs an object for {name}')
    if not isinstance(anchors, list) or not anchors:
        raise ReplayError('replay plan needs at least one anchor')
    _identity(dataset.get('task'), 'task instruction')
    for key in ('raw_root', 'view_root', 'source_episode_id', 'capture_session_id'):
        _identity(dataset.get(key), key)
    start_ns = dataset.get('window_start_ns')
    end_ns = dataset.get('window_end_ns')
    for value, name in ((start_ns, 'window_start_ns'), (end_ns, 'window_end_ns')):
        if type(value) is not int or value <= 0:
            raise ReplayError(f'{name} must be a positive integer')
    if end_ns <= start_ns:
        raise ReplayError('replay window must be positive')
    if video.get('sha256') is not None:
        _identity(video['sha256'], 'video sha256', digest=True)

    raw_times = ground_truth.get('times_ns')
    if not isinstance(raw_times, list):
        raise ReplayError('ground_truth.times_ns must be a list')
    times = _vector(raw_times, len(raw_times), 'ground_truth.times_ns',
                    kind=np.int64, dtype=np.int64)
    if len(times) == 0:
        raise ReplayError('ground_truth.times_ns must not be empty')
    _monotonic(times, 'ground_truth.times_ns')
    rows = len(times)
    truth = GroundTruth(
        times_ns=times,
        video_frame_index=_vector(ground_truth.get('video_frame_index'), rows,
                                  'ground_truth.video_frame_index', low=0),
        motion_token=_matrix(ground_truth.get('motion_token'), (rows, TOKEN_WIDTH),
                             'ground_truth.motion_token', low=TOKEN_MIN, high=TOKEN_MAX),
        left=_matrix(ground_truth.get('left_revo2'), (rows, HANDS_PER_SIDE),
                     'ground_truth.left_revo2', low=0.0, high=1.0),
        right=_matrix(ground_truth.get('right_revo2'), (rows, HANDS_PER_SIDE),
                      'ground_truth.right_revo2', low=0.0, high=1.0),
        channel_valid=_matrix(ground_truth.get('channel_valid'), (rows, HANDS_PER_SIDE * 2),
                              'ground_truth.channel_valid', low=0, high=1),
        token_valid=_vector(ground_truth.get('token_valid'), rows,
                            'ground_truth.token_valid', low=0, high=1),
        measured_state=_matrix(ground_truth.get('measured_state'), (rows, RAW_STATE_WIDTH),
                               'ground_truth.measured_state'),
    )
    if bool(np.any(times < start_ns)) or bool(np.any(times >= end_ns)):
        raise ReplayError('ground-truth rows fall outside the declared window')

    # The only place a video hash earns its keep: the package's anchors name exact
    # frame numbers, so a replaced or re-encoded video would silently feed the
    # model different pixels. Verify the bytes once, here, not per anchor.
    if video.get('path') and video.get('sha256'):
        video_file = path.parent / video['path']
        if not video_file.is_file() or video_file.is_symlink():
            raise ReplayError(f'replay package video is missing: {video_file}')
        if sha256_file(video_file) != video['sha256']:
            raise ReplayError('replay package video does not match its recorded SHA-256')

    parsed = []
    last_grid = -1
    for position, anchor in enumerate(anchors):
        if not isinstance(anchor, dict):
            raise ReplayError('each anchor must be an object')
        grid_ns = anchor.get('grid_ns')
        if type(grid_ns) is not int or grid_ns <= last_grid:
            raise ReplayError('anchor grid times must strictly increase')
        last_grid = grid_ns
        history_times = _vector(anchor.get('history_times_ns'), HISTORY_FRAMES,
                                f'anchor[{position}].history_times_ns',
                                kind=np.int64, dtype=np.int64)
        _monotonic(history_times, f'anchor[{position}].history_times_ns')
        if int(history_times[-1]) != grid_ns:
            raise ReplayError(f'anchor[{position}] history must end at its grid time')
        for offset, value in zip(HISTORY_OFFSETS_NS, history_times):
            if int(value) - grid_ns != offset:
                raise ReplayError(f'anchor[{position}] history offsets differ from the contract')
        history_state = _matrix(anchor.get('history_state'),
                                (HISTORY_FRAMES, RAW_STATE_WIDTH),
                                f'anchor[{position}].history_state')
        view_indices = _vector(anchor.get('history_view_indices'), HISTORY_FRAMES,
                               f'anchor[{position}].history_view_indices', low=0)
        if bool(np.any(np.diff(view_indices) < 0)):
            raise ReplayError(f'anchor[{position}] history view rows must not decrease')
        video_indices = _vector(anchor.get('history_video_indices'), HISTORY_FRAMES,
                                f'anchor[{position}].history_video_indices', low=0)
        parsed.append(ReplayAnchor(
            index=position,
            view_index=int(anchor.get('view_index', position)),
            grid_ns=grid_ns,
            history_times_ns=history_times,
            history_view_indices=view_indices,
            history_state=history_state.astype(np.float32),
            history_video_indices=video_indices,
            motion_token=_matrix(anchor.get('motion_token'), (VALID_STEPS, TOKEN_WIDTH),
                                 f'anchor[{position}].motion_token',
                                 low=TOKEN_MIN, high=TOKEN_MAX),
            left=_matrix(anchor.get('left_revo2'), (VALID_STEPS, HANDS_PER_SIDE),
                         f'anchor[{position}].left_revo2', low=0.0, high=1.0),
            right=_matrix(anchor.get('right_revo2'), (VALID_STEPS, HANDS_PER_SIDE),
                          f'anchor[{position}].right_revo2', low=0.0, high=1.0),
            action_valid=_vector(anchor.get('action_valid'), VALID_STEPS,
                                 f'anchor[{position}].action_valid', low=0, high=1),
            channel_valid=_matrix(anchor.get('channel_valid'), (VALID_STEPS, HANDS_PER_SIDE * 2),
                                  f'anchor[{position}].channel_valid', low=0, high=1),
        ))
    return ReplayPlan(path=path.resolve(),
                      document=document,
                      dataset=dataset,
                      provenance=provenance,
                      video=video,
                      ground_truth=truth,
                      anchors=tuple(parsed),
                      plan_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                      root=path.resolve().parent)


class ActionMetrics:
    """MAE/RMSE per action group over explicitly valid elements only.

    A masked slot is neither an error nor a zero target: it is excluded. That is
    why the counts are reported next to the errors - a metric over 3 of 30 rows
    must not be read as a 30-row result.
    """

    GROUPS = (('token', slice(0, TOKEN_WIDTH)),
              ('left', slice(TOKEN_WIDTH, TOKEN_WIDTH + HANDS_PER_SIDE)),
              ('right', slice(TOKEN_WIDTH + HANDS_PER_SIDE, SOURCE_ACTION_WIDTH)))

    def __init__(self):
        self._sum_abs = {name: 0.0 for name, _ in self.GROUPS}
        self._sum_square = {name: 0.0 for name, _ in self.GROUPS}
        self._count = {name: 0 for name, _ in self.GROUPS}
        self.rows = 0

    def add(self, predicted, expected, valid):
        predicted = np.asarray(predicted, dtype=np.float64)
        expected = np.asarray(expected, dtype=np.float64)
        mask = np.asarray(valid, dtype=bool)
        if predicted.shape != expected.shape or predicted.shape != mask.shape:
            raise ReplayError('metric inputs must share one shape')
        self.rows += int(predicted.shape[0])
        for name, columns in self.GROUPS:
            selected = mask[:, columns]
            count = int(selected.sum())
            if not count:
                continue
            difference = (predicted[:, columns] - expected[:, columns])[selected]
            self._sum_abs[name] += float(np.abs(difference).sum())
            self._sum_square[name] += float(np.square(difference).sum())
            self._count[name] += count

    def as_record(self):
        result = {'rows': self.rows, 'groups': {}}
        for name, _ in self.GROUPS:
            count = self._count[name]
            result['groups'][name] = {
                'elements': count,
                'mae': (self._sum_abs[name] / count) if count else None,
                'rmse': (math.sqrt(self._sum_square[name] / count)) if count else None,
            }
        return result


def sha256_file(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(4 * 1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def bundle_decoder_sha256(bundle_root):
    """Return the decoder identity a bundle was validated against.

    ``ModelSelection.from_bundle`` already requires the two records to agree, so
    reading them here only recovers the value for the compatibility report.
    """
    root = Path(bundle_root)
    resolved = read_json(root / 'resolved_config.json')
    fingerprints = read_json(root / 'fingerprints.json')
    decoder = resolved.get('decoder_sha256')
    if decoder is None and fingerprints.get('decoder') is None:
        return None
    if decoder != fingerprints.get('decoder'):
        # Report only: bundle validation already owns this invariant, and the
        # decoder identity must never block a replay the operator accepted.
        return None
    _identity(decoder, 'bundle decoder_sha256', digest=True)
    return decoder


def payload_decoder_sha256(payload_dir):
    """Hash the one file that decodes tokens; nothing else is compared."""
    path = Path(payload_dir) / 'model_decoder.onnx'
    return sha256_file(path) if path.is_file() else None


def _find_decoder_identity(value, path='provenance'):
    """Look for an explicit SONIC decoder hash recorded at capture time."""
    if isinstance(value, dict):
        for key, item in value.items():
            lowered = str(key).lower()
            if isinstance(item, str) and len(item) == 64 and 'decoder' in lowered:
                return item, f'{path}.{key}'
            found = _find_decoder_identity(item, f'{path}.{key}')
            if found is not None:
                return found
    elif isinstance(value, list):
        for position, item in enumerate(value):
            found = _find_decoder_identity(item, f'{path}[{position}]')
            if found is not None:
                return found
    return None


@dataclass(frozen=True)
class DecoderCompatibility:
    status: str
    reason: str
    capture_sonic_commit: str | None
    capture_decoder_sha256: str | None
    bundle_decoder_sha256: str | None
    payload_decoder_sha256: str | None

    @property
    def verified(self):
        return self.status == 'verified'

    def as_record(self):
        return {'status': self.status, 'reason': self.reason,
                'capture_sonic_commit': self.capture_sonic_commit,
                'capture_decoder_sha256': self.capture_decoder_sha256,
                'bundle_decoder_sha256': self.bundle_decoder_sha256,
                'payload_decoder_sha256': self.payload_decoder_sha256}


def resolve_decoder_compatibility(plan, *, bundle_root=None, evidence_path=None,
                                  payload_dir=None):
    """Decide whether recorded tokens may drive THIS decoder.

    A 64-wide token is not self-describing: the same shape was produced by more
    than one SONIC release. Only an explicit capture-side decoder identity that
    matches both the bundle and the installed payload authorizes hardware
    replay; an unresolved identity stays offline-only by design.
    """
    provenance = plan.provenance
    capture_commit = provenance.get('sonic_commit')
    if capture_commit is not None:
        _identity(capture_commit, 'capture sonic commit')
    found = _find_decoder_identity(provenance)
    capture_decoder = found[0] if found else None
    bundle_decoder = bundle_decoder_sha256(bundle_root) if bundle_root else None
    payload_decoder = payload_decoder_sha256(payload_dir) if payload_dir else None
    evidence_encoder = None
    evidence = None
    if evidence_path is not None:
        evidence = read_json(evidence_path)
        if evidence.get('schema') != EVIDENCE_SCHEMA:
            raise ReplayError('unexpected decoder evidence schema')
        _identity(evidence.get('capture_sonic_commit'), 'evidence capture_sonic_commit')
        _identity(evidence.get('decoder_sha256'), 'evidence decoder_sha256', digest=True)
        _identity(evidence.get('source'), 'evidence source')
        _identity(evidence.get('recorded_at_utc'), 'evidence recorded_at_utc')
        if evidence.get('encoder_sha256') is not None:
            _identity(evidence['encoder_sha256'], 'evidence encoder_sha256', digest=True)
            evidence_encoder = evidence['encoder_sha256']
        if capture_decoder is not None and capture_decoder != evidence['decoder_sha256']:
            return DecoderCompatibility(
                'mismatch', 'capture provenance and evidence name different decoders',
                capture_commit, capture_decoder, bundle_decoder, payload_decoder)
        capture_decoder = evidence['decoder_sha256']
        if capture_commit is not None and capture_commit != evidence['capture_sonic_commit']:
            return DecoderCompatibility(
                'mismatch', 'evidence belongs to another SONIC commit',
                capture_commit, capture_decoder, bundle_decoder, payload_decoder)

    def report(status, reason):
        return DecoderCompatibility(status, reason, capture_commit, capture_decoder,
                                    bundle_decoder, payload_decoder)

    if capture_decoder is None:
        return report('unresolved',
                      'capture provenance records no decoder SHA-256; supply '
                      '--decoder-evidence from the capture-side SONIC release')
    if bundle_decoder is None:
        return report('unresolved', 'the bundle does not expose a decoder identity')
    if capture_decoder != bundle_decoder:
        return report('mismatch', 'recorded tokens were produced by a different decoder '
                                  'than this bundle was validated against')
    if payload_decoder is not None and payload_decoder != bundle_decoder:
        return report('mismatch', 'the installed SONIC payload decoder differs from the bundle')
    if payload_dir is None:
        return report('unresolved', 'the installed SONIC payload was not hashed '
                                    '(--sonic-payload)')
    if evidence_encoder is not None:
        encoder_path = Path(payload_dir) / 'model_encoder.onnx'
        if not encoder_path.is_file():
            return report('unresolved', 'the installed payload has no model_encoder.onnx '
                                        'to match the evidence')
        if sha256_file(encoder_path) != evidence_encoder:
            return report('mismatch', 'the installed SONIC encoder differs from the evidence')
    return report('verified', 'capture, bundle and installed payload name one decoder')
