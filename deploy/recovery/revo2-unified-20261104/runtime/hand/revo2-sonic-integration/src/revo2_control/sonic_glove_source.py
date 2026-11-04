"""Dual Virdyn glove command source for the SONIC Revo2 simulator.

The module keeps hardware/SDK and ZMQ imports behind the runtime entrypoints so
the command state machine, calibration gate, dropout handling, and evidence
format are testable without a glove or a simulator.  The wire-facing six-vector
is always the canonical SONIC order declared by :mod:`sonic_contract`.
"""
from __future__ import annotations

import argparse
from collections import deque
import copy
import hashlib
import json
import math
import os
import queue
import select
import signal
import sys
import threading
import time
import uuid
from dataclasses import asdict, dataclass, fields, is_dataclass, replace
from pathlib import Path
from types import MappingProxyType
from typing import Any, Dict, Mapping, Optional, Sequence, Tuple

from .glove_stream import (
    DualGloveFramePair,
    GloveFrame,
    GloveStreamReader,
    PairStreamFaultError,
    ReplayFrameSource,
)
from .hand_calibration import default_calibration_path, load_calibration
from .hand_calibration_constants import CURRENT_SIGNAL_VERSION
from .hand_calibration_thumb_task import thumb_task_flex_status
from .recording import (
    DualRecordedFrame,
    DualRecordedHand,
    DualSessionRecorder,
    RecordingFormatError,
)
from .revo2_retarget_identity import (
    REVO2_SOLVE_SOURCES,
    REVO2_SOURCE_QUAT,
    REVO2_SOURCE_SDK_POSITION,
    planned_default_retarget_identity,
    runtime_default_retarget_identity,
)
from .sonic_contract import (
    CANONICAL_CHANNEL_ORDER,
    CANONICAL_SIDE_ORDER,
    COMMAND_SCHEMA,
    COMMAND_SCHEMA_V3,
    ContractError,
    FEEDBACK_SCHEMA,
    FEEDBACK_SCHEMA_V3,
    FeedbackPacketLike,
    NormalizedVector,
    canonical_actuated_sides,
    feedback_actuated_sides,
    feedback_hand,
    normalized_vector,
    raw_to_normalized,
    validate_command,
    validate_feedback,
)
from .skeleton_task_live_identity import (
    SKELETON_LIVE_POLICIES,
    SKELETON_LIVE_POLICY_PHYSICAL_EXISTING_MAP,
    SKELETON_LIVE_POLICY_SIM_CONTINUOUS,
    SKELETON_LIVE_POLICY_STRICT,
    SKELETON_TASK_MAX_DELTA_RAW,
    planned_skeleton_task_retarget_identity,
    skeleton_live_policy_config,
    validate_skeleton_live_policy,
)
from .skeleton_task_command import (
    SKELETON_TASK_MODEL_COMMAND_MAX,
    skeleton_task_model_raw_to_normalized,
    skeleton_task_model_raw_vector,
)
from .virdyn_sensor_quality import (
    mhand_pro_badmag_node_indices,
    validate_mhand_pro_frame_continuity,
    validate_mhand_pro_quaternion_quality,
    validate_mhand_pro_sdk_landmarks,
    validate_mhand_pro_sensor_states,
)


DEFAULT_COMMAND_ENDPOINT = "tcp://*:5560"
DEFAULT_FEEDBACK_ENDPOINT = "tcp://127.0.0.1:5561"
GLOVE_SOURCE_STATUS_SCHEMA = "revo2.glove_source_status.v1"
# Hand activity uses existing in-memory source/feedback snapshots at 5 Hz.
# Runtime status I/O uses the bounded asynchronous outbox; evidence and
# recording keep their existing cadence.
HAND_TELEMETRY_PERIOD_NS = 200_000_000
# These files live on the G1-backed field mount.  Give a healthy SSHFS open
# enough time to complete under normal I/O load, while still bounding a lost
# mount before the command loop starts.
CAPTURE_WRITER_OPEN_TIMEOUT_SECONDS = 0.500
ZMQ_REBUILD_ERROR_THRESHOLD = 3
ZMQ_REBUILD_BACKOFF_SECONDS = (0.100, 0.500, 1.000)
# The Virdyn dongle/glove pairing regularly needs a few seconds after power-up
# before Connect() reports every actuated side.  A single failed attempt used to
# exit this process, which cascaded into losing the whole run, so retry the
# vendor handshake for a bounded time before giving up.
GLOVE_CONNECT_RETRY_BACKOFF_SECONDS = (1.0, 2.0, 2.0, 3.0, 3.0, 4.0)
DEFAULT_SDK_SO = str(
    Path(__file__).resolve().parents[2]
    / "third_party/mhandpro_linux_sdk/lib/arm64/"
    / "libVDMocapSDK_mHandProArm64.so"
)
EVIDENCE_SCHEMA = "revo2.sonic_glove_evidence.v1"
ZERO_TARGET: NormalizedVector = (0.0, 0.0, 0.0, 0.0, 0.0, 0.0)


class SonicGloveSourceError(RuntimeError):
    """The glove command source cannot start or safely continue."""


class _GloveStatusOutbox:
    """Runtime-only bounded observations; controller/Stop never wait for I/O."""

    def __init__(self, *, writer=None, capacity=32):
        self._capacity = capacity
        self._ordinary = deque()
        self._latest = None
        self._lock = threading.Lock()
        self._ready = threading.Event()
        self._closed = False
        self._fd = None
        self._thread = None
        try:
            if writer is None:
                self._fd = os.dup(sys.stdout.fileno())
                writer = self._write_bytes
            self._writer = writer
            self._thread = threading.Thread(target=self._run, name="glove-status-outbox", daemon=True)
            self._thread.start()
        except BaseException:
            self._closed = True
            if self._fd is not None:
                os.close(self._fd)
                self._fd = None

    @staticmethod
    def _fault(packet):
        return packet.get("domain") == "capture" and packet.get("state") == "unavailable"

    @staticmethod
    def _key(packet):
        return tuple(packet.get(field) for field in ("domain", "component", "channel"))

    def submit(self, packet):
        if self._closed:
            return False
        try:
            snapshot = copy.deepcopy(packet)
        except BaseException:
            return False
        if not self._lock.acquire(blocking=False):
            return False
        try:
            if self._closed:
                return False
            if snapshot.get("domain") == "hand_telemetry":
                self._latest = snapshot
            else:
                for old in self._ordinary:
                    if self._key(old) == self._key(snapshot):
                        if self._fault(old) and not self._fault(snapshot):
                            return False
                        self._ordinary.remove(old)
                        break
                if len(self._ordinary) >= self._capacity:
                    removable = next((old for old in self._ordinary if not self._fault(old)), None)
                    if removable is None:
                        if not self._fault(snapshot):
                            return False
                        self._ordinary.popleft()
                    else:
                        self._ordinary.remove(removable)
                self._ordinary.append(snapshot)
            self._ready.set()
            return True
        finally:
            self._lock.release()

    @property
    def pending_count(self):
        with self._lock:
            return len(self._ordinary) + (self._latest is not None)

    def _write_bytes(self, raw):
        # Bypass TextIO entirely: a daemon holding its buffered writer lock can
        # otherwise stall Python interpreter shutdown when stdout is full.
        while raw:
            written = os.write(self._fd, raw)
            if written <= 0:
                raise OSError("status write made no progress")
            raw = raw[written:]

    def _run(self):
        try:
            while True:
                self._ready.wait()
                with self._lock:
                    if self._closed:
                        return
                    if self._ordinary:
                        packet = self._ordinary.popleft()
                    elif self._latest is not None:
                        packet, self._latest = self._latest, None
                    else:
                        self._ready.clear()
                        continue
                try:
                    raw = (json.dumps(packet, sort_keys=True, allow_nan=False) + "\n").encode("utf-8")
                    self._writer(raw)
                except BaseException:
                    pass
        finally:
            if self._fd is not None:
                os.close(self._fd)
                self._fd = None

    def close(self):
        self._closed = True
        if self._lock.acquire(blocking=False):
            try:
                self._ordinary.clear()
                self._latest = None
            finally:
                self._lock.release()
        self._ready.set()
        # No join or descriptor close here: the worker may be in a blocked OS
        # write. It owns the descriptor until it exits, or process termination.


_STATUS_OUTBOX = None


def _emit_glove_source_status(
    domain: str,
    state: str,
    reason: str,
    **details: Any,
) -> None:
    """Publish a best-effort status without touching the command hot path."""
    packet = {
        "schema": GLOVE_SOURCE_STATUS_SCHEMA,
        "domain": domain,
        "state": state,
        "reason": reason,
        **details,
    }
    outbox = _STATUS_OUTBOX
    if outbox is not None:
        try:
            outbox.submit(packet)
        except BaseException:
            pass
        return
    try:
        print(json.dumps(packet, sort_keys=True), flush=True)
    except BaseException:
        # Status output is observability only.  A closed stdout pipe must not
        # revoke glove command ownership or stop the robot body.
        pass


def _telemetry_vector(
    value: Any, expected_size: int,
) -> Optional[list[float]]:
    """Convert an observed vector without letting observability reject input."""
    try:
        if isinstance(value, (str, bytes)):
            return None
        result = [float(item) for item in value]
        if len(result) != expected_size or not all(
            math.isfinite(item) for item in result
        ):
            return None
        return result
    except Exception:
        return None


_VIRDYN_CONNECT_SIDE_BITS = {"right": 1, "left": 2}


def _virdyn_connect_state_supports(
    state: Any, actuated_sides: Sequence[str]
) -> bool:
    """Return whether the vendor bitmask contains every actuated glove side."""
    sides = canonical_actuated_sides(actuated_sides, "actuated_sides")
    if type(state) is not int or state not in (0, 1, 2, 3):
        return False
    required = 0
    for side in sides:
        required |= _VIRDYN_CONNECT_SIDE_BITS[side]
    return state & required == required


def _start_source_with_connect_retry(
    source: Any,
    evidence: Any,
    *,
    actuated_sides: Sequence[str],
    require_every_side: bool,
) -> int:
    """Start the glove source, retrying a vendor handshake that misses a side.

    ``Connect()`` returns a side bitmask.  A freshly powered dongle or a glove
    that has not finished pairing legitimately reports a state without every
    actuated side for the first few seconds.  Exiting on the first attempt used
    to take down the whole field run, so retry with bounded backoff and only
    fail after the budget is exhausted.
    """

    attempts = len(GLOVE_CONNECT_RETRY_BACKOFF_SECONDS) + 1
    state = 0
    for attempt in range(attempts):
        state = source.start()
        evidence.write(
            "source_started",
            {"connect_state": int(state), "attempt": attempt},
        )
        if not require_every_side or _virdyn_connect_state_supports(
            state, actuated_sides
        ):
            return state
        if attempt + 1 >= attempts:
            break
        delay = GLOVE_CONNECT_RETRY_BACKOFF_SECONDS[attempt]
        evidence.write(
            "source_connect_retry",
            {
                "connect_state": int(state),
                "attempt": attempt,
                "retry_in_s": delay,
                "actuated_sides": list(actuated_sides),
            },
        )
        _emit_glove_source_status(
            "source",
            "retrying",
            "virdyn_connect_state_incomplete",
            component="glove_sdk",
        )
        # ``start`` leaves the reader stopped on failure, so a retry performs a
        # complete fresh vendor handshake rather than reusing a half-open SDK.
        try:
            source.stop()
        except Exception:
            pass
        time.sleep(delay)
    raise SonicGloveSourceError(
        "Virdyn connect state does not include every actuated "
        f"side {list(actuated_sides)} after {attempts} attempts: got {state}"
    )


def _load_retarget_runtime():
    """Load NumPy/URDF retarget code only after Virdyn ``Initial()``.

    Importing these modules before the vendor SDK starts can crash inside
    ``Initial()`` on the Orin. Keep this import in the post-connect phase and
    cover the module-level import closure with a fresh-process regression test.
    """
    from .revo2_retarget import (
        DEFAULT_RETARGET_CONFIG,
        Revo2RetargetController,
    )

    return DEFAULT_RETARGET_CONFIG, Revo2RetargetController


def _load_skeleton_task_runtime():
    """Load natural-task geometry/NumPy code only after Virdyn ``Initial()``."""
    from .glove_landmarks import landmarks_from_sdk_positions
    from .skeleton_task_pipeline import (
        load_dual_skeleton_task_calibration_bundle_with_identity,
    )
    from .skeleton_task_retarget import (
        SkeletonTaskRetargetController,
        limit_skeleton_task_command,
        skeleton_task_features_from_landmarks,
    )

    return (
        load_dual_skeleton_task_calibration_bundle_with_identity,
        landmarks_from_sdk_positions,
        skeleton_task_features_from_landmarks,
        SkeletonTaskRetargetController,
        limit_skeleton_task_command,
    )


@dataclass(frozen=True)
class CalibrationInfo:
    side: str
    path: str
    sha256: str
    signal_version: int
    complete: bool
    incomplete_reasons: Tuple[str, ...]
    calibration: Any

    def evidence_dict(self) -> Dict[str, Any]:
        return {
            "side": self.side,
            "path": self.path,
            "sha256": self.sha256,
            "signal_version": self.signal_version,
            "complete": self.complete,
            "incomplete_reasons": list(self.incomplete_reasons),
        }


def _expected_long_finger_joints(side: str) -> Tuple[str, ...]:
    return tuple(
        f"{side}_{finger}_{part}_joint"
        for finger in ("index", "middle", "ring", "pinky")
        for part in ("proximal", "distal")
    )


def _calibration_incomplete_reasons(calibration: Any, side: str) -> Tuple[str, ...]:
    reasons = []
    if calibration.side != side:
        reasons.append(f"loaded side is {calibration.side!r}, expected {side!r}")
    if calibration.signal_version != CURRENT_SIGNAL_VERSION:
        reasons.append(
            f"signal_version={calibration.signal_version}, expected "
            f"{CURRENT_SIGNAL_VERSION}"
        )
    for attr, capture in (
        ("has_rest", "C/rest"),
        ("has_full_opposition", "V/opposition"),
        ("has_thumb_bend", "B/thumb bend"),
        ("has_full_fist", "G/full fist"),
    ):
        if not bool(getattr(calibration, attr, False)):
            reasons.append(f"missing {capture} capture")
    if len(getattr(calibration, "rest_quats", ())) != 20:
        reasons.append("rest_quats must contain 20 nodes")
    if getattr(calibration, "palm_basis", None) is None:
        reasons.append("missing calibrated palm_basis")
    expected = set(_expected_long_finger_joints(side))
    missing_zero = sorted(expected - set(getattr(calibration, "finger_zero_rad", {})))
    missing_full = sorted(expected - set(getattr(calibration, "finger_full_rad", {})))
    if missing_zero:
        reasons.append(f"missing finger rest joints: {missing_zero}")
    if missing_full:
        reasons.append(f"missing finger fist joints: {missing_full}")
    thumb_status, thumb_reason = thumb_task_flex_status(calibration)
    if thumb_status != "task-space":
        reasons.append(f"thumb task calibration not ready: {thumb_reason}")
    return tuple(reasons)


