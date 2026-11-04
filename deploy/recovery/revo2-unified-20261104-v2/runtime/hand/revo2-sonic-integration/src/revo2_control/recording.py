"""Record + play back glove->Revo2 teleop sessions.

A recording is a streaming, line-per-frame JSONL file:
  - line 1: a meta header  {"_meta": {...}}  (hand, fps, created-by, etc.)
  - each subsequent line: one RecordedFrame as JSON.

Each RecordedFrame captures everything needed to (a) re-visualize the glove
pose and (b) re-drive the Revo2 hand:
  - t              : seconds since recording start (for real-time playback)
  - frame_index    : the glove SDK frame counter
  - quaternions    : 20 x (w,x,y,z) glove node quaternions
  - sensor_states  : 20 ints (per-node sensor quality)
  - positions      : the 6 mapped Revo2 channel targets [Thumb,ThumbAux,Index,
                     Middle,Ring,Pinky], ALREADY safety-clamped ints (all six
                     SDK normalized position channels are <=1000).

The recorder appends frame-by-frame (no whole-session buffer), so it is safe for
long live sessions. Playback (iter_playback) yields frames paced by the recorded
timestamps (optionally sped up), so a downstream consumer can either visualize
them (safe) or feed positions to Revo2Hand.move (drive). This module is pure
data + timing: it imports NO hardware/SDK/serial, so it is fully unit-testable
and usable offline.

The historical single-right-hand shape remains readable as
``revo2.single_recording.legacy.v1``. New dual-hand fixtures use an explicit
``revo2.dual_recording.v2`` header plus ``revo2.dual_frame.v2`` on every frame;
the formats have separate loaders so they cannot be silently confused.
"""
from __future__ import annotations

import json
import math
import time as _time
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple, Iterator

from .sonic_contract import (
    CANONICAL_CHANNEL_ORDER,
    RAW_SCALES,
    ContractError,
    normalized_vector,
)

Quat = Tuple[float, float, float, float]

NUM_NODES = 20
NUM_CHANNELS = 6

LEGACY_RECORDING_SCHEMA = "revo2.single_recording.legacy.v1"
DUAL_RECORDING_SCHEMA = "revo2.dual_recording.v2"
DUAL_FRAME_SCHEMA = "revo2.dual_frame.v2"


class RecordingFormatError(ValueError):
    """A recording is missing, mixed, or incompatible with the requested API."""


def _glove_quats_states_index(frame) -> Tuple[List[Quat], List[int], int]:
    """Read (quaternions[20x4 wxyz], sensor_states[20], frame_index) from either
    glove frame shape, importing nothing from the SDK (attribute reads only):
      - GloveStreamReader snapshot: ``.quaternions`` / ``.sensor_states`` /
        ``.frame_index`` (plain Python lists);
      - raw ctypes ``GloveMocapData``: ``.quaternion`` / ``.sensorState`` /
        ``.frameIndex`` (fixed-size ctypes arrays).
    This mirrors ``virdyn._node_quat``'s dual-source convention so the recorder
    works with the snapshot the viz holds AND the raw frame glove_teleop holds.
    """
    q = getattr(frame, "quaternions", None)
    if q is not None:  # GloveFrame snapshot
        quats = [tuple(float(c) for c in q[i]) for i in range(NUM_NODES)]
        states = [int(s) for s in getattr(frame, "sensor_states", [0] * NUM_NODES)]
        frame_index = int(getattr(frame, "frame_index", 0))
        return quats, states, frame_index
    # raw ctypes GloveMocapData
    rq = frame.quaternion
    quats = [tuple(float(c) for c in rq[i]) for i in range(NUM_NODES)]
    rs = getattr(frame, "sensorState", None)
    states = [int(rs[i]) for i in range(NUM_NODES)] if rs is not None else [0] * NUM_NODES
    frame_index = int(getattr(frame, "frameIndex", 0))
    return quats, states, frame_index