def load_strict_calibration(
    path: str, side: str, *, allow_incomplete: bool = False,
) -> CalibrationInfo:
    """Load one current, side-specific C/V/B/G calibration and hash its bytes.

    ``load_calibration`` intentionally returns an uncalibrated object for a
    missing/corrupt GUI file.  A command source must fail closed instead, so we
    first validate the file and identity explicitly and then inspect the
    migrated model's readiness flags.
    """
    if side not in ("left", "right"):
        raise SonicGloveSourceError(f"invalid calibration side {side!r}")
    resolved = os.path.realpath(os.path.expanduser(path))
    try:
        raw = Path(resolved).read_bytes()
    except OSError as exc:
        raise SonicGloveSourceError(
            f"{side} calibration is required and unreadable: {resolved}: {exc}"
        ) from exc
    try:
        document = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SonicGloveSourceError(
            f"{side} calibration is not valid JSON: {resolved}: {exc}"
        ) from exc
    if type(document) is not dict:
        raise SonicGloveSourceError(f"{side} calibration root must be an object")
    if document.get("side") != side:
        raise SonicGloveSourceError(
            f"{side} calibration file declares side={document.get('side')!r}: {resolved}"
        )
    if document.get("signal_version") != CURRENT_SIGNAL_VERSION:
        raise SonicGloveSourceError(
            f"{side} calibration must declare current signal_version="
            f"{CURRENT_SIGNAL_VERSION}: {resolved}"
        )
    try:
        calibration = load_calibration(
            resolved, side=side, fail_soft=False)
    except Exception as exc:
        raise SonicGloveSourceError(
            f"{side} calibration could not be decoded: {resolved}: {exc}"
        ) from exc
    reasons = _calibration_incomplete_reasons(calibration, side)
    if reasons and not allow_incomplete:
        raise SonicGloveSourceError(
            f"{side} calibration is incomplete ({'; '.join(reasons)}): {resolved}"
        )
    return CalibrationInfo(
        side=side,
        path=resolved,
        sha256=hashlib.sha256(raw).hexdigest(),
        signal_version=calibration.signal_version,
        complete=not reasons,
        incomplete_reasons=reasons,
        calibration=calibration,
    )


def load_dual_calibrations(
    left_path: str, right_path: str, *, allow_incomplete: bool = False,
) -> Dict[str, CalibrationInfo]:
    left_resolved = os.path.realpath(os.path.expanduser(left_path))
    right_resolved = os.path.realpath(os.path.expanduser(right_path))
    if left_resolved == right_resolved:
        raise SonicGloveSourceError(
            "left and right calibration paths must be distinct; mirroring one "
            "calibration into both hands is forbidden"
        )
    return {
        "left": load_strict_calibration(
            left_resolved, "left", allow_incomplete=allow_incomplete
        ),
        "right": load_strict_calibration(
            right_resolved, "right", allow_incomplete=allow_incomplete
        ),
    }


@dataclass(frozen=True)
class SideSample:
    side: str
    frame: Optional[Any]
    target: NormalizedVector
    valid: bool
    reason: str = ""

    def __post_init__(self) -> None:
        if self.side not in ("left", "right"):
            raise ValueError(f"invalid side {self.side!r}")
        checked = normalized_vector(self.target, f"{self.side}.target")
        object.__setattr__(self, "target", checked)
        if type(self.valid) is not bool:
            raise TypeError(f"{self.side}.valid must be bool")
        if self.frame is not None:
            frame_side = getattr(self.frame, "side", self.side)
            if frame_side != self.side:
                raise ValueError(
                    f"{self.side} sample contains {frame_side!r} frame (mirror/swap)"
                )

    @property
    def source_frame_index(self) -> int:
        if self.frame is None:
            return 0
        value = getattr(self.frame, "frame_index", 0)
        return int(value) if int(value) >= 0 else 0


@dataclass(frozen=True)
class PairSampleMetadata:
    """Atomic callback identity carried only by the skeleton-task source."""

    pair_sequence: int
    callback_index: int
    recv_monotonic_ns: int

    def __post_init__(self) -> None:
        for field in ("pair_sequence", "callback_index", "recv_monotonic_ns"):
            value = getattr(self, field)
            if type(value) is not int or value < 0:
                raise ValueError(f"{field} must be a non-negative built-in int")


@dataclass(frozen=True)
class DualSourceSample:
    left: SideSample
    right: SideSample
    pair_metadata: Optional[PairSampleMetadata] = None
    retarget_evidence: Optional[Mapping[str, Any]] = None

    def __post_init__(self) -> None:
        if self.left.side != "left" or self.right.side != "right":
            raise ValueError("dual sample must contain left then right; swapping is forbidden")
        if self.pair_metadata is not None and not isinstance(
            self.pair_metadata, PairSampleMetadata
        ):
            raise TypeError("pair_metadata must be PairSampleMetadata or None")
        if self.retarget_evidence is not None:
            if not isinstance(self.retarget_evidence, Mapping):
                raise TypeError("retarget_evidence must be a mapping or None")
            # Freeze the top-level evidence snapshot so a later command write
            # cannot silently acquire fields from a reused mutable dictionary.
            object.__setattr__(
                self, "retarget_evidence", dict(self.retarget_evidence)
            )


class LiveDualGloveSource:
    """One Virdyn callback stream with independent left/right freshness."""

    wire_source = "glove"

    def __init__(
        self, reader: GloveStreamReader, calibrations: Mapping[str, CalibrationInfo],
        *, max_age_ms: float = 100.0,
        retarget_source: str = REVO2_SOURCE_SDK_POSITION,
        actuated_sides: Sequence[str] = CANONICAL_SIDE_ORDER,
    ) -> None:
        if max_age_ms <= 0 or not math.isfinite(max_age_ms):
            raise ValueError("max_age_ms must be finite and > 0")
        self.reader = reader
        self.calibrations = dict(calibrations)
        if set(self.calibrations) != {"left", "right"}:
            raise ValueError("calibrations must contain exactly left and right")
        self.max_age_ms = float(max_age_ms)
        if retarget_source not in REVO2_SOLVE_SOURCES:
            raise ValueError(
                f"retarget_source must be one of {REVO2_SOLVE_SOURCES}"
            )
        self.retarget_source = retarget_source
        self.actuated_sides = canonical_actuated_sides(
            actuated_sides, "actuated_sides"
        )
        self.retarget_config = None
        self._retarget_controllers: Dict[str, Any] = {}
        self._reader_started = False

    @property
    def retarget_identity(self) -> Dict[str, Any]:
        """Serializable identity for evidence and recording provenance."""
        if self.retarget_config is None or not self._retarget_controllers:
            raise SonicGloveSourceError(
                "retarget runtime is unavailable before successful glove start"
            )
        return runtime_default_retarget_identity(
            self.retarget_source, self.retarget_config
        )

    @property
    def planned_retarget_identity(self) -> Dict[str, Any]:
        """Dependency-free identity available before the SDK is started."""
        return planned_default_retarget_identity(self.retarget_source)

    def start(self) -> int:
        if self._reader_started:
            raise SonicGloveSourceError("live glove source is already started")
        try:
            state = self.reader.start()
        except Exception:
            # GloveStreamReader.start can fail after allocating the vendor
            # object. Its stop() is idempotent and is the only safe cleanup.
            self.reader.stop()
            self._reader_started = False
            raise
        self._reader_started = True
        if not _virdyn_connect_state_supports(state, self.actuated_sides):
            return state
        try:
            config, controller_type = _load_retarget_runtime()
            controllers = {
                side: controller_type(
                    side=side,
                    source=self.retarget_source,
                    calibration=self.calibrations[side].calibration,
                    config=config,
                )
                for side in self.actuated_sides
            }
            actual_identity = runtime_default_retarget_identity(
                self.retarget_source, config
            )
            if actual_identity != self.planned_retarget_identity:
                raise SonicGloveSourceError(
                    "lazy retarget config does not match startup evidence identity"
                )
        except Exception:
            # If post-Initial controller setup fails, close the SDK immediately
            # and leave sample() fail-closed. run_source() may call stop() again.
            self.reader.stop()
            self._reader_started = False
            self.retarget_config = None
            self._retarget_controllers = {}
            raise
        self.retarget_config = config
        self._retarget_controllers = controllers
        return state

    def stop(self) -> None:
        # Clear the flag first: the vendor DisConnect() can raise, and leaving
        # it set made a later start() fail with "already started", which turned
        # the bounded connect retry into no retry at all.
        started, self._reader_started = self._reader_started, False
        if started:
            self.reader.stop()
        self.retarget_config = None
        self._retarget_controllers = {}

    def _sample_side(self, side: str, now_ns: int) -> SideSample:
        if side not in self.actuated_sides:
            return SideSample(side, None, ZERO_TARGET, False, "inactive_side")
        latest = self.reader.latest_left() if side == "left" else self.reader.latest()
        retarget = self._retarget_controllers.get(side)
        if retarget is None:
            return SideSample(
                side, latest, ZERO_TARGET, False, "retarget_not_started"
            )
        fresh = (
            self.reader.latest_left_fresh(self.max_age_ms)
            if side == "left"
            else self.reader.latest_fresh(self.max_age_ms)
        )
        if fresh is None:
            retarget.reset()
            return SideSample(side, latest, ZERO_TARGET, False, "missing_or_stale")
        try:
            result = retarget.update(fresh)
            target = raw_to_normalized(result.positions6_raw)
        except Exception as exc:
            # ``Revo2RetargetController.update`` also resets on failure.  Keep
            # the source-layer reset explicit so this discontinuity contract
            # remains true for any future controller implementation.
            retarget.reset()
            return SideSample(side, latest, ZERO_TARGET, False, f"solve_error:{exc}")
        return SideSample(side, fresh, target, True)

    def sample(self, now_ns: int) -> DualSourceSample:
        return DualSourceSample(
            left=self._sample_side("left", now_ns),
            right=self._sample_side("right", now_ns),
        )

    def finalize_sample(
        self, sample: DualSourceSample, now_ns: int,
    ) -> DualSourceSample:
        """Recheck each solved frame using this source's existing age policy."""
        sides = {"left": sample.left, "right": sample.right}
        for side in self.actuated_sides:
            active = sides[side]
            if active.valid and GloveStreamReader._fresh_frame(
                active.frame, self.max_age_ms, now_ns,
            ) is None:
                self._retarget_controllers[side].reset()
                sides[side] = replace(
                    active, target=ZERO_TARGET, valid=False,
                    reason="source_expired_before_send",
                )
        return replace(sample, left=sides["left"], right=sides["right"])