@dataclass
class RecordedFrame:
    """One recorded teleop frame (see module docstring)."""
    t: float
    frame_index: int
    quaternions: List[Quat]
    sensor_states: List[int]
    positions: List[int]

    def to_dict(self) -> Dict:
        return {
            "t": float(self.t),
            "frame_index": int(self.frame_index),
            # store quats as flat lists for compact, valid JSON
            "quaternions": [[float(c) for c in q] for q in self.quaternions],
            "sensor_states": [int(s) for s in self.sensor_states],
            "positions": [int(round(p)) for p in self.positions],
        }

    @classmethod
    def from_dict(cls, d: Dict) -> "RecordedFrame":
        return cls(
            t=float(d["t"]),
            frame_index=int(d["frame_index"]),
            quaternions=[tuple(float(c) for c in q) for q in d["quaternions"]],
            sensor_states=[int(s) for s in d["sensor_states"]],
            positions=[int(round(p)) for p in d["positions"]],
        )

    @classmethod
    def from_glove(cls, t: float, frame, positions: Sequence[int]) -> "RecordedFrame":
        """Build from one live glove frame plus the mapped 6 Revo2 positions.

        ``frame`` may be EITHER source the pipeline produces, with no SDK import
        here (we only read attributes), mirroring ``virdyn._node_quat``:
          - a GloveStreamReader ``GloveFrame`` snapshot: ``.quaternions`` (20x4),
            ``.sensor_states`` (20), ``.frame_index`` -- used by the 3D viz;
          - a RAW ctypes ``GloveMocapData``: ``.quaternion`` (20x4),
            ``.sensorState`` (20), ``.frameIndex`` -- held by glove_teleop.py.
        ``positions`` are the already safety-clamped 6 Revo2 channel targets.
        """
        quats, states, frame_index = _glove_quats_states_index(frame)
        return cls(
            t=float(t),
            frame_index=frame_index,
            quaternions=quats,
            sensor_states=states,
            positions=[int(round(p)) for p in positions],
        )


def _record_mapping(value: Any, path: str) -> Dict[str, Any]:
    if type(value) is not dict:
        raise RecordingFormatError(f"{path} must be a dict, got {type(value).__name__}")
    return value


def _record_exact_keys(value: Dict[str, Any], required: Sequence[str], path: str) -> None:
    expected = set(required)
    actual = set(value)
    missing = sorted(expected - actual)
    unknown = sorted(actual - expected)
    if missing or unknown:
        parts = []
        if missing:
            parts.append(f"missing={missing}")
        if unknown:
            parts.append(f"unknown={unknown}")
        raise RecordingFormatError(f"{path} fields invalid: {', '.join(parts)}")


def _record_int(value: Any, path: str, *, minimum: int = 0) -> int:
    if type(value) is not int:
        raise RecordingFormatError(
            f"{path} must be built-in int, got {type(value).__name__}"
        )
    if value < minimum:
        raise RecordingFormatError(f"{path} must be >= {minimum}, got {value}")
    return value


def _record_float(value: Any, path: str, *, minimum: Optional[float] = None) -> float:
    if type(value) not in (int, float):
        raise RecordingFormatError(
            f"{path} must be a built-in finite number, got {type(value).__name__}"
        )
    result = float(value)
    if not math.isfinite(result):
        raise RecordingFormatError(f"{path} must be finite")
    if minimum is not None and result < minimum:
        raise RecordingFormatError(f"{path} must be >= {minimum}, got {result}")
    return result


def _record_bool(value: Any, path: str) -> bool:
    if type(value) is not bool:
        raise RecordingFormatError(f"{path} must be bool, got {type(value).__name__}")
    return value


def _record_side(value: Any, path: str) -> str:
    if type(value) is not str or value not in ("left", "right"):
        raise RecordingFormatError(f"{path} must be 'left' or 'right', got {value!r}")
    return value


def _record_quaternions(value: Any, path: str) -> List[Quat]:
    if type(value) not in (list, tuple) or len(value) != NUM_NODES:
        length = len(value) if type(value) in (list, tuple) else "not-a-sequence"
        raise RecordingFormatError(f"{path} must have {NUM_NODES} quaternions, got {length}")
    out: List[Quat] = []
    for i, quat in enumerate(value):
        if type(quat) not in (list, tuple) or len(quat) != 4:
            raise RecordingFormatError(f"{path}[{i}] must have 4 components")
        out.append(tuple(
            _record_float(component, f"{path}[{i}][{j}]")
            for j, component in enumerate(quat)
        ))
    return out


def _record_sensor_states(value: Any, path: str) -> List[int]:
    if type(value) not in (list, tuple) or len(value) != NUM_NODES:
        length = len(value) if type(value) in (list, tuple) else "not-a-sequence"
        raise RecordingFormatError(f"{path} must have {NUM_NODES} elements, got {length}")
    # Sensor enum values may be negative in future SDKs, so only the exact type
    # and fixed shape are frozen here.
    return [_record_int(v, f"{path}[{i}]", minimum=-(2 ** 31)) for i, v in enumerate(value)]


def _record_target(value: Any, path: str) -> List[float]:
    try:
        return list(normalized_vector(value, path))
    except ContractError as exc:
        raise RecordingFormatError(str(exc)) from exc


@dataclass
class DualRecordedHand:
    """One side of a versioned dual-hand fixture frame."""

    side: str
    source_frame_index: int
    is_update: bool
    recv_monotonic_ns: int
    quaternions: List[Quat]
    sensor_states: List[int]
    target: List[float]
    target_valid: bool

    @classmethod
    def from_glove(cls, side: str, frame, target: Sequence[float],
                   target_valid: bool = True) -> "DualRecordedHand":
        side = _record_side(side, "hand.side")
        frame_side = getattr(frame, "side", side)
        if frame_side != side:
            raise RecordingFormatError(
                f"hand.side {side!r} does not match frame.side {frame_side!r}"
            )
        quats, states, frame_index = _glove_quats_states_index(frame)
        is_update = getattr(frame, "is_update", getattr(frame, "isUpdate", True))
        recv_monotonic_ns = getattr(frame, "recv_monotonic_ns", 0)
        return cls.from_dict({
            "side": side,
            "source_frame_index": frame_index,
            "is_update": is_update,
            "recv_monotonic_ns": recv_monotonic_ns,
            "quaternions": quats,
            "sensor_states": states,
            "target": list(target),
            "target_valid": target_valid,
        })

    def to_dict(self) -> Dict[str, Any]:
        # Re-validate programmatically constructed objects before serialization;
        # do not coerce NumPy/bool/non-finite values into apparently valid JSON.
        checked = type(self).from_dict({
            "side": self.side,
            "source_frame_index": self.source_frame_index,
            "is_update": self.is_update,
            "recv_monotonic_ns": self.recv_monotonic_ns,
            "quaternions": self.quaternions,
            "sensor_states": self.sensor_states,
            "target": self.target,
            "target_valid": self.target_valid,
        })
        return {
            "side": checked.side,
            "source_frame_index": checked.source_frame_index,
            "is_update": checked.is_update,
            "recv_monotonic_ns": checked.recv_monotonic_ns,
            "quaternions": [list(q) for q in checked.quaternions],
            "sensor_states": list(checked.sensor_states),
            "target": list(checked.target),
            "target_valid": checked.target_valid,
        }

    @classmethod
    def from_dict(cls, value: Any) -> "DualRecordedHand":
        obj = _record_mapping(value, "dual_hand")
        fields = (
            "side", "source_frame_index", "is_update", "recv_monotonic_ns",
            "quaternions", "sensor_states", "target", "target_valid",
        )
        _record_exact_keys(obj, fields, "dual_hand")
        return cls(
            side=_record_side(obj["side"], "dual_hand.side"),
            source_frame_index=_record_int(
                obj["source_frame_index"], "dual_hand.source_frame_index"
            ),
            is_update=_record_bool(obj["is_update"], "dual_hand.is_update"),
            recv_monotonic_ns=_record_int(
                obj["recv_monotonic_ns"], "dual_hand.recv_monotonic_ns"
            ),
            quaternions=_record_quaternions(
                obj["quaternions"], "dual_hand.quaternions"
            ),
            sensor_states=_record_sensor_states(
                obj["sensor_states"], "dual_hand.sensor_states"
            ),
            target=_record_target(obj["target"], "dual_hand.target"),
            target_valid=_record_bool(
                obj["target_valid"], "dual_hand.target_valid"
            ),
        )