class LiveDualSkeletonTaskSource:
    """Opt-in atomic-pair source for simulation or configured field use."""

    wire_source = "glove"

    def __init__(
        self,
        reader: GloveStreamReader,
        *,
        capture_run_dir: str,
        bundle_dir: str,
        max_age_ms: float = 100.0,
        skeleton_live_policy: str = SKELETON_LIVE_POLICY_STRICT,
        actuated_sides: Sequence[str] = CANONICAL_SIDE_ORDER,
    ) -> None:
        if (
            type(max_age_ms) not in (int, float)
            or not math.isfinite(float(max_age_ms))
            or max_age_ms <= 0
        ):
            raise ValueError("max_age_ms must be finite and > 0")
        live_policy = validate_skeleton_live_policy(skeleton_live_policy)
        live_policy_config = skeleton_live_policy_config(live_policy)
        if float(max_age_ms) != live_policy_config["max_age_ms"]:
            raise ValueError(
                "{} requires max_age_ms={}".format(
                    live_policy, live_policy_config["max_age_ms"]
                )
            )
        expected_pair_gap = live_policy_config["pair_gap_enforced"]
        configured_pair_gap = getattr(reader, "enforce_pair_gap", None)
        if type(configured_pair_gap) is not bool:
            raise TypeError(
                "reader.enforce_pair_gap must be a built-in bool"
            )
        if configured_pair_gap is not expected_pair_gap:
            raise ValueError(
                "{} requires reader.enforce_pair_gap={}".format(
                    live_policy, expected_pair_gap
                )
            )
        self.reader = reader
        self.capture_run_dir = os.path.abspath(
            os.path.expanduser(os.fspath(capture_run_dir))
        )
        self.bundle_dir = os.path.abspath(os.path.expanduser(os.fspath(bundle_dir)))
        self.max_age_ms = float(max_age_ms)
        self.skeleton_live_policy = live_policy
        self.actuated_sides = canonical_actuated_sides(
            actuated_sides, "actuated_sides"
        )
        # Runtime behavior consults this public profile on every sample. Expose
        # read-only mapping semantics so callers cannot mutate behavior after
        # the planned identity has already been committed.
        self.skeleton_live_policy_config = MappingProxyType(
            dict(live_policy_config)
        )
        # This is deliberately evaluated during construction, before reader.start
        # can call Virdyn Initial(). The helper imports only the standard library.
        self._planned_identity = planned_skeleton_task_retarget_identity(
            self.bundle_dir,
            capture_run_dir=self.capture_run_dir,
            skeleton_live_policy=self.skeleton_live_policy,
        )
        self._runtime_identity: Optional[Dict[str, Any]] = None
        self._controllers: Dict[str, Any] = {}
        self._landmarks_from_sdk_positions = None
        self._features_from_landmarks = None
        self._limit_command = None
        self._reader_started = False
        self._last_pair_sequence: Optional[int] = None
        self._last_pair_sample: Optional[DualSourceSample] = None
        self._last_single_key: Optional[Tuple[int, int]] = None
        self._last_single_sample: Optional[DualSourceSample] = None
        self._slew_baseline = {
            "left": (0, 0, 0, 0, 0, 0),
            "right": (0, 0, 0, 0, 0, 0),
        }
        self._quality_baseline = {"left": None, "right": None}
        # None preserves standalone source sampling. The command loop manages
        # actuator slew explicitly and commits it only after a successful send.
        self._command_slew_enabled: Optional[bool] = None
        self._slew_feedback_raw: Dict[str, tuple[int, ...]] = {}

    @property
    def planned_retarget_identity(self) -> Dict[str, Any]:
        return json.loads(json.dumps(self._planned_identity, allow_nan=False))

    @property
    def retarget_identity(self) -> Dict[str, Any]:
        if self._runtime_identity is None or not self._controllers:
            raise SonicGloveSourceError(
                "skeleton-task runtime is unavailable before successful start"
            )
        return json.loads(json.dumps(self._runtime_identity, allow_nan=False))

    def start(self) -> int:
        if self._reader_started:
            raise SonicGloveSourceError(
                "live skeleton-task glove source is already started"
            )
        try:
            state = self.reader.start()
        except Exception:
            self.reader.stop()
            self._reader_started = False
            raise
        self._reader_started = True
        if type(state) is not int:
            self.reader.stop()
            self._reader_started = False
            raise SonicGloveSourceError(
                "Virdyn connect state must be a built-in int"
            )
        if not _virdyn_connect_state_supports(state, self.actuated_sides):
            return state
        try:
            (
                load_bundle,
                landmarks_from_sdk_positions,
                features_from_landmarks,
                controller_type,
                limit_command,
            ) = _load_skeleton_task_runtime()
            loaded = load_bundle(
                self.bundle_dir,
                capture_run_dir=self.capture_run_dir,
            )
            actual_identity = dict(loaded.retarget_identity)
            # The strict bundle loader commits to the calibration snapshot.  The
            # source owns the live timing/interpolation policy, so replace only
            # that explicit runtime field before the fail-closed equality check.
            strict_policy_config = skeleton_live_policy_config(
                SKELETON_LIVE_POLICY_STRICT
            )
            if (
                actual_identity.get("skeleton_live_policy")
                != SKELETON_LIVE_POLICY_STRICT
                or actual_identity.get("skeleton_live_policy_config")
                != strict_policy_config
                or actual_identity.get("command_output")
                != strict_policy_config["command_output"]
            ):
                raise SonicGloveSourceError(
                    "verified skeleton-task identity has an unexpected live policy"
                )
            actual_identity["skeleton_live_policy"] = self.skeleton_live_policy
            actual_identity["skeleton_live_policy_config"] = dict(
                self.skeleton_live_policy_config
            )
            actual_identity["command_output"] = self.skeleton_live_policy_config[
                "command_output"
            ]
            if actual_identity != self._planned_identity:
                raise SonicGloveSourceError(
                    "verified skeleton-task runtime identity does not match "
                    "the pre-Initial startup identity"
                )
            artifacts = loaded.artifacts
            if not self.skeleton_live_policy_config["enforce_thumb_support"]:
                controllers = {
                    side: controller_type(
                        getattr(artifacts, side).calibration,
                        enforce_thumb_support=False,
                    )
                    for side in self.actuated_sides
                }
            else:
                controllers = {
                    side: controller_type(getattr(artifacts, side).calibration)
                    for side in self.actuated_sides
                }
        except Exception:
            self.reader.stop()
            self._reader_started = False
            self._runtime_identity = None
            self._controllers = {}
            self._landmarks_from_sdk_positions = None
            self._features_from_landmarks = None
            self._limit_command = None
            raise
        self._runtime_identity = actual_identity
        self._controllers = controllers
        self._landmarks_from_sdk_positions = landmarks_from_sdk_positions
        self._features_from_landmarks = features_from_landmarks
        self._limit_command = limit_command
        self._last_pair_sequence = None
        self._last_pair_sample = None
        self._last_single_key = None
        self._last_single_sample = None
        self._slew_baseline = {
            "left": (0, 0, 0, 0, 0, 0),
            "right": (0, 0, 0, 0, 0, 0),
        }
        self._quality_baseline = {"left": None, "right": None}
        self._command_slew_enabled = None
        self._slew_feedback_raw = {}
        return state

    def stop(self) -> None:
        # Clear the flag first; see LiveDualGloveSource.stop.
        started, self._reader_started = self._reader_started, False
        if started:
            self.reader.stop()
        self._runtime_identity = None
        self._controllers = {}
        self._landmarks_from_sdk_positions = None
        self._features_from_landmarks = None
        self._limit_command = None
        self._last_pair_sequence = None
        self._last_pair_sample = None
        self._last_single_key = None
        self._last_single_sample = None
        self._slew_baseline = {
            "left": (0, 0, 0, 0, 0, 0),
            "right": (0, 0, 0, 0, 0, 0),
        }
        self._quality_baseline = {"left": None, "right": None}
        self._command_slew_enabled = None
        self._slew_feedback_raw = {}

    def _reset_both(self) -> None:
        for controller in self._controllers.values():
            controller.reset()
        self._quality_baseline = {"left": None, "right": None}

    def prepare_command(
        self, controller: DualGloveCommandController, *, mode: Optional[str],
    ) -> None:
        """Join strict actuator slew to the existing accepted ARM feedback."""
        if self.skeleton_live_policy_config["command_output"] != "limited_raw":
            return
        enable_requested = (controller._mode() if mode is None else mode) == "enable"
        was_enabled = self._command_slew_enabled
        # The parent intentionally suppresses the first ENABLE write. Until
        # that existing handshake completes, candidates keep their measured
        # join anchor even when new input pairs and successful sends arrive.
        self._command_slew_enabled = (
            enable_requested and controller.phase == "enabled"
        )
        if not enable_requested:
            self._slew_feedback_raw = {}
            return
        if was_enabled is True or self._slew_feedback_raw:
            return
        # The existing ARM -> ENABLE handshake already requires owned, validated
        # feedback. position_raw is mandatory in that same contract; no new
        # physical calibration or feedback threshold is introduced here.
        feedback = controller.last_feedback
        if feedback is None or feedback.session_id != controller.session_id:
            raise SonicGloveSourceError(
                "strict slew join requires the existing owned ARM feedback"
            )
        self._slew_feedback_raw = {
            side: feedback_hand(feedback, side).position_raw
            for side in self.actuated_sides
        }
        for side, raw in self._slew_feedback_raw.items():
            self._slew_baseline[side] = tuple(
                value * maximum // 1000
                for value, maximum in zip(raw, SKELETON_TASK_MODEL_COMMAND_MAX)
            )

    def _limit_slew(self, side: str, requested: Sequence[int]) -> tuple[int, ...]:
        baseline = self._slew_baseline[side]
        raw = self._slew_feedback_raw.get(side)
        if raw is not None:
            # Hardware thumb raw can be odd (model raw is hardware raw / 2).
            # Round the initial anchor toward the requested direction's safe
            # side so quantization never adds a hardware raw unit to the step.
            baseline = tuple(
                (value * maximum + (999 if want * 1000 < value * maximum else 0))
                // 1000
                for value, maximum, want in zip(
                    raw, SKELETON_TASK_MODEL_COMMAND_MAX, requested,
                )
            )
        return tuple(self._limit_command(
            baseline, requested, max_delta=SKELETON_TASK_MAX_DELTA_RAW,
        ))

    def _rejoin_cached_sample(self, sample: DualSourceSample) -> DualSourceSample:
        requested = sample.retarget_evidence["requested_raw"]
        limited = {
            side: self._limit_slew(side, requested[side])
            for side in self.actuated_sides
        }
        sides = {"left": sample.left, "right": sample.right}
        for side in self.actuated_sides:
            sides[side] = replace(
                sides[side],
                target=skeleton_task_model_raw_to_normalized(limited[side]),
                reason="rejoined_measured_position",
            )
        evidence = dict(sample.retarget_evidence)
        evidence["limited_raw"] = {
            side: list(raw) for side, raw in limited.items()
        }
        return replace(
            sample, left=sides["left"], right=sides["right"],
            retarget_evidence=evidence,
        )

    def command_sent(
        self, command: Mapping[str, Any], sample: DualSourceSample,
    ) -> None:
        """Commit only a fresh, valid ENABLE target successfully sent."""
        if self._command_slew_enabled is not True or command["mode"] != "enable":
            return
        sides = {"left": sample.left, "right": sample.right}
        if not all(sides[side].valid for side in self.actuated_sides):
            return
        limited = sample.retarget_evidence["limited_raw"]
        for side in self.actuated_sides:
            self._slew_baseline[side] = skeleton_task_model_raw_vector(limited[side])
        self._slew_feedback_raw = {}

    def finalize_sample(
        self, sample: DualSourceSample, now_ns: int,
    ) -> DualSourceSample:
        """Recheck this sample's receive age after solve, without resampling.

        A newer reader callback cannot refresh an older solved target. This is
        the source's same freshness policy at the command construction boundary.
        """
        if len(self.actuated_sides) == 1:
            side = self.actuated_sides[0]
            active = sample.left if side == "left" else sample.right
            if not active.valid:
                return sample
            if GloveStreamReader._fresh_frame(
                active.frame, self.max_age_ms, now_ns,
            ) is None:
                return self._invalid_single(
                    side, "source_expired_before_send", frame=active.frame,
                    key=self._single_frame_key(active.frame, side),
                )
            return sample
        if not sample.left.valid or not sample.right.valid:
            return sample
        metadata = sample.pair_metadata
        if metadata is None:
            return self._invalid_pair("missing_atomic_pair_before_send")
        pair = DualGloveFramePair(
            metadata.pair_sequence, metadata.callback_index,
            metadata.recv_monotonic_ns, sample.left.frame, sample.right.frame,
        )
        if GloveStreamReader._fresh_pair(
            pair, self.max_age_ms, now_ns,
        ) is None:
            return self._invalid_pair(
                "source_expired_before_send", pair=pair, metadata=metadata,
                cache=True,
            )
        return sample

    @staticmethod
    def _metadata(pair: Any) -> PairSampleMetadata:
        metadata = PairSampleMetadata(
            pair_sequence=getattr(pair, "pair_sequence"),
            callback_index=getattr(pair, "callback_index"),
            recv_monotonic_ns=getattr(pair, "recv_monotonic_ns"),
        )
        for side in ("left", "right"):
            frame = getattr(pair, side)
            if getattr(frame, "side", None) != side:
                raise ValueError(f"atomic pair contains swapped {side} frame")
            if getattr(frame, "is_update", None) is not True:
                raise ValueError(f"atomic pair {side} frame is not an update")
            if getattr(frame, "recv_monotonic_ns", None) != metadata.recv_monotonic_ns:
                raise ValueError(
                    f"atomic pair {side} frame timestamp does not match pair"
                )
        return metadata

    @staticmethod
    def _safe_frame(pair: Any, side: str) -> Optional[Any]:
        frame = getattr(pair, side, None)
        return frame if getattr(frame, "side", None) == side else None

    def _invalid_pair(
        self,
        reason: str,
        *,
        pair: Optional[Any] = None,
        metadata: Optional[PairSampleMetadata] = None,
        cache: bool = False,
    ) -> DualSourceSample:
        self._reset_both()
        if self._command_slew_enabled is not None:
            self._command_slew_enabled = False
            self._slew_feedback_raw = {}
        sample = DualSourceSample(
            SideSample(
                "left",
                None if pair is None else self._safe_frame(pair, "left"),
                ZERO_TARGET,
                False,
                reason,
            ),
            SideSample(
                "right",
                None if pair is None else self._safe_frame(pair, "right"),
                ZERO_TARGET,
                False,
                reason,
            ),
            pair_metadata=metadata,
            retarget_evidence={
                "status": "invalid",
                "reason": reason,
                "skeleton_live_policy": self.skeleton_live_policy,
                "skeleton_live_policy_config": dict(
                    self.skeleton_live_policy_config
                ),
                "command_output": self.skeleton_live_policy_config[
                    "command_output"
                ],
            },
        )
        if reason == "missing_or_stale_atomic_pair":
            snapshot = getattr(self.reader, "diagnostic_snapshot", None)
            if snapshot is not None:
                try:
                    sample.retarget_evidence["reader_diagnostics"] = snapshot()
                except Exception as exc:
                    # Diagnostics never decide command validity or readiness.
                    sample.retarget_evidence["reader_diagnostics"] = {
                        "error": f"{type(exc).__name__}:{exc}"
                    }
        if cache and metadata is not None:
            self._last_pair_sequence = metadata.pair_sequence
            self._last_pair_sample = sample
        return sample

    def _require_sensor_quality(self, frame: Any, side: str) -> tuple[int, ...]:
        states = getattr(frame, "sensor_states", None)
        validate_mhand_pro_sensor_states(
            states, f"{side} sensor_states", allow_badmag=True)
        validate_mhand_pro_quaternion_quality(
            getattr(frame, "quaternions", None), f"{side} quaternions")
        previous = self._quality_baseline[side]
        if previous is not None:
            validate_mhand_pro_frame_continuity(
                previous[0], previous[1],
                getattr(frame, "positions", None),
                getattr(frame, "quaternions", None),
                f"{side} adjacent frame",
            )
        return mhand_pro_badmag_node_indices(
            states, f"{side} sensor_states")

    @staticmethod
    def _single_frame_key(frame: Any, side: str) -> Tuple[int, int]:
        if getattr(frame, "side", None) != side:
            raise ValueError(f"single-side source contains swapped {side} frame")
        if getattr(frame, "is_update", None) is not True:
            raise ValueError(f"single-side {side} frame is not an update")
        frame_index = getattr(frame, "frame_index", None)
        received = getattr(frame, "recv_monotonic_ns", None)
        if type(frame_index) is not int or frame_index < 0:
            raise ValueError(f"single-side {side} frame_index is invalid")
        if type(received) is not int or received < 0:
            raise ValueError(
                f"single-side {side} recv_monotonic_ns is invalid"
            )
        return frame_index, received

    @staticmethod
    def _inactive_side(side: str) -> SideSample:
        return SideSample(side, None, ZERO_TARGET, False, "inactive_side")

    def _single_dual_sample(
        self,
        side: str,
        active: SideSample,
        *,
        evidence: Mapping[str, Any],
    ) -> DualSourceSample:
        sides = {
            "left": self._inactive_side("left"),
            "right": self._inactive_side("right"),
        }
        sides[side] = active
        return DualSourceSample(
            sides["left"],
            sides["right"],
            retarget_evidence=evidence,
        )

    def _invalid_single(
        self,
        side: str,
        reason: str,
        *,
        frame: Optional[Any] = None,
        key: Optional[Tuple[int, int]] = None,
        reset: bool = True,
    ) -> DualSourceSample:
        if reset:
            controller = self._controllers.get(side)
            if controller is not None:
                controller.reset()
            self._quality_baseline[side] = None
            if self._command_slew_enabled is not None:
                self._command_slew_enabled = False
                self._slew_feedback_raw = {}
        sample = self._single_dual_sample(
            side,
            SideSample(side, frame, ZERO_TARGET, False, reason),
            evidence={
                "status": "invalid",
                "reason": reason,
                "actuated_sides": list(self.actuated_sides),
                "skeleton_live_policy": self.skeleton_live_policy,
                "skeleton_live_policy_config": dict(
                    self.skeleton_live_policy_config
                ),
                "command_output": self.skeleton_live_policy_config[
                    "command_output"
                ],
            },
        )
        if key is not None:
            self._last_single_key = key
            self._last_single_sample = sample
        return sample

    def _sample_single(self, now_ns: int) -> DualSourceSample:
        side = self.actuated_sides[0]
        frame = (
            self.reader.latest_left_fresh(self.max_age_ms)
            if side == "left"
            else self.reader.latest_fresh(self.max_age_ms)
        )
        if frame is None:
            return self._invalid_single(side, "missing_or_stale")
        try:
            key = self._single_frame_key(frame, side)
        except (AttributeError, TypeError, ValueError) as exc:
            return self._invalid_single(
                side, f"invalid_single_frame:{exc}", frame=frame
            )
        if key == self._last_single_key:
            previous = self._last_single_sample
            active_previous = (
                None if previous is None
                else previous.left if side == "left" else previous.right
            )
            if (
                self._slew_feedback_raw
                and active_previous is not None
                and active_previous.valid
            ):
                return self._rejoin_cached_sample(previous)
            if (
                self.skeleton_live_policy_config["duplicate_valid_hold"]
                and previous is not None
            ):
                active_previous = (
                    previous.left if side == "left" else previous.right
                )
                if active_previous.valid:
                    return self._single_dual_sample(
                        side,
                        SideSample(
                            side,
                            frame,
                            active_previous.target,
                            True,
                            "continuous_hold",
                        ),
                        evidence={
                            "status": "continuous_hold",
                            "reason": "no_new_single_frame",
                            "actuated_sides": list(self.actuated_sides),
                            "skeleton_live_policy": self.skeleton_live_policy,
                            "skeleton_live_policy_config": dict(
                                self.skeleton_live_policy_config
                            ),
                            "command_output": self.skeleton_live_policy_config[
                                "command_output"
                            ],
                        },
                    )
            return self._invalid_single(
                side,
                "duplicate_single_frame_hold",
                frame=frame,
                reset=False,
            )

        try:
            badmag_nodes = self._require_sensor_quality(frame, side)
            landmarks = self._landmarks_from_sdk_positions(
                frame.positions,
                side=side,
                sensor_states=frame.sensor_states,
            )
            validate_mhand_pro_sdk_landmarks(
                frame.positions,
                landmarks,
                f"{side} sdk-position geometry",
            )
            quality_candidate = (
                tuple(tuple(row) for row in frame.positions),
                tuple(tuple(row) for row in frame.quaternions),
            )
            if badmag_nodes and self._quality_baseline[side] is None:
                warmup = self._invalid_single(
                    side,
                    "badmag_quality_warmup",
                    frame=frame,
                    key=key,
                )
                self._quality_baseline[side] = quality_candidate
                return warmup
            feature = self._features_from_landmarks(landmarks)
            if getattr(feature, "side", None) != side:
                raise ValueError(
                    f"{side} feature conversion returned "
                    f"{getattr(feature, 'side', None)!r}"
                )
            requested = tuple(self._controllers[side].update(feature))
            thumb_support = None
            if self.skeleton_live_policy == SKELETON_LIVE_POLICY_PHYSICAL_EXISTING_MAP:
                thumb_support = self._controllers[side].thumb_support_diagnostics(
                    feature, relaxed=True)
            active_contact = getattr(
                self._controllers[side], "active_contact", None
            )
            if (
                self.skeleton_live_policy_config["command_output"]
                == "requested_raw"
            ):
                output_raw = skeleton_task_model_raw_vector(requested)
                limited = None
            else:
                limited = self._limit_slew(side, requested)
                output_raw = limited
            normalized = skeleton_task_model_raw_to_normalized(output_raw)
            retarget_evidence = {
                "status": "valid",
                "actuated_sides": list(self.actuated_sides),
                "skeleton_live_policy": self.skeleton_live_policy,
                "skeleton_live_policy_config": dict(
                    self.skeleton_live_policy_config
                ),
                "command_output": self.skeleton_live_policy_config[
                    "command_output"
                ],
                "requested_raw": {side: list(requested)},
                "finger_curl": {
                    side: _telemetry_vector(
                        getattr(feature, "finger_curl", None), 4
                    )
                },
                "active_contact": {side: active_contact},
                "sensor_quality": {
                    side: {
                        "status": (
                            "warning_badmag" if badmag_nodes else "well"
                        ),
                        "badmag_node_indices": list(badmag_nodes),
                    }
                },
            }
            if limited is not None:
                retarget_evidence["limited_raw"] = {
                    side: list(limited)
                }
                retarget_evidence["slew_max_delta_raw"] = list(
                    SKELETON_TASK_MAX_DELTA_RAW
                )
            if thumb_support is not None:
                retarget_evidence["thumb_support"] = {side: thumb_support}
            sample = self._single_dual_sample(
                side,
                SideSample(side, frame, normalized, True),
                evidence=retarget_evidence,
            )
        except Exception as exc:
            return self._invalid_single(
                side,
                f"skeleton_task_error:{type(exc).__name__}:{exc}",
                frame=frame,
                key=key,
            )
        if limited is not None and self._command_slew_enabled is None:
            self._slew_baseline[side] = limited
        self._quality_baseline[side] = quality_candidate
        self._last_single_key = key
        self._last_single_sample = sample
        return sample

    def sample(self, now_ns: int) -> DualSourceSample:
        if not self._controllers:
            if len(self.actuated_sides) == 1:
                return self._invalid_single(
                    self.actuated_sides[0], "skeleton_task_not_started"
                )
            return self._invalid_pair("skeleton_task_not_started")
        if len(self.actuated_sides) == 1:
            return self._sample_single(now_ns)
        try:
            # The loop tick can precede a callback published while feedback is
            # drained. The reader latches the pair before sampling its clock.
            pair = self.reader.latest_pair_fresh(self.max_age_ms)
        except PairStreamFaultError as exc:
            self._reset_both()
            raise SonicGloveSourceError(
                f"atomic dual glove pair stream fault is fatal: {exc}"
            ) from exc
        if pair is None:
            return self._invalid_pair("missing_or_stale_atomic_pair")
        try:
            metadata = self._metadata(pair)
        except (AttributeError, TypeError, ValueError) as exc:
            return self._invalid_pair(
                f"invalid_atomic_pair:{exc}", pair=pair
            )
        if metadata.pair_sequence == self._last_pair_sequence:
            if self._last_pair_sample is None:
                raise SonicGloveSourceError(
                    "duplicate atomic pair has no cached retarget result"
                )
            if (
                self._slew_feedback_raw
                and self._last_pair_sample.left.valid
                and self._last_pair_sample.right.valid
            ):
                # Joining ENABLE re-limits this pair's requested target from
                # measured feedback; it does not advance contact/solve state.
                return self._rejoin_cached_sample(self._last_pair_sample)
            if (
                self.skeleton_live_policy_config["duplicate_valid_hold"]
                and self._last_pair_sample.left.valid
                and self._last_pair_sample.right.valid
            ):
                # A command tick can outpace the wireless callback. Within the
                # selected policy's freshness window, reuse only a previously
                # valid, already-sanitized atomic target. This does not advance
                # solve/contact/slew state or upgrade a rejected pair.
                return DualSourceSample(
                    SideSample(
                        "left",
                        pair.left,
                        self._last_pair_sample.left.target,
                        True,
                        "continuous_hold",
                    ),
                    SideSample(
                        "right",
                        pair.right,
                        self._last_pair_sample.right.target,
                        True,
                        "continuous_hold",
                    ),
                    pair_metadata=metadata,
                    retarget_evidence={
                        "status": "continuous_hold",
                        "reason": "no_new_atomic_pair",
                        "skeleton_live_policy": self.skeleton_live_policy,
                        "skeleton_live_policy_config": dict(
                            self.skeleton_live_policy_config
                        ),
                        "command_output": self.skeleton_live_policy_config[
                            "command_output"
                        ],
                    },
                )
            # Strict mode keeps the original fail-closed duplicate behavior.
            # Sim-continuous also lands here when the cached pair was invalid.
            return DualSourceSample(
                SideSample(
                    "left", pair.left, ZERO_TARGET, False,
                    "duplicate_atomic_pair_hold",
                ),
                SideSample(
                    "right", pair.right, ZERO_TARGET, False,
                    "duplicate_atomic_pair_hold",
                ),
                pair_metadata=metadata,
                retarget_evidence={
                    "status": "duplicate_hold",
                    "reason": "no_new_atomic_pair",
                    "skeleton_live_policy": self.skeleton_live_policy,
                    "skeleton_live_policy_config": dict(
                        self.skeleton_live_policy_config
                    ),
                    "command_output": self.skeleton_live_policy_config[
                        "command_output"
                    ],
                },
            )
        if (
            self._last_pair_sequence is not None
            and metadata.pair_sequence < self._last_pair_sequence
        ):
            self._reset_both()
            raise SonicGloveSourceError(
                "atomic pair_sequence rolled back without a reader fault"
            )

        try:
            requested = {}
            active_contacts = {}
            badmag_nodes = {}
            frames = {}
            landmarks_by_side = {}
            features_by_side = {}
            thumb_support = {}
            for side in ("left", "right"):
                frame = getattr(pair, side)
                frames[side] = frame
                badmag_nodes[side] = self._require_sensor_quality(frame, side)
                landmarks = self._landmarks_from_sdk_positions(
                    frame.positions,
                    side=side,
                    sensor_states=frame.sensor_states,
                )
                validate_mhand_pro_sdk_landmarks(
                    frame.positions, landmarks, f"{side} sdk-position geometry")
                landmarks_by_side[side] = landmarks

            quality_candidate = {
                side: (
                    tuple(tuple(row) for row in frames[side].positions),
                    tuple(tuple(row) for row in frames[side].quaternions),
                )
                for side in ("left", "right")
            }
            if (any(badmag_nodes.values())
                    and any(value is None
                            for value in self._quality_baseline.values())):
                warmup = self._invalid_pair(
                    "badmag_quality_warmup",
                    pair=pair,
                    metadata=metadata,
                    cache=True,
                )
                self._quality_baseline = quality_candidate
                return warmup

            for side in ("left", "right"):
                landmarks = landmarks_by_side[side]
                feature = self._features_from_landmarks(landmarks)
                if getattr(feature, "side", None) != side:
                    raise ValueError(
                        f"{side} feature conversion returned "
                        f"{getattr(feature, 'side', None)!r}"
                    )
                features_by_side[side] = feature
                requested[side] = tuple(self._controllers[side].update(feature))
                if self.skeleton_live_policy == SKELETON_LIVE_POLICY_PHYSICAL_EXISTING_MAP:
                    thumb_support[side] = self._controllers[side].thumb_support_diagnostics(
                        feature, relaxed=True)
                active_contacts[side] = getattr(
                    self._controllers[side], "active_contact", None
                )
            if self.skeleton_live_policy_config["command_output"] == "requested_raw":
                output_raw = {
                    side: skeleton_task_model_raw_vector(requested[side])
                    for side in ("left", "right")
                }
                limited = None
            else:
                limited = {
                    side: self._limit_slew(side, requested[side])
                    for side in ("left", "right")
                }
                output_raw = limited
            # Validate both policy-selected outputs before constructing either
            # side. Strict mode commits the slew baseline only after both
            # limiter results pass; sim-continuous never reads or advances it.
            normalized = {
                side: skeleton_task_model_raw_to_normalized(output_raw[side])
                for side in ("left", "right")
            }
            retarget_evidence = {
                "status": "valid",
                "skeleton_live_policy": self.skeleton_live_policy,
                "skeleton_live_policy_config": dict(
                    self.skeleton_live_policy_config
                ),
                "command_output": self.skeleton_live_policy_config[
                    "command_output"
                ],
                "requested_raw": {
                    side: list(requested[side])
                    for side in ("left", "right")
                },
                "finger_curl": {
                    side: _telemetry_vector(
                        getattr(features_by_side[side], "finger_curl", None), 4
                    )
                    for side in ("left", "right")
                },
                "active_contact": active_contacts,
                "sensor_quality": {
                    side: {
                        "status": (
                            "warning_badmag"
                            if badmag_nodes[side] else "well"
                        ),
                        "badmag_node_indices": list(badmag_nodes[side]),
                    }
                    for side in ("left", "right")
                },
            }
            if limited is not None:
                retarget_evidence["limited_raw"] = {
                    side: list(limited[side])
                    for side in ("left", "right")
                }
                retarget_evidence["slew_max_delta_raw"] = list(
                    SKELETON_TASK_MAX_DELTA_RAW
                )
            if thumb_support:
                retarget_evidence["thumb_support"] = thumb_support
            sample = DualSourceSample(
                SideSample("left", pair.left, normalized["left"], True),
                SideSample("right", pair.right, normalized["right"], True),
                pair_metadata=metadata,
                retarget_evidence=retarget_evidence,
            )
        except Exception as exc:
            return self._invalid_pair(
                f"skeleton_task_error:{type(exc).__name__}:{exc}",
                pair=pair,
                metadata=metadata,
                cache=True,
            )

        # Standalone sampling commits after both outputs validate. The command
        # loop instead commits in command_sent, after a fresh valid ENABLE is
        # sent; ARM/invalid/unsent output never advances that actuator baseline.
        if limited is not None and self._command_slew_enabled is None:
            self._slew_baseline = dict(limited)
        self._quality_baseline = quality_candidate
        self._last_pair_sequence = metadata.pair_sequence
        self._last_pair_sample = sample
        return sample


class DualReplayGloveSource:
    """Versioned dual recording adapter; diagnostic/reproducibility only."""

    wire_source = "manual_test"

    def __init__(
        self, path: str, *, speed: float = 1.0, loop: bool = False,
        max_age_ms: float = 100.0, sleep=None,
    ) -> None:
        if speed <= 0 or not math.isfinite(speed):
            raise ValueError("speed must be finite and > 0")
        if max_age_ms <= 0 or not math.isfinite(max_age_ms):
            raise ValueError("max_age_ms must be finite and > 0")
        self.reader = ReplayFrameSource(path, speed=speed, loop=loop, sleep=sleep)
        if self.reader.meta.get("schema") != "revo2.dual_recording.v2":
            raise SonicGloveSourceError("--replay requires revo2.dual_recording.v2")
        self.max_age_ns = int(max_age_ms * 1_000_000)
        self._seen_key: Dict[str, Optional[Tuple[int, int]]] = {
            "left": None,
            "right": None,
        }
        self._seen_ns = {"left": -1, "right": -1}
        self._hold_final_for_drain = False

    def start(self) -> int:
        return self.reader.start()

    def stop(self) -> None:
        self.reader.stop()

    def join(self, timeout: Optional[float] = None) -> None:
        self.reader.join(timeout)

    @property
    def finished(self) -> bool:
        return self.reader.playback_finished

    def hold_final_for_drain(self) -> None:
        """Keep the finite replay's final sample valid during bounded ACK drain."""
        if not self.finished:
            raise SonicGloveSourceError(
                "cannot hold replay final frame before playback has finished"
            )
        self._hold_final_for_drain = True

    def _side(self, side: str, frame: Any, now_ns: int) -> SideSample:
        if frame is None:
            return SideSample(side, None, ZERO_TARGET, False, "not_started")
        key = (int(frame.frame_index), id(frame))
        if key != self._seen_key[side]:
            self._seen_key[side] = key
            self._seen_ns[side] = now_ns
        locally_fresh = 0 <= now_ns - self._seen_ns[side] < self.max_age_ns
        locally_fresh = locally_fresh or bool(
            getattr(self, "_hold_final_for_drain", False)
        )
        valid = bool(frame.is_update and frame.target_valid and locally_fresh)
        reason = "" if valid else "recorded_invalid_or_stale"
        return SideSample(
            side, frame, raw_to_normalized(frame.positions), valid, reason
        )

    def sample(self, now_ns: int) -> DualSourceSample:
        return DualSourceSample(
            self._side("left", self.reader.latest_left(), now_ns),
            self._side("right", self.reader.latest(), now_ns),
        )


class DeterministicSimWaveSource:
    """Independent dual-hand deterministic target generator for diagnostics."""

    wire_source = "manual_test"

    def __init__(self, *, period_s: float = 2.0) -> None:
        if period_s <= 0 or not math.isfinite(period_s):
            raise ValueError("period_s must be finite and > 0")
        self.period_ns = int(period_s * 1_000_000_000)
        self._start_ns: Optional[int] = None
        self._index = 0

    def start(self) -> int:
        return 3

    def stop(self) -> None:
        return None

    @staticmethod
    def _frame(side: str, index: int, now_ns: int) -> GloveFrame:
        return GloveFrame(
            frame_index=index,
            power=0.0,
            frequency=50,
            positions=[(0.0, 0.0, 0.0)] * 20,
            quaternions=[(1.0, 0.0, 0.0, 0.0)] * 20,
            sensor_states=[0] * 20,
            side=side,
            is_update=True,
            recv_monotonic_ns=now_ns,
        )

    def sample(self, now_ns: int) -> DualSourceSample:
        if self._start_ns is None:
            self._start_ns = now_ns
        phase = 2.0 * math.pi * ((now_ns - self._start_ns) % self.period_ns) / self.period_ns
        # Deliberately different waveforms and phases: a mirror implementation
        # cannot accidentally pass an independence test.
        left = tuple(
            0.5 + 0.35 * math.sin(phase + i * 0.37) for i in range(6)
        )
        right = tuple(
            0.5 + 0.30 * math.cos(phase * 0.73 + i * 0.61) for i in range(6)
        )
        self._index += 1
        return DualSourceSample(
            SideSample("left", self._frame("left", self._index, now_ns), left, True),
            SideSample("right", self._frame("right", self._index, now_ns), right, True),
        )