@dataclass
class DualRecordedFrame:
    """One synchronized control frame containing explicit left and right data."""

    t: float
    control_frame_index: int
    command_seq: int
    left: DualRecordedHand
    right: DualRecordedHand

    def to_dict(self) -> Dict[str, Any]:
        if not isinstance(self.left, DualRecordedHand):
            raise RecordingFormatError("dual_frame.left must be DualRecordedHand")
        if not isinstance(self.right, DualRecordedHand):
            raise RecordingFormatError("dual_frame.right must be DualRecordedHand")
        value = {
            "schema": DUAL_FRAME_SCHEMA,
            "t": self.t,
            "control_frame_index": self.control_frame_index,
            "command_seq": self.command_seq,
            "left": self.left.to_dict(),
            "right": self.right.to_dict(),
        }
        # One strict round-trip catches side/key/number mistakes before write.
        checked = type(self).from_dict(value)
        return {
            "schema": DUAL_FRAME_SCHEMA,
            "t": checked.t,
            "control_frame_index": checked.control_frame_index,
            "command_seq": checked.command_seq,
            "left": checked.left.to_dict(),
            "right": checked.right.to_dict(),
        }

    @classmethod
    def from_dict(cls, value: Any) -> "DualRecordedFrame":
        obj = _record_mapping(value, "dual_frame")
        fields = (
            "schema", "t", "control_frame_index", "command_seq", "left", "right"
        )
        _record_exact_keys(obj, fields, "dual_frame")
        if obj["schema"] != DUAL_FRAME_SCHEMA:
            raise RecordingFormatError(
                f"dual_frame.schema must be {DUAL_FRAME_SCHEMA!r}, got {obj['schema']!r}"
            )
        left = DualRecordedHand.from_dict(obj["left"])
        right = DualRecordedHand.from_dict(obj["right"])
        if left.side != "left" or right.side != "right":
            raise RecordingFormatError(
                "dual_frame sides must be left.side='left' and right.side='right'"
            )
        return cls(
            t=_record_float(obj["t"], "dual_frame.t", minimum=0.0),
            control_frame_index=_record_int(
                obj["control_frame_index"], "dual_frame.control_frame_index"
            ),
            command_seq=_record_int(obj["command_seq"], "dual_frame.command_seq"),
            left=left,
            right=right,
        )


class DualSessionRecorder:
    """Write only the explicit v2 dual-hand format.

    The legacy ``SessionRecorder`` is intentionally a separate API.  This
    writer records canonical metadata and refuses mixed/rollback frame streams.
    """

    _RESERVED_META = frozenset(("schema", "session_id", "channel_order", "raw_scales"))

    def __init__(self, path: str, session_id: str, meta: Optional[Dict] = None):
        if type(session_id) is not str or not session_id:
            raise RecordingFormatError("session_id must be a non-empty str")
        if meta is None:
            meta = {}
        if type(meta) is not dict:
            raise RecordingFormatError("meta must be a dict")
        collisions = sorted(self._RESERVED_META.intersection(meta))
        if collisions:
            raise RecordingFormatError(f"meta cannot override reserved fields: {collisions}")
        try:
            json.dumps(meta, allow_nan=False)
        except (TypeError, ValueError) as exc:
            raise RecordingFormatError(f"meta must contain finite JSON built-ins: {exc}") from exc
        self.path = path
        self.session_id = session_id
        self._fh = open(path, "w")
        self._n = 0
        self._last_control_frame_index: Optional[int] = None
        self._last_command_seq: Optional[int] = None
        header_meta = {
            "schema": DUAL_RECORDING_SCHEMA,
            "session_id": session_id,
            "channel_order": list(CANONICAL_CHANNEL_ORDER),
            "raw_scales": list(RAW_SCALES),
            **meta,
        }
        self._fh.write(json.dumps({"_meta": header_meta}, allow_nan=False) + "\n")
        self._fh.flush()

    def record(self, frame: DualRecordedFrame) -> None:
        if not isinstance(frame, DualRecordedFrame):
            raise RecordingFormatError("DualSessionRecorder accepts only DualRecordedFrame")
        data = frame.to_dict()
        frame_index = data["control_frame_index"]
        command_seq = data["command_seq"]
        if (self._last_control_frame_index is not None
                and frame_index <= self._last_control_frame_index):
            raise RecordingFormatError("control_frame_index rollback/duplicate")
        if self._last_command_seq is not None and command_seq <= self._last_command_seq:
            raise RecordingFormatError("command_seq rollback/duplicate")
        self._fh.write(json.dumps(data, allow_nan=False) + "\n")
        self._fh.flush()
        self._last_control_frame_index = frame_index
        self._last_command_seq = command_seq
        self._n += 1

    @property
    def count(self) -> int:
        return self._n

    def close(self) -> None:
        if self._fh and not self._fh.closed:
            self._fh.close()

    def __enter__(self) -> "DualSessionRecorder":
        return self

    def __exit__(self, *exc) -> None:
        self.close()


class SessionRecorder:
    """Append RecordedFrames to a JSONL file, one line per frame.

    Writes a ``{"_meta": ...}`` header line first (if meta given). Use as a
    context manager or call close() when done. record() flushes each line so a
    crash mid-session still leaves a valid, replayable prefix.
    """

    def __init__(self, path: str, meta: Optional[Dict] = None):
        self.path = path
        self._fh = open(path, "w")
        self._n = 0
        legacy_meta = dict(meta or {})
        if ("schema" in legacy_meta
                and legacy_meta["schema"] != LEGACY_RECORDING_SCHEMA):
            self._fh.close()
            raise RecordingFormatError(
                "legacy SessionRecorder cannot write a non-legacy schema"
            )
        # Explicitly label new legacy-writer output. Old unlabeled files remain
        # readable, but no newly written file is ambiguous.
        legacy_meta["schema"] = LEGACY_RECORDING_SCHEMA
        header = {"_meta": legacy_meta}
        self._fh.write(json.dumps(header) + "\n")
        self._fh.flush()

    def record(self, frame: RecordedFrame) -> None:
        self._fh.write(json.dumps(frame.to_dict()) + "\n")
        self._fh.flush()
        self._n += 1

    @property
    def count(self) -> int:
        return self._n

    def close(self) -> None:
        if self._fh and not self._fh.closed:
            self._fh.close()

    def __enter__(self) -> "SessionRecorder":
        return self

    def __exit__(self, *exc) -> None:
        self.close()


def _read_lines(path: str):
    with open(path) as fh:
        for ln in fh:
            ln = ln.strip()
            if ln:
                yield ln