class DualGloveCommandController:
    """Pure command builder with hold-last and feedback-gated arm/enable."""

    def __init__(
        self, *, session_id: Optional[str] = None,
        lease_ms: int = 200, source: str = "glove",
        actuated_sides: Sequence[str] = CANONICAL_SIDE_ORDER,
        command_schema: str = COMMAND_SCHEMA,
    ) -> None:
        self.session_id = session_id or str(uuid.uuid4())
        self.lease_ms = int(lease_ms)
        if self.lease_ms < 1:
            raise ValueError("lease_ms must be >= 1")
        if source not in ("glove", "manual_test"):
            raise ValueError("source must be glove or manual_test")
        self.source = source
        self.actuated_sides = canonical_actuated_sides(
            actuated_sides, "actuated_sides"
        )
        if command_schema not in (COMMAND_SCHEMA, COMMAND_SCHEMA_V3):
            raise ValueError("command_schema must be revo2.command.v2 or v3")
        if (
            command_schema == COMMAND_SCHEMA
            and self.actuated_sides != CANONICAL_SIDE_ORDER
        ):
            raise ValueError("revo2.command.v2 requires both actuated sides")
        self.command_schema = command_schema
        self.seq = 0
        self.control_frame_index = 0
        self._last_target = {"left": ZERO_TARGET, "right": ZERO_TARGET}
        self._last_frame_index = {"left": 0, "right": 0}
        self._phase = "arm"
        self._phase_first_seq: Optional[int] = None
        self._feedback_boot_id: Optional[str] = None
        self._feedback_seq: Optional[int] = None
        self._retired_feedback_boot_ids = set()
        self._sent_modes: Dict[int, str] = {}
        self._feedback_ready = False
        self._stop_acknowledged = False
        self._stop_requested = False
        self._owned_feedback_seen = False
        self._ownership_lost = False
        self.last_feedback: Optional[FeedbackPacketLike] = None
        self.last_feedback_received_ns: Optional[int] = None

    @property
    def phase(self) -> str:
        return self._phase

    @property
    def enabled(self) -> bool:
        return self._phase == "enabled" and self._feedback_ready

    @property
    def stop_acknowledged(self) -> bool:
        return self._stop_acknowledged

    @property
    def ownership_lost(self) -> bool:
        return self._ownership_lost

    def _mode(self) -> str:
        if self._phase == "stopped":
            return "stop"
        return "enable" if self._phase in ("enable", "enabled") else "arm"

    def _mode_ack_matches(
        self, packet: FeedbackPacketLike, expected: str
    ) -> bool:
        if packet.last_mode_seq > self.seq - 1:
            raise ContractError(
                "feedback acknowledges an unsent command sequence: "
                f"{packet.last_mode_seq} > {self.seq - 1}"
            )
        return self._sent_modes.get(packet.last_mode_seq) == expected

    def _mode_health_ok(self, packet: FeedbackPacketLike) -> bool:
        return (
            packet.lease_valid
            and not packet.mode_reject_reason
            and not packet.global_fault
            and all(
                feedback_hand(packet, side).state
                not in ("fault", "unavailable")
                and not feedback_hand(packet, side).fault
                and feedback_hand(packet, side).reject_reason != "cancel_pending"
                for side in self.actuated_sides
            )
        )

    def _all_hands_in_state(
        self, packet: FeedbackPacketLike, state: str
    ) -> bool:
        return all(
            feedback_hand(packet, side).state == state
            for side in self.actuated_sides
        )

    def _all_enabled(self, packet: FeedbackPacketLike) -> bool:
        return all(
            hand.state == "enabled"
            and hand.valid
            and not hand.fault
            and not hand.reject_reason
            for hand in (
                feedback_hand(packet, side)
                for side in self.actuated_sides
            )
        )

    def accept_feedback(self, value: Any) -> FeedbackPacketLike:
        received_ns = time.monotonic_ns()
        packet = validate_feedback(value)
        expected_feedback_schema = (
            FEEDBACK_SCHEMA_V3
            if self.command_schema == COMMAND_SCHEMA_V3
            else FEEDBACK_SCHEMA
        )
        if packet.schema != expected_feedback_schema:
            raise ContractError(
                "feedback schema does not match the pinned command schema"
            )
        if feedback_actuated_sides(packet) != self.actuated_sides:
            raise ContractError(
                "feedback actuated_sides does not match the pinned topology"
            )
        if packet.agent_boot_id in self._retired_feedback_boot_ids:
            raise ContractError(
                f"feedback boot id {packet.agent_boot_id!r} is retired"
            )
        if packet.agent_boot_id == self._feedback_boot_id:
            assert self._feedback_seq is not None
            if packet.feedback_seq <= self._feedback_seq:
                raise ContractError(
                    "feedback sequence rollback/duplicate: "
                    f"{packet.feedback_seq} <= {self._feedback_seq}"
                )
        elif self._feedback_boot_id is not None:
            self._retired_feedback_boot_ids.add(self._feedback_boot_id)
            # A new simulator/agent boot starts DISARMED even if the previous
            # process had acknowledged ENABLE.  Force a fresh two-step
            # handshake before any target can be applied again.
            self._phase = "arm"
            self._phase_first_seq = None
            self._feedback_ready = False
            self._stop_acknowledged = False
            self._stop_requested = False
            self._owned_feedback_seen = False
            self._ownership_lost = False
        self._feedback_boot_id = packet.agent_boot_id
        self._feedback_seq = packet.feedback_seq
        self.last_feedback = packet
        # Receipt is on this process's clock. agent_monotonic_ns belongs to
        # the remote G1 uptime and must never be subtracted from this value.
        self.last_feedback_received_ns = received_ns
        if packet.session_id != self.session_id:
            self._feedback_ready = False
            if self._owned_feedback_seen:
                self._ownership_lost = True
                raise ContractError(
                    "feedback changed to foreign session after ownership was "
                    f"established: {packet.session_id!r}"
                )
            return packet
        self._owned_feedback_seen = True
        healthy = self._mode_health_ok(packet)
        if (
            healthy
            and packet.accepted_mode == "stop"
            and self._mode_ack_matches(packet, "stop")
            and self._all_hands_in_state(packet, "stopped")
        ):
            self._phase = "stopped"
            self._feedback_ready = False
            self._stop_acknowledged = True
            return packet
        if self._phase_first_seq is None:
            return packet
        if (
            not self._stop_requested
            and self._phase in ("enable", "enabled")
            and (
                packet.accepted_mode in ("disarm", "stop")
                or packet.mode_reject_reason == "enable_requires_arm"
            )
        ):
            # The agent may stop/disarm autonomously on a local safety event.
            # Sending ENABLE forever from either state is a protocol deadlock;
            # restart the explicit ARM -> ENABLE handshake instead.
            self._phase = "arm"
            self._phase_first_seq = None
            self._feedback_ready = False
            return packet
        if not healthy:
            self._feedback_ready = False
            return packet
        if (
            self._phase == "arm"
            and packet.accepted_mode == "arm"
            and packet.last_mode_seq >= self._phase_first_seq
            and self._mode_ack_matches(packet, "arm")
            and self._all_hands_in_state(packet, "armed")
        ):
            self._phase = "enable"
            self._phase_first_seq = None
            self._feedback_ready = False
        elif (
            self._phase == "enable"
            and packet.accepted_mode == "enable"
            and packet.last_mode_seq >= self._phase_first_seq
            and self._mode_ack_matches(packet, "enable")
            and self._all_enabled(packet)
        ):
            self._phase = "enabled"
            self._feedback_ready = True
        elif self._phase == "enabled":
            self._feedback_ready = (
                packet.accepted_mode == "enable"
                and self._mode_ack_matches(packet, "enable")
                and self._all_enabled(packet)
            )
        return packet

    def _hand(self, sample: SideSample) -> Dict[str, Any]:
        side = sample.side
        if sample.valid:
            self._last_target[side] = sample.target
            self._last_frame_index[side] = sample.source_frame_index
        return {
            "target": list(self._last_target[side]),
            "valid": sample.valid,
            "source_frame_index": self._last_frame_index[side],
        }

    def build_command(
        self, sample: DualSourceSample, now_ns: int, *, mode: Optional[str] = None,
    ) -> Dict[str, Any]:
        if self._ownership_lost and mode != "stop":
            raise ContractError(
                "command ownership was lost to a foreign session; restart with "
                "a new session id after removing the competing publisher"
            )
        if type(now_ns) is not int or now_ns < 0:
            raise ValueError("now_ns must be a non-negative built-in int")
        selected_mode = self._mode() if mode is None else mode
        common = {
            "session_id": self.session_id,
            "seq": self.seq,
            "control_frame_index": self.control_frame_index,
            "sender_monotonic_ns": now_ns,
            "lease_ms": self.lease_ms,
            "source": self.source,
            "mode": selected_mode,
        }
        samples = {"left": sample.left, "right": sample.right}
        if self.command_schema == COMMAND_SCHEMA_V3:
            packet = {
                "schema": COMMAND_SCHEMA_V3,
                **common,
                "actuated_sides": list(self.actuated_sides),
                "hands": {
                    side: self._hand(samples[side])
                    for side in self.actuated_sides
                },
            }
        else:
            packet = {
                "schema": COMMAND_SCHEMA,
                **common,
                "left": self._hand(sample.left),
                "right": self._hand(sample.right),
            }
        validate_command(packet)
        self._sent_modes[self.seq] = selected_mode
        # A feedback ACK older than 2048 command frames is outside any useful
        # 200 ms lease and must not grow the ledger without bound.
        if len(self._sent_modes) > 2048:
            self._sent_modes.pop(next(iter(self._sent_modes)))
        if mode is None and self._phase_first_seq is None:
            self._phase_first_seq = self.seq
        self.seq += 1
        self.control_frame_index += 1
        return packet

    def build_stop(self, now_ns: int) -> Dict[str, Any]:
        self._feedback_ready = False
        self._stop_acknowledged = False
        self._stop_requested = True
        held = DualSourceSample(
            SideSample("left", None, self._last_target["left"], False, "stop"),
            SideSample("right", None, self._last_target["right"], False, "stop"),
        )
        return self.build_command(held, now_ns, mode="stop")

    def restart_handshake(self) -> None:
        """Explicit operator resume starts ARM again, preserving wire ownership."""
        self._phase = "arm"
        self._phase_first_seq = None
        self._feedback_ready = False
        self._stop_requested = self._stop_acknowledged = False


def _read_operator_actions(stream) -> tuple[str, ...]:
    """Drain owner pipe bytes without TextIO prefetch hiding a queued pause."""
    descriptor = stream.fileno()
    chunks = []
    # The owner writes single ASCII actions. Bound reads to one tick's small
    # control queue; no buffered text reads may compete for this descriptor.
    remaining = 4096
    while remaining:
        readable, _, _ = select.select((descriptor,), (), (), 0.0)
        if not readable:
            break
        data = os.read(descriptor, remaining)
        if not data:
            raise SonicGloveSourceError("operator control channel closed during hand follow")
        chunks.append(data)
        remaining -= len(data)
    return tuple(b"".join(chunks).decode("ascii", errors="replace"))


class OperatorHandFollow:
    """Reversible operator gating through the existing ARM/DISARM contract."""

    def __init__(self, *, gated: bool) -> None:
        self.engaged = not gated
        self.paused = False

    @property
    def command_mode(self) -> Optional[str]:
        return None if self.engaged else ("disarm" if self.paused else "arm")

    def handle_key(self, key: str, controller: DualGloveCommandController) -> Optional[str]:
        if key == "":
            raise SonicGloveSourceError("operator control channel closed during hand follow")
        if key.lower() == "p":
            self.engaged, self.paused = False, True
            controller.restart_handshake()
            return "paused"
        if key.lower() == "l" and not self.engaged:
            controller.restart_handshake()
            self.engaged, self.paused = True, False
            return "engaged"
        return None


def _frame_evidence(frame: Any) -> Optional[Dict[str, Any]]:
    if frame is None:
        return None
    nonfinite_count = 0

    def number(value: Any) -> Optional[float]:
        nonlocal nonfinite_count
        result = float(value)
        if math.isfinite(result):
            return result
        nonfinite_count += 1
        return None

    positions = getattr(frame, "positions", [])
    if len(positions) == 20:
        glove_positions = [[number(component) for component in p] for p in positions]
        recorded_target_raw = []
    elif len(positions) == 6:
        glove_positions = []
        recorded_target_raw = [number(component) for component in positions]
    else:
        glove_positions = []
        recorded_target_raw = []
    quaternions = [
        [number(component) for component in q]
        for q in getattr(frame, "quaternions", [])
    ]
    return {
        "side": getattr(frame, "side", ""),
        "frame_index": int(getattr(frame, "frame_index", 0)),
        "is_update": bool(getattr(frame, "is_update", getattr(frame, "isUpdate", False))),
        "recv_monotonic_ns": int(getattr(frame, "recv_monotonic_ns", 0)),
        "glove_node_positions_xyz": glove_positions,
        "recorded_target_raw": recorded_target_raw,
        "quaternions_wxyz": quaternions,
        "sensor_states": [int(v) for v in getattr(frame, "sensor_states", [])],
        "nonfinite_component_count": nonfinite_count,
    }


class EvidenceWriter:
    """Bounded asynchronous JSONL evidence outside the command hot path."""

    def __init__(
        self, path: str, *, session_id: str, source_mode: str,
        calibrations: Mapping[str, CalibrationInfo], argv: Sequence[str],
        calibration_hashes: Optional[Mapping[str, str]] = None,
        retarget_identity: Optional[Mapping[str, Any]] = None,
        command_schema: str = COMMAND_SCHEMA,
        actuated_sides: Sequence[str] = CANONICAL_SIDE_ORDER,
    ) -> None:
        self.path = path
        self._fh = None
        self._queue: queue.Queue[str | None] = queue.Queue(maxsize=256)
        self._thread: threading.Thread | None = None
        self._open_complete = threading.Event()
        self._open_succeeded = threading.Event()
        self._state_lock = threading.Lock()
        self._closed = False
        self.failure_reason = ""
        derived_hashes = {
            side: info.sha256 for side, info in calibrations.items()
        }
        self._calibration_hashes = dict(
            derived_hashes if calibration_hashes is None else calibration_hashes
        )
        session_payload = {
            "session_id": session_id,
            "source_mode": source_mode,
            "channel_order": list(CANONICAL_CHANNEL_ORDER),
            "command_schema": command_schema,
            "actuated_sides": list(
                canonical_actuated_sides(actuated_sides, "actuated_sides")
            ),
            "calibrations": {
                side: info.evidence_dict() for side, info in calibrations.items()
            },
            "argv": list(argv),
        }
        if retarget_identity is not None:
            # Evidence payloads are intentionally extensible.  Replay/sim-wave
            # omit this optional real-glove provenance field and retain their
            # previous v1 shape.
            session_payload["retarget"] = dict(retarget_identity)
        try:
            self._thread = threading.Thread(
                target=self._writer_loop,
                name="glove-evidence-writer",
                daemon=True,
            )
            self._thread.start()
        except BaseException as exc:
            self._thread = None
            self._fail(
                f"evidence_writer_start_failed:{type(exc).__name__}:{exc}"
            )
        else:
            if not self._open_complete.wait(
                CAPTURE_WRITER_OPEN_TIMEOUT_SECONDS
            ):
                self._fail("evidence_open_timeout")
        self.write("session_start", session_payload)

    @property
    def opened(self) -> bool:
        """Whether the output file was positively opened by the writer."""
        return self._open_succeeded.is_set()

    @property
    def failed(self) -> bool:
        """Whether capture persistence is latched unavailable."""
        with self._state_lock:
            return bool(self.failure_reason)

    @property
    def open_state(self) -> str:
        if self.failed:
            return "failed"
        if self.opened:
            return "opened"
        return "pending"

    def _fail(self, reason: str) -> None:
        with self._state_lock:
            if self.failure_reason:
                return
            self.failure_reason = reason
            self._open_complete.set()
        _emit_glove_source_status(
            "capture",
            "unavailable",
            reason,
            component="evidence",
        )

    def mark_unavailable(self, reason: str) -> None:
        self._fail(reason)

    def _accept_opened_file(self, fh: Any) -> bool:
        with self._state_lock:
            if self.failure_reason:
                return False
            self._fh = fh
            self._open_succeeded.set()
            self._open_complete.set()
        _emit_glove_source_status(
            "capture",
            "opened",
            "evidence_opened",
            component="evidence",
        )
        return True

    def _writer_loop(self) -> None:
        fh = None
        try:
            fh = open(self.path, "x", encoding="utf-8")
            if not self._accept_opened_file(fh):
                return
            while True:
                item = self._queue.get()
                if item is None:
                    fh.flush()
                    return
                fh.write(item)
                if self._queue.empty():
                    fh.flush()
        except BaseException as exc:
            self._fail(
                f"evidence_persistence_failed:{type(exc).__name__}:{exc}"
            )
        finally:
            try:
                if fh is not None:
                    fh.close()
            except BaseException:
                pass

    def write(self, event: str, payload: Mapping[str, Any]) -> bool:
        if (
            self._closed
            or not self.opened
            or self.failed
            or self._thread is None
        ):
            return False
        row = {
            "schema": EVIDENCE_SCHEMA,
            "event": event,
            "writer_wall_time_ns": time.time_ns(),
            "writer_monotonic_ns": time.monotonic_ns(),
            "calibration_sha256": self._calibration_hashes,
            "payload": dict(payload),
        }
        try:
            line = (
                json.dumps(row, allow_nan=False, separators=(",", ":"))
                + "\n"
            )
        except (TypeError, ValueError, UnicodeError) as exc:
            self._fail(
                f"evidence_encode_failed:{type(exc).__name__}:{exc}"
            )
            return False
        try:
            self._queue.put_nowait(line)
        except queue.Full:
            self._fail("evidence_queue_full")
            return False
        return True

    def command(self, command: Mapping[str, Any], sample: DualSourceSample) -> None:
        source_payload = {
            "left": {
                "valid": sample.left.valid,
                "reason": sample.left.reason,
                "raw_glove": _frame_evidence(sample.left.frame),
            },
            "right": {
                "valid": sample.right.valid,
                "reason": sample.right.reason,
                "raw_glove": _frame_evidence(sample.right.frame),
            },
        }
        if sample.pair_metadata is not None:
            source_payload["atomic_pair"] = asdict(sample.pair_metadata)
        if sample.retarget_evidence is not None:
            source_payload["retarget"] = dict(sample.retarget_evidence)
        self.write(
            "command",
            {
                "command": dict(command),
                "source": source_payload,
            },
        )

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        thread = self._thread
        if thread is None:
            return
        try:
            self._queue.put_nowait(None)
        except queue.Full:
            self._fail("evidence_queue_full_during_close")
        thread.join(timeout=1.0)
        if thread.is_alive():
            self._fail("evidence_close_timeout")