def detect_recording_schema(path: str) -> str:
    """Return the file schema without interpreting one format as the other."""
    first = next(iter(_read_lines(path)), None)
    if first is None:
        raise RecordingFormatError("recording is empty")
    try:
        obj = json.loads(first)
    except json.JSONDecodeError as exc:
        raise RecordingFormatError(f"invalid JSON on first recording line: {exc}") from exc
    if type(obj) is not dict:
        raise RecordingFormatError("first recording row must be an object")
    if "_meta" in obj:
        if set(obj) != {"_meta"} or type(obj["_meta"]) is not dict:
            raise RecordingFormatError("recording meta line must be {'_meta': {...}}")
        schema = obj["_meta"].get("schema", LEGACY_RECORDING_SCHEMA)
        if schema not in (LEGACY_RECORDING_SCHEMA, DUAL_RECORDING_SCHEMA):
            raise RecordingFormatError(f"unknown recording schema {schema!r}")
        return schema
    if obj.get("schema") == DUAL_FRAME_SCHEMA:
        raise RecordingFormatError("dual recording requires an explicit v2 meta header")
    legacy_fields = {"t", "frame_index", "quaternions", "sensor_states", "positions"}
    if legacy_fields.issubset(obj):
        return LEGACY_RECORDING_SCHEMA
    raise RecordingFormatError("recording format is not recognized")


def load_recording(path: str, with_meta: bool = False):
    """Load a recording. Returns a list of RecordedFrame. If with_meta=True,
    returns (meta_dict, frames) instead.

    This is the legacy single-right-hand read API. Passing a dual v2 file is an
    explicit error; use :func:`load_dual_recording` instead.
    """
    schema = detect_recording_schema(path)
    if schema != LEGACY_RECORDING_SCHEMA:
        raise RecordingFormatError(
            f"load_recording only reads {LEGACY_RECORDING_SCHEMA}; got {schema}"
        )
    meta: Dict = {}
    frames: List[RecordedFrame] = []
    saw_header = False
    saw_frame = False
    for line_number, ln in enumerate(_read_lines(path), start=1):
        try:
            obj = json.loads(ln)
        except json.JSONDecodeError as exc:
            raise RecordingFormatError(
                f"invalid JSON at recording line {line_number}: {exc}"
            ) from exc
        if isinstance(obj, dict) and "_meta" in obj:
            if saw_frame or saw_header:
                raise RecordingFormatError("legacy meta header must appear at most once, first")
            if set(obj) != {"_meta"} or type(obj["_meta"]) is not dict:
                raise RecordingFormatError("invalid legacy meta header")
            meta = dict(obj["_meta"])
            saw_header = True
            declared = meta.get("schema", LEGACY_RECORDING_SCHEMA)
            if declared != LEGACY_RECORDING_SCHEMA:
                raise RecordingFormatError("mixed legacy/dual recording")
            meta.setdefault("schema", LEGACY_RECORDING_SCHEMA)
            continue
        saw_frame = True
        if type(obj) is not dict or "schema" in obj or "left" in obj or "right" in obj:
            raise RecordingFormatError("dual/versioned frame found in legacy recording")
        try:
            frames.append(RecordedFrame.from_dict(obj))
        except (KeyError, TypeError, ValueError) as exc:
            raise RecordingFormatError(
                f"invalid legacy frame at line {line_number}: {exc}"
            ) from exc
    meta.setdefault("schema", LEGACY_RECORDING_SCHEMA)
    if with_meta:
        return meta, frames
    return frames