class NonBlockingDualSessionRecorder:
    """Keep replay recording I/O from delaying the command lease."""

    def __init__(self, path: str, session_id: str, meta: Mapping[str, Any]):
        self.failure_reason = ""
        self._path = path
        self._session_id = session_id
        self._meta = dict(meta)
        self._writer: DualSessionRecorder | None = None
        self._queue: queue.Queue[DualRecordedFrame | None] = queue.Queue(
            maxsize=256
        )
        self._thread: threading.Thread | None = None
        self._open_complete = threading.Event()
        self._open_succeeded = threading.Event()
        self._state_lock = threading.Lock()
        self._closed = False
        try:
            self._thread = threading.Thread(
                target=self._writer_loop,
                name="glove-record-writer",
                daemon=True,
            )
            self._thread.start()
        except BaseException as exc:
            self._thread = None
            self._fail(
                f"record_writer_start_failed:{type(exc).__name__}:{exc}"
            )
        else:
            if not self._open_complete.wait(
                CAPTURE_WRITER_OPEN_TIMEOUT_SECONDS
            ):
                self._fail("record_open_timeout")

    @property
    def opened(self) -> bool:
        """Whether the versioned recording file is ready for frames."""
        return self._open_succeeded.is_set()

    @property
    def failed(self) -> bool:
        """Whether recording persistence is latched unavailable."""
        with self._state_lock:
            return bool(self.failure_reason)

    @property
    def open_state(self) -> str:
        if self.failed:
            return "failed"
        if self.opened:
            return "opened"
        return "pending"

    def _fail(self, reason: str) -> None:
        with self._state_lock:
            if self.failure_reason:
                return
            self.failure_reason = reason
            self._open_complete.set()
        _emit_glove_source_status(
            "capture",
            "unavailable",
            reason,
            component="recording",
        )

    def mark_unavailable(self, reason: str) -> None:
        self._fail(reason)

    def _accept_opened_writer(self, writer: DualSessionRecorder) -> bool:
        with self._state_lock:
            if self.failure_reason:
                return False
            self._writer = writer
            self._open_succeeded.set()
            self._open_complete.set()
        _emit_glove_source_status(
            "capture",
            "opened",
            "recording_opened",
            component="recording",
        )
        return True

    def _writer_loop(self) -> None:
        writer = None
        try:
            writer = DualSessionRecorder(
                self._path,
                session_id=self._session_id,
                meta=self._meta,
            )
            if not self._accept_opened_writer(writer):
                return
            while True:
                frame = self._queue.get()
                if frame is None:
                    return
                writer.record(frame)
        except BaseException as exc:
            self._fail(f"record_write_failed:{type(exc).__name__}:{exc}")
        finally:
            try:
                if writer is not None:
                    writer.close()
            except BaseException:
                pass

    def record(self, frame: DualRecordedFrame) -> bool:
        if (
            self._closed
            or not self.opened
            or self.failed
            or self._thread is None
        ):
            return False
        if not isinstance(frame, DualRecordedFrame):
            raise RecordingFormatError(
                "NonBlockingDualSessionRecorder accepts only DualRecordedFrame"
            )
        try:
            self._queue.put_nowait(frame)
        except queue.Full:
            self._fail("record_queue_full")
            return False
        return True

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        thread = self._thread
        if thread is None:
            return
        try:
            self._queue.put_nowait(None)
        except queue.Full:
            self._fail("record_queue_full_during_close")
        thread.join(timeout=1.0)
        if thread.is_alive():
            self._fail("record_close_timeout")


def _capture_writers_ready(
    evidence: EvidenceWriter,
    recorder: NonBlockingDualSessionRecorder,
) -> bool:
    return (
        evidence.opened
        and not evidence.failed
        and recorder.opened
        and not recorder.failed
    )


def _capture_writer_pair_reason(
    evidence: EvidenceWriter,
    recorder: NonBlockingDualSessionRecorder,
) -> str:
    return (
        "capture_writers_not_ready:"
        f"evidence={evidence.open_state}"
        f"({evidence.failure_reason or 'none'}),"
        f"recording={recorder.open_state}"
        f"({recorder.failure_reason or 'none'})"
    )


def _latch_capture_unavailable(
    evidence: EvidenceWriter,
    recorder: NonBlockingDualSessionRecorder,
    reason: str,
) -> None:
    """Disable only capture persistence; command and body remain untouched."""
    if not evidence.failed:
        evidence.mark_unavailable(reason)
    if not recorder.failed:
        recorder.mark_unavailable(reason)
    _emit_glove_source_status(
        "capture",
        "unavailable",
        reason,
        component="aggregate",
    )


def _feedback_evidence(value: Any) -> Dict[str, Any]:
    """Convert validated feedback to JSON data without deepcopying proxies."""

    def plain(item: Any) -> Any:
        if is_dataclass(item) and not isinstance(item, type):
            return {
                field.name: plain(getattr(item, field.name))
                for field in fields(item)
            }
        if isinstance(item, Mapping):
            return {key: plain(child) for key, child in item.items()}
        if type(item) in (list, tuple):
            return [plain(child) for child in item]
        return item

    result = plain(value)
    if type(result) is not dict:
        raise SonicGloveSourceError("validated feedback evidence must be an object")
    return result


class ZmqCommandFeedbackTransport:
    """PUB/SUB transport with non-blocking, bounded socket reconstruction."""

    def __init__(self, command_endpoint: str, feedback_endpoint: str) -> None:
        try:
            import msgpack
            import zmq
        except ImportError as exc:
            raise SonicGloveSourceError(
                "runtime requires msgpack and pyzmq (install them in the teleop venv)"
            ) from exc
        self.msgpack = msgpack
        self.zmq = zmq
        self.command_endpoint = command_endpoint
        self.feedback_endpoint = feedback_endpoint
        self.context = None
        self.command = None
        self.feedback = None
        self.feedback_decode_errors: list[str] = []
        self._closed = False
        self._consecutive_errors = {"command": 0, "feedback": 0}
        self._rebuild_pending = False
        self._rebuild_attempts = 0
        self._rebuild_success_count = 0
        self._next_rebuild_ns = 0
        self._rebuild_trigger = ""
        self._status_events: list[Dict[str, Any]] = []
        self._open_transport()

    @property
    def consecutive_errors(self) -> Mapping[str, int]:
        return MappingProxyType(dict(self._consecutive_errors))

    @property
    def rebuild_pending(self) -> bool:
        return self._rebuild_pending

    @property
    def rebuild_success_count(self) -> int:
        return self._rebuild_success_count

    @staticmethod
    def _dispose_transport(context: Any, command: Any, feedback: Any) -> None:
        for socket in (command, feedback):
            if socket is None:
                continue
            try:
                socket.close(linger=0)
            except BaseException:
                pass
        if context is not None:
            try:
                context.term()
            except BaseException:
                pass

    def _open_transport(self) -> None:
        context = self.zmq.Context()
        command = None
        feedback = None
        try:
            command = context.socket(self.zmq.PUB)
            command.setsockopt(self.zmq.SNDHWM, 4)
            command.bind(self.command_endpoint)
            feedback = context.socket(self.zmq.SUB)
            feedback.setsockopt(self.zmq.SUBSCRIBE, b"")
            feedback.setsockopt(self.zmq.RCVHWM, 20)
            feedback.connect(self.feedback_endpoint)
        except BaseException:
            self._dispose_transport(context, command, feedback)
            raise
        self.context = context
        self.command = command
        self.feedback = feedback

    def _dispose_current_transport(self) -> None:
        context, command, feedback = (
            self.context,
            self.command,
            self.feedback,
        )
        self.context = None
        self.command = None
        self.feedback = None
        self._dispose_transport(context, command, feedback)

    def _status(
        self,
        state: str,
        reason: str,
        *,
        channel: str,
        **details: Any,
    ) -> None:
        self._status_events.append(
            {
                "state": state,
                "reason": reason,
                "channel": channel,
                **details,
            }
        )

    def take_status_events(self) -> Sequence[Mapping[str, Any]]:
        events = tuple(self._status_events)
        self._status_events.clear()
        return events

    def _attempt_rebuild(self, now_ns: int) -> bool:
        """Make one reconstruction attempt; never sleep or retry in place."""
        attempt = self._rebuild_attempts + 1
        self._dispose_current_transport()
        try:
            self._open_transport()
        except BaseException as exc:
            self._rebuild_attempts = attempt
            delay_s = ZMQ_REBUILD_BACKOFF_SECONDS[
                min(attempt - 1, len(ZMQ_REBUILD_BACKOFF_SECONDS) - 1)
            ]
            self._next_rebuild_ns = now_ns + int(delay_s * 1_000_000_000)
            self._rebuild_pending = True
            self._status(
                "degraded",
                f"transport_rebuild_failed:{type(exc).__name__}:{exc}",
                channel=self._rebuild_trigger,
                rebuild_attempt=attempt,
                retry_in_ms=int(delay_s * 1_000),
            )
            return False

        self._rebuild_success_count += 1
        self._rebuild_pending = False
        self._rebuild_attempts = 0
        self._next_rebuild_ns = 0
        self._consecutive_errors = {"command": 0, "feedback": 0}
        self._status(
            "ready",
            "transport_rebuilt",
            channel=self._rebuild_trigger,
            rebuild_success_count=self._rebuild_success_count,
        )
        self._rebuild_trigger = ""
        return True

    def _record_transport_error(self, channel: str, exc: BaseException) -> None:
        count = self._consecutive_errors[channel] + 1
        self._consecutive_errors[channel] = count
        reason = f"{channel}_failed:{type(exc).__name__}:{exc}"
        if count == 1:
            self._status(
                "degraded",
                reason,
                channel=channel,
                consecutive_errors=count,
            )
        if count < ZMQ_REBUILD_ERROR_THRESHOLD or self._rebuild_pending:
            return
        self._rebuild_pending = True
        self._rebuild_trigger = channel
        self._next_rebuild_ns = 0
        self._attempt_rebuild(time.monotonic_ns())

    def _ensure_transport(self) -> None:
        if self._closed:
            raise SonicGloveSourceError("command transport is closed")
        if not self._rebuild_pending:
            return
        now_ns = time.monotonic_ns()
        if now_ns < self._next_rebuild_ns:
            raise SonicGloveSourceError(
                "command transport rebuild is waiting for bounded backoff"
            )
        if not self._attempt_rebuild(now_ns):
            raise SonicGloveSourceError(
                "command transport rebuild attempt failed"
            )

    def send(self, packet: Mapping[str, Any]) -> None:
        self._ensure_transport()
        payload = self.msgpack.packb(dict(packet), use_bin_type=True)
        try:
            self.command.send(payload, flags=self.zmq.NOBLOCK)
        except BaseException as exc:
            self._record_transport_error("command", exc)
            raise
        self._consecutive_errors["command"] = 0

    def drain_feedback(self) -> Sequence[Any]:
        self._ensure_transport()
        packets = []
        while True:
            try:
                payload = self.feedback.recv(flags=self.zmq.NOBLOCK)
            except self.zmq.Again:
                self._consecutive_errors["feedback"] = 0
                return packets
            except BaseException as exc:
                self._record_transport_error("feedback", exc)
                raise
            try:
                packets.append(
                    self.msgpack.unpackb(payload, raw=False, strict_map_key=True)
                )
            except Exception as exc:
                self.feedback_decode_errors.append(str(exc))

    def take_feedback_decode_errors(self) -> Sequence[str]:
        errors = tuple(self.feedback_decode_errors)
        self.feedback_decode_errors.clear()
        return errors

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._rebuild_pending = False
        self._dispose_current_transport()


def _emit_transport_status_events(transport: Any) -> None:
    take_events = getattr(transport, "take_status_events", None)
    if take_events is None:
        return
    try:
        events = take_events()
    except BaseException:
        return
    for event in events:
        try:
            payload = dict(event)
            state = str(payload.pop("state"))
            reason = str(payload.pop("reason"))
        except BaseException:
            continue
        _emit_glove_source_status(
            "command_transport",
            state,
            reason,
            **payload,
        )


def _record_frame(
    recorder: Any, command: Mapping[str, Any], sample: DualSourceSample,
    started_ns: int,
) -> bool:
    if sample.left.frame is None or sample.right.frame is None:
        return False
    command_hands = (
        command["hands"]
        if command["schema"] == COMMAND_SCHEMA_V3
        else command
    )
    samples = {"left": sample.left, "right": sample.right}

    def recorded_hand(side: str) -> Mapping[str, Any]:
        packet = command_hands.get(side)
        if packet is not None:
            return packet
        source = samples[side]
        return {
            "target": list(source.target),
            "valid": source.valid,
        }

    left_command = recorded_hand("left")
    right_command = recorded_hand("right")
    recorder.record(DualRecordedFrame(
        t=(int(command["sender_monotonic_ns"]) - started_ns) / 1_000_000_000.0,
        control_frame_index=int(command["control_frame_index"]),
        command_seq=int(command["seq"]),
        left=DualRecordedHand.from_glove(
            "left", sample.left.frame, left_command["target"],
            target_valid=bool(left_command["valid"]),
        ),
        right=DualRecordedHand.from_glove(
            "right", sample.right.frame, right_command["target"],
            target_valid=bool(right_command["valid"]),
        ),
    ))
    return True


def _replay_calibration_hashes(meta: Mapping[str, Any]) -> Dict[str, str]:
    """Carry real-session calibration provenance through diagnostic replay."""
    value = meta.get("calibration_sha256", {})
    if type(value) is not dict:
        return {}
    result = {}
    for side in ("left", "right"):
        digest = value.get(side)
        if (
            type(digest) is str
            and len(digest) == 64
            and all(character in "0123456789abcdefABCDEF" for character in digest)
        ):
            result[side] = digest.lower()
    return result