def _validate_dual_meta(meta: Any) -> Dict[str, Any]:
    if type(meta) is not dict:
        raise RecordingFormatError("dual recording meta must be a dict")
    required = ("schema", "session_id", "channel_order", "raw_scales")
    missing = [key for key in required if key not in meta]
    if missing:
        raise RecordingFormatError(f"dual recording meta missing {missing}")
    if meta["schema"] != DUAL_RECORDING_SCHEMA:
        raise RecordingFormatError(
            f"dual recording schema must be {DUAL_RECORDING_SCHEMA!r}"
        )
    if type(meta["session_id"]) is not str or not meta["session_id"]:
        raise RecordingFormatError("dual recording session_id must be a non-empty str")
    if (type(meta["channel_order"]) is not list
            or tuple(meta["channel_order"]) != CANONICAL_CHANNEL_ORDER):
        raise RecordingFormatError("dual recording channel_order does not match contract")
    if type(meta["raw_scales"]) is not list or tuple(meta["raw_scales"]) != RAW_SCALES:
        raise RecordingFormatError("dual recording raw_scales do not match contract")
    try:
        json.dumps(meta, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise RecordingFormatError(f"dual recording meta is not finite JSON: {exc}") from exc
    return dict(meta)


def load_dual_recording(path: str, with_meta: bool = False):
    """Strictly load an explicit ``revo2.dual_recording.v2`` fixture."""
    schema = detect_recording_schema(path)
    if schema != DUAL_RECORDING_SCHEMA:
        raise RecordingFormatError(
            f"load_dual_recording only reads {DUAL_RECORDING_SCHEMA}; got {schema}"
        )
    meta: Optional[Dict[str, Any]] = None
    frames: List[DualRecordedFrame] = []
    previous_control_frame: Optional[int] = None
    previous_command_seq: Optional[int] = None
    for line_number, ln in enumerate(_read_lines(path), start=1):
        try:
            obj = json.loads(ln)
        except json.JSONDecodeError as exc:
            raise RecordingFormatError(
                f"invalid JSON at recording line {line_number}: {exc}"
            ) from exc
        if line_number == 1:
            if type(obj) is not dict or set(obj) != {"_meta"}:
                raise RecordingFormatError("dual recording first line must be meta header")
            meta = _validate_dual_meta(obj["_meta"])
            continue
        if type(obj) is dict and "_meta" in obj:
            raise RecordingFormatError("dual recording contains a second meta header")
        frame = DualRecordedFrame.from_dict(obj)
        if (previous_control_frame is not None
                and frame.control_frame_index <= previous_control_frame):
            raise RecordingFormatError("dual control_frame_index rollback/duplicate")
        if previous_command_seq is not None and frame.command_seq <= previous_command_seq:
            raise RecordingFormatError("dual command_seq rollback/duplicate")
        previous_control_frame = frame.control_frame_index
        previous_command_seq = frame.command_seq
        frames.append(frame)
    assert meta is not None
    if with_meta:
        return meta, frames
    return frames


def iter_playback(frames: Sequence[RecordedFrame], speed: float = 1.0,
                  sleep: Callable[[float], None] = _time.sleep) -> Iterator[RecordedFrame]:
    """Yield frames paced by their recorded timestamps.

    Before yielding frame i (i>0) it sleeps (frames[i].t - frames[i-1].t)/speed
    seconds so playback runs at real speed (speed=1.0) or faster (speed>1). The
    ``sleep`` callable is injectable for testing. Yields each frame so the caller
    can visualize it or send frame.positions to the hand. speed must be > 0.
    """
    if speed <= 0:
        raise ValueError(f"speed must be > 0, got {speed}")
    prev_t: Optional[float] = None
    for f in frames:
        if prev_t is not None:
            dt = (f.t - prev_t) / speed
            if dt > 0:
                sleep(dt)
        prev_t = f.t
        yield f


def iter_dual_playback(frames: Sequence[DualRecordedFrame], speed: float = 1.0,
                       sleep: Callable[[float], None] = _time.sleep
                       ) -> Iterator[DualRecordedFrame]:
    """Yield strict dual frames paced by their recording-relative timestamps."""
    if isinstance(speed, bool) or not isinstance(speed, (int, float)):
        raise ValueError("speed must be a finite positive number")
    if not math.isfinite(float(speed)) or speed <= 0:
        raise ValueError(f"speed must be > 0, got {speed}")
    prev_t: Optional[float] = None
    for frame in frames:
        if not isinstance(frame, DualRecordedFrame):
            raise RecordingFormatError("iter_dual_playback accepts DualRecordedFrame only")
        if prev_t is not None:
            dt = (frame.t - prev_t) / speed
            if dt < 0:
                raise RecordingFormatError("dual frame timestamp rollback")
            if dt > 0:
                sleep(dt)
        prev_t = frame.t
        yield frame