def _invalid_dual_sample(reason: str) -> DualSourceSample:
    return DualSourceSample(
        SideSample("left", None, ZERO_TARGET, False, reason),
        SideSample("right", None, ZERO_TARGET, False, reason),
    )


def _hand_telemetry_details(
    sample: DualSourceSample,
    controller: DualGloveCommandController,
    *,
    operator_engaged: bool,
    now_ns: Optional[int] = None,
) -> Dict[str, Any]:
    """Build a command-neutral snapshot for the field operator console."""
    observed_ns = time.monotonic_ns() if now_ns is None else now_ns
    if not operator_engaged:
        follow_state = "waiting_for_L"
    elif controller.enabled:
        follow_state = "active"
    else:
        follow_state = "enabling"

    retarget = (
        sample.retarget_evidence
        if isinstance(sample.retarget_evidence, Mapping)
        else {}
    )
    curl_by_side = retarget.get("finger_curl", {})
    if not isinstance(curl_by_side, Mapping):
        curl_by_side = {}
    quality_by_side = retarget.get("sensor_quality", {})
    if not isinstance(quality_by_side, Mapping):
        quality_by_side = {}
    support_by_side = retarget.get("thumb_support", {})
    if not isinstance(support_by_side, Mapping):
        support_by_side = {}

    feedback = controller.last_feedback
    feedback_matches = (
        feedback is not None
        and feedback.session_id == controller.session_id
        and feedback.agent_boot_id == controller._feedback_boot_id
    )
    matched_feedback = feedback if feedback_matches else None
    received_feedback_ns = controller.last_feedback_received_ns
    feedback_age_ns = (observed_ns - received_feedback_ns
        if matched_feedback is not None and type(received_feedback_ns) is int
        and 0 < received_feedback_ns <= observed_ns else None)

    def agent_event_age(stamp):
        # Both stamps in this subtraction belong to the same agent boot.
        # Add only elapsed local receipt time; network delay is unmeasured.
        if (matched_feedback is not None and feedback_age_ns is not None
                and type(stamp) is int
                and 0 < stamp <= matched_feedback.agent_monotonic_ns):
            return matched_feedback.agent_monotonic_ns - stamp + feedback_age_ns
        return None
    sides: Dict[str, Any] = {}
    for side in controller.actuated_sides:
        source = getattr(sample, side)
        quality = quality_by_side.get(side)
        quality_details = dict(quality) if isinstance(quality, Mapping) else {}
        hand = None
        if feedback_matches:
            try:
                hand = feedback_hand(feedback, side)
            except Exception:
                hand = None
        received_ns = getattr(source.frame, "recv_monotonic_ns", None)
        # Replay receive times belong to the recording's original clock. Only
        # locally received/generated GloveFrames have a current-machine age.
        source_age_ns = (
            observed_ns - received_ns
            if isinstance(source.frame, GloveFrame)
            and type(received_ns) is int
            and 0 < received_ns <= observed_ns
            else None
        )
        sides[side] = {
            "source_frame_index": source.source_frame_index,
            "source_recv_monotonic_ns": received_ns,
            "source_age_ns": source_age_ns,
            "valid": source.valid,
            "reason": source.reason,
            "finger_curl": _telemetry_vector(curl_by_side.get(side), 4),
            "requested_target": _telemetry_vector(source.target, 6),
            "measured": (
                _telemetry_vector(hand.position_norm, 6)
                if hand is not None else None
            ),
            "sensor_quality": quality_details,
            "feedback_state": hand.state if hand is not None else "unavailable",
            "feedback_valid": hand.valid if hand is not None else False,
            "feedback_fault": hand.fault if hand is not None else "",
            "feedback_reject_reason": (
                hand.reject_reason if hand is not None else ""
            ),
            "last_received_seq": hand.last_received_seq if hand is not None else None,
            "last_applied_seq": hand.last_applied_seq if hand is not None else None,
            "received_agent_monotonic_ns": (
                hand.received_agent_monotonic_ns if hand is not None else None
            ),
            "applied_agent_monotonic_ns": (
                hand.applied_agent_monotonic_ns if hand is not None else None
            ),
            "measured_agent_monotonic_ns": (
                hand.measured_agent_monotonic_ns if hand is not None else 0
            ),
            "applied_age_ns": agent_event_age(
                hand.applied_agent_monotonic_ns if hand is not None else None),
            "measured_age_ns": agent_event_age(
                hand.measured_agent_monotonic_ns if hand is not None else None),
        }
        support = support_by_side.get(side)
        if isinstance(support, Mapping):
            sides[side]["thumb_support"] = dict(support)
    details = {
        "follow_state": follow_state,
        "controller_phase": controller.phase,
        "source_session_id": controller.session_id,
        "observed_monotonic_ns": observed_ns,
        "feedback_matches": feedback_matches,
        "feedback_session_id": feedback.session_id if feedback is not None else None,
        "feedback_agent_boot_id": feedback.agent_boot_id if feedback is not None else None,
        "feedback_accepted_mode": (
            matched_feedback.accepted_mode if matched_feedback is not None else None
        ),
        "feedback_seq": matched_feedback.feedback_seq if matched_feedback is not None else None,
        "feedback_agent_monotonic_ns": (
            matched_feedback.agent_monotonic_ns if matched_feedback is not None else None
        ),
        "feedback_age_ns": feedback_age_ns,
        "feedback_received_monotonic_ns": (
            received_feedback_ns if matched_feedback is not None else None),
        "feedback_age_clock": "local_received",
        "side_age_clock": "agent_elapsed_plus_local_receipt_age",
        "cross_host_clock_mapping": "unmeasured",
        "feedback_last_mode_seq": (
            matched_feedback.last_mode_seq if matched_feedback is not None else None
        ),
        "feedback_lease_valid": (
            matched_feedback.lease_valid if matched_feedback is not None else None
        ),
        "feedback_mode_reject_reason": (
            matched_feedback.mode_reject_reason if matched_feedback is not None else None
        ),
        "feedback_global_fault": (
            matched_feedback.global_fault if matched_feedback is not None else None
        ),
        "actuated_sides": list(controller.actuated_sides),
        "sides": sides,
    }
    if "reader_diagnostics" in retarget:
        details["reader_diagnostics"] = retarget["reader_diagnostics"]
    return details


def _emit_hand_telemetry(
    sample: DualSourceSample,
    controller: DualGloveCommandController,
    *,
    operator_engaged: bool,
) -> None:
    """Emit periodic hand observability without changing command behavior."""
    try:
        details = _hand_telemetry_details(
            sample,
            controller,
            operator_engaged=operator_engaged,
        )
        _emit_glove_source_status(
            "hand_telemetry",
            details["follow_state"],
            "periodic_hand_observation",
            **details,
        )
    except Exception:
        # Telemetry construction/output is never a command or safety gate.
        pass


def _replay_delivery_acknowledged(
    controller: DualGloveCommandController, command: Mapping[str, Any],
) -> bool:
    """Confirm the final replay command was applied or explicitly rejected.

    Valid sides require an applied ACK.  A recorded-invalid side must not be
    applied, so receipt of that exact-or-newer sequence is its terminal ACK.
    """
    feedback = controller.last_feedback
    if (
        feedback is None
        or feedback.session_id != controller.session_id
        or feedback.accepted_mode != "enable"
        or not feedback.lease_valid
        or feedback.mode_reject_reason
        or feedback.global_fault
        or feedback.last_mode_seq < int(command["seq"])
    ):
        return False
    seq = int(command["seq"])
    command_hands = (
        command["hands"]
        if command["schema"] == COMMAND_SCHEMA_V3
        else command
    )
    for side in controller.actuated_sides:
        requested = command_hands[side]
        hand = feedback_hand(feedback, side)
        if requested["valid"]:
            if not (
                hand.last_applied_seq >= seq
                and hand.state == "enabled"
                and hand.valid
                and not hand.fault
                and not hand.reject_reason
            ):
                return False
        elif hand.last_received_seq < seq:
            return False
    return True


def _observe_replay_eof_after_send(
    source: DualReplayGloveSource,
    command: Mapping[str, Any],
    now_ns: int,
    eof_seen_ns: Optional[int],
    delivery_command: Optional[Dict[str, Any]],
) -> Tuple[Optional[int], Optional[Dict[str, Any]], bool, bool]:
    """Advance finite-replay drain without mistaking a penultimate frame.

    The producer can publish its final frame immediately after this loop sampled
    the penultimate one.  Therefore the first observation of ``finished`` only
    freezes the producer and marks EOF.  A later loop must re-sample the stable
    final frame before its ENABLE command becomes the delivery ACK target.
    """
    if not source.finished:
        return eof_seen_ns, delivery_command, False, False
    if eof_seen_ns is None:
        source.hold_final_for_drain()
        return now_ns, delivery_command, True, False
    if command["mode"] == "enable" and delivery_command is None:
        return eof_seen_ns, dict(command), False, True
    return eof_seen_ns, delivery_command, False, False


def _argv_contains_option(argv: Sequence[str], option: str) -> bool:
    for value in argv:
        supplied = value.split("=", 1)[0]
        if supplied == option:
            return True
        # argparse accepts an unambiguous long-option abbreviation by default.
        # Treat that spelling as explicit too, otherwise --left-cal could sneak
        # a legacy calibration into the skeleton-task command line.
        if (
            len(supplied) > 2
            and supplied.startswith("--")
            and option.startswith(supplied)
        ):
            return True
    return False


def _is_loopback_tcp_bind(endpoint: Any) -> bool:
    """Accept only an explicit IPv4 loopback TCP bind endpoint."""
    if type(endpoint) is not str or not endpoint.startswith("tcp://127.0.0.1:"):
        return False
    port_text = endpoint[len("tcp://127.0.0.1:"):]
    if not port_text.isascii() or not port_text.isdecimal():
        return False
    port = int(port_text)
    return 1 <= port <= 65535


def _retarget_mode_validation_error(
    args: argparse.Namespace,
    argv: Sequence[str],
) -> Optional[str]:
    mode = getattr(args, "retarget_mode", "legacy")
    live_policy = getattr(
        args, "skeleton_live_policy", SKELETON_LIVE_POLICY_STRICT
    )
    try:
        live_policy = validate_skeleton_live_policy(live_policy)
    except ValueError as exc:
        return str(exc)
    if mode not in ("legacy", "skeleton-task"):
        return f"unsupported --retarget-mode {mode!r}"
    capture_run = getattr(args, "skeleton_capture_run", None)
    bundle = getattr(args, "skeleton_bundle", None)
    if mode == "legacy":
        if live_policy != SKELETON_LIVE_POLICY_STRICT:
            return (
                "--skeleton-live-policy sim-continuous requires "
                "--retarget-mode skeleton-task"
            )
        if capture_run or bundle:
            return (
                "--skeleton-capture-run/--skeleton-bundle require "
                "--retarget-mode skeleton-task"
            )
        return None

    if args.source != "real":
        return "--retarget-mode skeleton-task requires --source real"
    if args.retarget_source != REVO2_SOURCE_SDK_POSITION:
        return (
            "--retarget-mode skeleton-task requires "
            "--retarget-source sdk-position"
        )
    if not capture_run or not bundle:
        return (
            "--retarget-mode skeleton-task requires both "
            "--skeleton-capture-run and --skeleton-bundle"
        )
    if args.allow_incomplete_calibration:
        return (
            "--allow-incomplete-calibration is forbidden with "
            "--retarget-mode skeleton-task"
        )
    live_policy_config = skeleton_live_policy_config(live_policy)
    if (
        _argv_contains_option(argv, "--max-glove-age-ms")
        and float(args.max_glove_age_ms) != live_policy_config["max_age_ms"]
    ):
        return (
            "--skeleton-live-policy {} fixes --max-glove-age-ms at {}".format(
                live_policy, live_policy_config["max_age_ms"]
            )
        )
    if live_policy == SKELETON_LIVE_POLICY_SIM_CONTINUOUS:
        if not _is_loopback_tcp_bind(args.command_endpoint):
            return (
                "--skeleton-live-policy sim-continuous requires "
                "--command-endpoint tcp://127.0.0.1:<port>"
            )
    mixed = [
        option
        for option in ("--left-calibration", "--right-calibration")
        if _argv_contains_option(argv, option)
    ]
    if mixed:
        return (
            "legacy calibration option(s) are forbidden with skeleton-task: "
            + ", ".join(mixed)
        )
    return None


def run_source(args: argparse.Namespace, argv: Sequence[str]) -> int:
    global _STATUS_OUTBOX
    mode_error = _retarget_mode_validation_error(args, argv)
    if mode_error is not None:
        raise SonicGloveSourceError(mode_error)
    if args.rate_hz <= 0 or not math.isfinite(args.rate_hz):
        raise SonicGloveSourceError("--rate-hz must be finite and > 0")
    if args.duration_s < 0 or not math.isfinite(args.duration_s):
        raise SonicGloveSourceError("--duration-s must be finite and >= 0")
    if int(1_000_000_000 / args.rate_hz) < 1:
        raise SonicGloveSourceError("--rate-hz must not exceed 1 GHz")
    if args.replay_ack_timeout_s <= 0 or not math.isfinite(
        args.replay_ack_timeout_s
    ):
        raise SonicGloveSourceError(
            "--replay-ack-timeout-s must be finite and > 0"
        )
    for output in (args.evidence, args.record):
        if os.path.exists(output):
            raise SonicGloveSourceError(
                f"refusing to overwrite existing output: {os.path.realpath(output)}"
            )
    retarget_identity: Optional[Dict[str, Any]] = None
    if args.source == "real":
        sdk_so = os.path.realpath(os.path.expanduser(args.sdk_so))
        if not os.path.isfile(sdk_so):
            raise SonicGloveSourceError(
                "Virdyn SDK binary is missing; install the audited local copy or "
                f"pass --sdk-so explicitly: {sdk_so}"
            )
        if getattr(args, "retarget_mode", "legacy") == "skeleton-task":
            calibrations = {}
            live_policy = validate_skeleton_live_policy(
                args.skeleton_live_policy
            )
            live_policy_config = skeleton_live_policy_config(live_policy)
            reader = GloveStreamReader(
                sdk_so,
                enforce_pair_gap=live_policy_config["pair_gap_enforced"],
            )
            skeleton_source_kwargs = {
                "capture_run_dir": args.skeleton_capture_run,
                "bundle_dir": args.skeleton_bundle,
                "max_age_ms": live_policy_config["max_age_ms"],
                "skeleton_live_policy": live_policy,
            }
            if canonical_actuated_sides(
                args.actuated_sides, "actuated_sides"
            ) != CANONICAL_SIDE_ORDER:
                skeleton_source_kwargs["actuated_sides"] = args.actuated_sides
            source: Any = LiveDualSkeletonTaskSource(
                reader,
                **skeleton_source_kwargs,
            )
        else:
            reader = GloveStreamReader(sdk_so)
            calibrations = load_dual_calibrations(
                args.left_calibration,
                args.right_calibration,
                allow_incomplete=args.allow_incomplete_calibration,
            )
            legacy_source_kwargs = {
                "max_age_ms": args.max_glove_age_ms,
                "retarget_source": args.retarget_source,
            }
            if canonical_actuated_sides(
                args.actuated_sides, "actuated_sides"
            ) != CANONICAL_SIDE_ORDER:
                legacy_source_kwargs["actuated_sides"] = args.actuated_sides
            source = LiveDualGloveSource(
                reader, calibrations, **legacy_source_kwargs
            )
        retarget_identity = source.planned_retarget_identity
        if calibrations:
            calibration_hashes = {
                side: info.sha256 for side, info in calibrations.items()
            }
        else:
            calibration_hashes = {
                side: retarget_identity["bundle"]["files"][side]["sha256"]
                for side in ("left", "right")
            }
    elif args.source == "replay":
        calibrations = {}
        source = DualReplayGloveSource(
            args.replay, speed=args.replay_speed, loop=args.loop_replay,
            max_age_ms=args.max_glove_age_ms,
        )
        calibration_hashes = _replay_calibration_hashes(source.reader.meta)
    else:
        calibrations = {}
        source = DeterministicSimWaveSource(period_s=args.sim_wave_period_s)
        calibration_hashes = {}

    controller = DualGloveCommandController(
        lease_ms=args.lease_ms,
        source=source.wire_source,
        actuated_sides=args.actuated_sides,
        command_schema=args.command_schema,
    )
    status_outbox = _GloveStatusOutbox()
    _STATUS_OUTBOX = status_outbox
    evidence: Optional[EvidenceWriter] = None
    recorder: Optional[NonBlockingDualSessionRecorder] = None
    transport: Optional[ZmqCommandFeedbackTransport] = None
    stop_requested = False
    operator_follow = OperatorHandFollow(gated=args.operator_gated_enable)

    def request_stop(_signum, _frame) -> None:
        nonlocal stop_requested
        stop_requested = True

    previous_handlers = {}
    started_ns = time.monotonic_ns()
    period_ns = int(1_000_000_000 / args.rate_hz)
    deadline_ns = started_ns
    next_hand_telemetry_ns = started_ns
    source_start_attempted = False
    source_started = False
    replay_eof_seen_ns: Optional[int] = None
    replay_delivery_command: Optional[Dict[str, Any]] = None
    capture_available = False
    try:
        evidence = EvidenceWriter(
            args.evidence,
            session_id=controller.session_id,
            source_mode=args.source,
            calibrations=calibrations,
            argv=argv,
            calibration_hashes=calibration_hashes,
            retarget_identity=retarget_identity,
            command_schema=controller.command_schema,
            actuated_sides=controller.actuated_sides,
        )
        recording_meta: Dict[str, Any] = {
            "source": f"sonic_{args.source}",
            "fps": float(args.rate_hz),
            "calibration_sha256": calibration_hashes,
        }
        if retarget_identity is not None:
            recording_meta["retarget"] = retarget_identity
        recorder = NonBlockingDualSessionRecorder(
            args.record,
            session_id=controller.session_id,
            meta=recording_meta,
        )
        capture_available = _capture_writers_ready(evidence, recorder)
        if capture_available:
            _emit_glove_source_status(
                "capture",
                "opened",
                "capture_writers_opened",
                component="aggregate",
            )
        else:
            _latch_capture_unavailable(
                evidence,
                recorder,
                _capture_writer_pair_reason(evidence, recorder),
            )
        previous_handlers = {
            signum: signal.signal(signum, request_stop)
            for signum in (signal.SIGINT, signal.SIGTERM)
        }
        transport = ZmqCommandFeedbackTransport(
            args.command_endpoint, args.feedback_endpoint
        )
        if args.source == "replay":
            evidence.write(
                "source_waiting_for_arm",
                {"timeout_s": args.replay_ack_timeout_s},
            )
        else:
            source_start_attempted = True
            state = _start_source_with_connect_retry(
                source,
                evidence,
                actuated_sides=controller.actuated_sides,
                require_every_side=args.source == "real",
            )
            source_started = True
        while not stop_requested:
            sample_ns = time.monotonic_ns()
            if args.duration_s and sample_ns - started_ns >= args.duration_s * 1e9:
                break
            if args.operator_gated_enable:
                for key in _read_operator_actions(sys.stdin):
                    action = operator_follow.handle_key(key, controller)
                    if action is not None:
                        evidence.write(
                            "operator_hand_follow_" + action,
                            {"key": key.upper()},
                        )
            try:
                decoded_feedback = transport.drain_feedback()
            except BaseException:
                decoded_feedback = ()
            _emit_transport_status_events(transport)
            for decoded in decoded_feedback:
                try:
                    feedback = controller.accept_feedback(decoded)
                except (ContractError, TypeError, ValueError) as exc:
                    evidence.write("feedback_rejected", {"reason": str(exc)})
                    continue
                evidence.write(
                    "feedback", {"feedback": _feedback_evidence(feedback)}
                )
            for reason in transport.take_feedback_decode_errors():
                evidence.write("feedback_rejected", {"reason": f"msgpack:{reason}"})
            if (
                args.source == "replay"
                and not source_started
                and controller.phase in ("enable", "enabled")
            ):
                source_start_attempted = True
                state = source.start()
                source_started = True
                evidence.write("source_started", {"connect_state": int(state)})
            if replay_delivery_command is not None and _replay_delivery_acknowledged(
                controller, replay_delivery_command
            ):
                evidence.write(
                    "replay_delivery_acknowledged",
                    {"command_seq": replay_delivery_command["seq"]},
                )
                break
            if args.source == "replay":
                timeout_ns = int(args.replay_ack_timeout_s * 1_000_000_000)
                timeout_start_ns: Optional[int] = None
                stage = ""
                if not source_started:
                    timeout_start_ns = started_ns
                    stage = "ARM"
                elif replay_eof_seen_ns is not None:
                    timeout_start_ns = replay_eof_seen_ns
                    stage = "EOF delivery"
                if (
                    timeout_start_ns is not None
                    and sample_ns - timeout_start_ns >= timeout_ns
                ):
                    raise SonicGloveSourceError(
                        f"replay {stage} ACK timed out after "
                        f"{args.replay_ack_timeout_s}s"
                    )
            prepare_command = getattr(source, "prepare_command", None)
            if source_started and prepare_command is not None:
                prepare_command(controller, mode=operator_follow.command_mode)
            sample = (
                source.sample(sample_ns)
                if source_started
                else _invalid_dual_sample("waiting_for_arm")
            )
            if sample_ns >= next_hand_telemetry_ns:
                _emit_hand_telemetry(
                    sample,
                    controller,
                    operator_engaged=operator_follow.engaged,
                )
                next_hand_telemetry_ns = (
                    sample_ns + HAND_TELEMETRY_PERIOD_NS
                )
            # Stamp after solve and telemetry, then recheck the very same
            # source sample before building a command with a renewed lease.
            sender_ns = time.monotonic_ns()
            finalize_sample = getattr(source, "finalize_sample", None)
            if source_started and finalize_sample is not None:
                sample = finalize_sample(sample, sender_ns)
            command = controller.build_command(
                sample,
                sender_ns,
                mode=operator_follow.command_mode,
            )
            try:
                transport.send(command)
            except BaseException:
                _emit_transport_status_events(transport)
                deadline_ns += period_ns
                sleep_s = (
                    deadline_ns - time.monotonic_ns()
                ) / 1_000_000_000.0
                if sleep_s > 0:
                    time.sleep(sleep_s)
                else:
                    deadline_ns = time.monotonic_ns()
                continue
            _emit_transport_status_events(transport)
            command_sent = getattr(source, "command_sent", None)
            if command_sent is not None:
                command_sent(command, sample)
            if capture_available:
                try:
                    evidence.command(command, sample)
                except BaseException as exc:
                    evidence.mark_unavailable(
                        "evidence_format_failed:"
                        f"{type(exc).__name__}:{exc}"
                    )
                try:
                    _record_frame(recorder, command, sample, started_ns)
                except BaseException as exc:
                    recorder.mark_unavailable(
                        "record_format_failed:"
                        f"{type(exc).__name__}:{exc}"
                    )
                if not _capture_writers_ready(evidence, recorder):
                    capture_available = False
                    _latch_capture_unavailable(
                        evidence,
                        recorder,
                        _capture_writer_pair_reason(evidence, recorder),
                    )
            if args.source == "replay" and source_started:
                (
                    replay_eof_seen_ns,
                    replay_delivery_command,
                    eof_observed,
                    delivery_registered,
                ) = _observe_replay_eof_after_send(
                    source,
                    command,
                    time.monotonic_ns(),
                    replay_eof_seen_ns,
                    replay_delivery_command,
                )
                if eof_observed:
                    evidence.write(
                        "replay_eof",
                        {"observed_after_command_seq": command["seq"]},
                    )
                if delivery_registered:
                    assert replay_delivery_command is not None
                    command_hands = (
                        command["hands"]
                        if command["schema"] == COMMAND_SCHEMA_V3
                        else command
                    )
                    evidence.write(
                        "replay_delivery_wait",
                        {
                            "command_seq": command["seq"],
                            "left_valid": bool(
                                command_hands.get("left", {}).get("valid", False)
                            ),
                            "right_valid": bool(
                                command_hands.get("right", {}).get("valid", False)
                            ),
                        },
                    )
            deadline_ns += period_ns
            sleep_s = (deadline_ns - time.monotonic_ns()) / 1_000_000_000.0
            if sleep_s > 0:
                time.sleep(sleep_s)
            else:
                deadline_ns = time.monotonic_ns()
    finally:
        status_outbox.close()
        # Retain the closed runtime sink so late owned writer diagnostics do
        # not fall back to synchronous TextIO during process shutdown.
        if transport is not None and evidence is not None:
            for _ in range(3):
                try:
                    stop = controller.build_stop(time.monotonic_ns())
                    transport.send(stop)
                    evidence.write("stop_command", {"command": stop})
                    time.sleep(0.02)
                    for decoded in transport.drain_feedback():
                        try:
                            feedback = controller.accept_feedback(decoded)
                        except (ContractError, TypeError, ValueError) as exc:
                            evidence.write(
                                "feedback_rejected", {"reason": str(exc)}
                            )
                            continue
                        evidence.write(
                            "feedback", {"feedback": _feedback_evidence(feedback)}
                        )
                    if controller.stop_acknowledged:
                        break
                except Exception as exc:
                    evidence.write("stop_send_failed", {"reason": str(exc)})
                    break
            if not controller.stop_acknowledged:
                evidence.write(
                    "stop_unacknowledged",
                    {"attempts": 3, "lease_ms": controller.lease_ms},
                )
        if source_start_attempted:
            try:
                source.stop()
                join = getattr(source, "join", None)
                if join is not None:
                    join(1.0)
            except Exception as exc:
                if evidence is not None:
                    evidence.write("source_stop_failed", {"reason": str(exc)})
        if recorder is not None:
            try:
                recorder.close()
            except Exception as exc:
                if evidence is not None:
                    evidence.write("record_close_failed", {"reason": str(exc)})
        if evidence is not None:
            evidence.write(
                "session_end",
                {
                    "enabled": controller.enabled,
                    "phase": controller.phase,
                    "stop_acknowledged": controller.stop_acknowledged,
                    "ownership_lost": controller.ownership_lost,
                    "last_feedback": _feedback_evidence(controller.last_feedback)
                    if controller.last_feedback is not None else None,
                },
            )
            evidence.close()
        if transport is not None:
            try:
                transport.close()
            except Exception:
                pass
        for signum, handler in previous_handlers.items():
            signal.signal(signum, handler)
    return 0


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Dual Virdyn glove -> SONIC Revo2 simulation command source"
    )
    parser.add_argument(
        "--source", choices=("real", "replay", "sim-wave"), default="real"
    )
    parser.add_argument(
        "--retarget-mode",
        choices=("legacy", "skeleton-task"),
        default="legacy",
        help=(
            "real-glove mapping family (default: legacy); skeleton-task is an "
            "explicit simulation-only opt-in"
        ),
    )
    parser.add_argument(
        "--skeleton-live-policy",
        choices=SKELETON_LIVE_POLICIES,
        default=SKELETON_LIVE_POLICY_STRICT,
        help=(
            "fixed skeleton-task live profile (default: strict); "
            "physical-existing-map reports support-domain warnings while keeping "
            "strict freshness and slew; "
            "sim-continuous is MuJoCo-only and requires a 127.0.0.1 command bind"
        ),
    )
    parser.add_argument(
        "--retarget-source",
        choices=REVO2_SOLVE_SOURCES,
        default=REVO2_SOURCE_SDK_POSITION,
        help=(
            "real-glove Revo2 solve source; independent of the wire source "
            "role (default: sdk-position, with no quaternion fallback)"
        ),
    )
    parser.add_argument("--sdk-so", default=DEFAULT_SDK_SO)
    parser.add_argument(
        "--left-calibration", default=default_calibration_path("left")
    )
    parser.add_argument(
        "--right-calibration", default=default_calibration_path("right")
    )
    parser.add_argument(
        "--allow-incomplete-calibration", action="store_true",
        help="UNSAFE debug override; real mode otherwise requires current C/V/B/G per side",
    )
    parser.add_argument(
        "--skeleton-capture-run",
        help="finalized owner-only natural-task raw capture directory",
    )
    parser.add_argument(
        "--skeleton-bundle",
        help="owner-only simulation skeleton-task calibration bundle directory",
    )
    parser.add_argument("--replay", help="revo2.dual_recording.v2 JSONL")
    parser.add_argument("--replay-speed", type=float, default=1.0)
    parser.add_argument("--loop-replay", action="store_true")
    parser.add_argument(
        "--replay-ack-timeout-s", type=float, default=2.0,
        help="bounded ARM and finite-replay final delivery ACK timeout",
    )
    parser.add_argument("--sim-wave-period-s", type=float, default=2.0)
    parser.add_argument("--command-endpoint", default=DEFAULT_COMMAND_ENDPOINT)
    parser.add_argument("--feedback-endpoint", default=DEFAULT_FEEDBACK_ENDPOINT)
    parser.add_argument("--rate-hz", type=float, default=50.0)
    parser.add_argument("--max-glove-age-ms", type=float, default=100.0)
    parser.add_argument("--lease-ms", type=int, default=200)
    parser.add_argument(
        "--command-schema",
        choices=(COMMAND_SCHEMA, COMMAND_SCHEMA_V3),
        default=COMMAND_SCHEMA,
    )
    parser.add_argument(
        "--actuated-sides",
        nargs="+",
        choices=CANONICAL_SIDE_ORDER,
        default=list(CANONICAL_SIDE_ORDER),
    )
    parser.add_argument("--duration-s", type=float, default=0.0)
    parser.add_argument(
        "--operator-gated-enable",
        action="store_true",
        help=(
            "publish ARM while waiting for key L on stdin; only then begin the "
            "ARM -> ENABLE transition and hand following"
        ),
    )
    parser.add_argument("--evidence", required=True, help="new JSONL evidence path")
    parser.add_argument("--record", required=True, help="new dual replay JSONL path")
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    actual = list(sys.argv[1:] if argv is None else argv)
    parser = build_arg_parser()
    args = parser.parse_args(actual)
    if args.source == "replay" and not args.replay:
        parser.error("--source replay requires --replay")
    if args.source != "replay" and args.replay:
        parser.error("--replay is only valid with --source replay")
    mode_error = _retarget_mode_validation_error(args, actual)
    if mode_error is not None:
        parser.error(mode_error)
    if os.path.realpath(args.evidence) == os.path.realpath(args.record):
        parser.error("--evidence and --record must be different paths")
    try:
        return run_source(args, actual)
    except (SonicGloveSourceError, RecordingFormatError, OSError, ValueError) as exc:
        print(f"[sonic-glove-source] ERROR: {exc}", file=sys.stderr)
        return 2


__all__ = [
    "CalibrationInfo",
    "SideSample",
    "PairSampleMetadata",
    "DualSourceSample",
    "LiveDualGloveSource",
    "LiveDualSkeletonTaskSource",
    "DualReplayGloveSource",
    "DeterministicSimWaveSource",
    "DualGloveCommandController",
    "EvidenceWriter",
    "SonicGloveSourceError",
    "load_strict_calibration",
    "load_dual_calibrations",
    "build_arg_parser",
    "main",
]
