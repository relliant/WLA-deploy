"""GloveStreamReader — background reader of Virdyn glove frames, GUI-agnostic.

Wraps VirdynGlove: start() registers the data callback FIRST, then Initial,
Connect, GetFrequency, SetFrequency(60) -- the exact mHand Studio order. The SDK
invokes our callback with (right, left) GloveMocapData by value. We immediately
snapshot primitive values into a GloveFrame (positions/quaternions/sensor states
+ meta) under a lock, so consumers (e.g. the 3D viz) read a stable, independent
copy regardless of SDK buffer reuse. No Qt/GUI here -> unit-testable by calling
_on_data directly with a fake frame.
"""
from __future__ import annotations

import math
import threading
import time as _time
from collections import deque
from dataclasses import dataclass
from typing import Deque, List, Optional, Tuple

from .virdyn import VirdynGlove, NODES_HAND
from .sdk_workdir import ensure_calibration_dir
from .recording import (
    DUAL_RECORDING_SCHEMA,
    detect_recording_schema,
    iter_dual_playback,
    iter_playback,
    load_dual_recording,
    load_recording,
)
from .sonic_contract import normalized_to_raw
from .virdyn_frame_counter import (
    validate_virdyn_frame_index,
    validate_virdyn_dual_pair_gap,
    virdyn_frame_index_forward_delta,
)


class PairStreamFaultError(RuntimeError):
    """The dual-hand pair stream violated monotonic evidence ordering.

    The fault is sticky for the vendor connection. Reconnecting/restarting is
    required before pair evidence may be consumed again; legacy per-side APIs
    intentionally remain available for diagnostics.
    """


class PairHistoryOverflowError(RuntimeError):
    """A pair-history cursor refers to evidence already evicted from the ring."""


@dataclass
class GloveFrame:
    """Independent snapshot of one hand's frame (plain Python, no ctypes refs)."""
    frame_index: int
    power: float
    frequency: int
    positions: List[Tuple[float, float, float]]      # [20][3]
    quaternions: List[Tuple[float, float, float, float]]  # [20][4] wxyz
    sensor_states: List[int]                          # [20]
    # Defaults keep all existing keyword constructors source-compatible.
    side: str = "right"
    is_update: bool = True
    recv_monotonic_ns: int = 0

    @property
    def isUpdate(self) -> bool:
        """Vendor-spelling read-only alias for diagnostics/recording."""
        return self.is_update


@dataclass(frozen=True)
class DualGloveFramePair:
    """Left/right snapshots proven to originate in one SDK callback.

    ``GloveStreamReader`` never constructs this object from its independent
    ``latest`` slots.  Both frames are the two snapshots made by one callback,
    carry that callback's one receiver-domain timestamp, and were both marked as
    updates by the vendor SDK.
    """

    pair_sequence: int
    callback_index: int
    recv_monotonic_ns: int
    left: GloveFrame
    right: GloveFrame

    def __post_init__(self) -> None:
        if type(self.pair_sequence) is not int or self.pair_sequence < 0:
            raise ValueError("pair_sequence must be a non-negative built-in int")
        if type(self.callback_index) is not int or self.callback_index < 0:
            raise ValueError("callback_index must be a non-negative built-in int")
        if type(self.recv_monotonic_ns) is not int or self.recv_monotonic_ns < 0:
            raise ValueError(
                "recv_monotonic_ns must be a non-negative built-in int")
        if self.left.side != "left" or self.right.side != "right":
            raise ValueError("dual glove pair must contain left then right")
        if not self.left.is_update or not self.right.is_update:
            raise ValueError("dual glove pair requires updates from both sides")
        if (self.left.recv_monotonic_ns != self.recv_monotonic_ns
                or self.right.recv_monotonic_ns != self.recv_monotonic_ns):
            raise ValueError(
                "dual glove pair frames must share the callback receive timestamp")


def _snapshot(gmd, side: str = "right", recv_monotonic_ns: int = 0) -> GloveFrame:
    pos = [(gmd.position[i][0], gmd.position[i][1], gmd.position[i][2])
           for i in range(NODES_HAND)]
    quat = [(gmd.quaternion[i][0], gmd.quaternion[i][1],
             gmd.quaternion[i][2], gmd.quaternion[i][3]) for i in range(NODES_HAND)]
    states = [int(gmd.sensorState[i]) for i in range(NODES_HAND)]
    return GloveFrame(
        frame_index=int(gmd.frameIndex),
        power=float(gmd.devicePower),
        frequency=int(gmd.frequency),
        positions=pos,
        quaternions=quat,
        sensor_states=states,
        side=side,
        # Some legacy/fake frame objects predate the vendor isUpdate field; a
        # missing attribute means the callback itself is the update signal.
        is_update=bool(getattr(gmd, "isUpdate", True)),
        recv_monotonic_ns=int(recv_monotonic_ns),
    )


def _copy_frame(frame: GloveFrame) -> GloveFrame:
    """Defensively copy mutable legacy frames for calibration evidence."""
    return GloveFrame(
        frame_index=frame.frame_index,
        power=frame.power,
        frequency=frame.frequency,
        positions=[tuple(row) for row in frame.positions],
        quaternions=[tuple(row) for row in frame.quaternions],
        sensor_states=list(frame.sensor_states),
        side=frame.side,
        is_update=frame.is_update,
        recv_monotonic_ns=frame.recv_monotonic_ns,
    )


def _copy_pair(pair: DualGloveFramePair) -> DualGloveFramePair:
    return DualGloveFramePair(
        pair_sequence=pair.pair_sequence,
        callback_index=pair.callback_index,
        recv_monotonic_ns=pair.recv_monotonic_ns,
        left=_copy_frame(pair.left),
        right=_copy_frame(pair.right),
    )


class GloveStreamReader:
    """Connects to the glove and keeps the latest right-hand frame snapshot."""

    def __init__(self, so_path: str, use_right: bool = True, monotonic_ns=None,
                 pair_history_capacity: int = 600,
                 enforce_pair_gap: bool = True):
        if type(pair_history_capacity) is not int:
            raise TypeError("pair_history_capacity must be a built-in int")
        if pair_history_capacity <= 0:
            raise ValueError("pair_history_capacity must be positive")
        if type(enforce_pair_gap) is not bool:
            raise TypeError("enforce_pair_gap must be a built-in bool")
        self._so_path = so_path
        self._use_right = use_right
        self._monotonic_ns = monotonic_ns or _time.monotonic_ns
        self._lock = threading.Lock()
        self._latest: Optional[GloveFrame] = None       # right hand
        self._latest_left: Optional[GloveFrame] = None  # left hand
        self._latest_pair: Optional[DualGloveFramePair] = None
        self._pair_history: Deque[DualGloveFramePair] = deque(
            maxlen=pair_history_capacity)
        self._enforce_pair_gap = enforce_pair_gap
        self._next_pair_sequence = 0
        self._pair_fault: Optional[str] = None
        self._count = 0
        self._last_callback_info = None
        self._session_generation = 0
        self._glove: Optional[VirdynGlove] = None

    @property
    def enforce_pair_gap(self) -> bool:
        """Whether an unsafe dual-pair gap latches a restart-only fault."""
        return self._enforce_pair_gap

    # called by the SDK callback thread (right, left)
    def _on_data(self, right, left, *, session_generation=None) -> None:
        # Serialize the *entire* callback, including receiver clock sampling and
        # ctypes-to-Python snapshots. Some vendor versions can invoke callbacks
        # concurrently; locking only publication permits an older callback to
        # overwrite a newer one after slow snapshot work.
        with self._lock:
            if (session_generation is not None
                    and session_generation != self._session_generation):
                return
            # One receiver-domain timestamp for this callback. It is never
            # compared with timestamps produced on another machine.
            recv_monotonic_ns = self._monotonic_ns()
            if type(recv_monotonic_ns) is not int or recv_monotonic_ns < 0:
                raise ValueError(
                    "monotonic_ns clock must return a non-negative built-in int")
            snap_r = _snapshot(right, "right", recv_monotonic_ns)
            snap_l = _snapshot(left, "left", recv_monotonic_ns)
            self._last_callback_info = {
                "callback_index": self._count,
                "recv_monotonic_ns": recv_monotonic_ns,
                "left_is_update": snap_l.is_update,
                "right_is_update": snap_r.is_update,
            }

            # A dual pair is created only from these two callback-local snapshots.
            # Never combine either one with a held value in the independent
            # latest slots below.
            if snap_r.is_update and snap_l.is_update:
                if self._pair_fault is None:
                    regression = self._pair_regression_reason(
                        recv_monotonic_ns, snap_l.frame_index,
                        snap_r.frame_index)
                    if regression is not None:
                        # Do not raise on the SDK callback thread. Pair consumers
                        # fail closed from this point onward, while legacy slots
                        # below retain their established diagnostic behavior.
                        self._pair_fault = regression
                    else:
                        pair = DualGloveFramePair(
                            pair_sequence=self._next_pair_sequence,
                            callback_index=self._count,
                            recv_monotonic_ns=recv_monotonic_ns,
                            left=_copy_frame(snap_l),
                            right=_copy_frame(snap_r),
                        )
                        self._next_pair_sequence += 1
                        self._latest_pair = pair
                        self._pair_history.append(pair)
            # Virdyn invokes the callback with both structs even when only one
            # side advanced.  Do not replace a side's last valid sample with a
            # stale/default struct from the other side.
            if snap_r.is_update:
                self._latest = snap_r
            if snap_l.is_update:
                self._latest_left = snap_l
            self._count += 1

    def _pair_regression_reason(
            self, recv_monotonic_ns: int, left_frame_index: int,
            right_frame_index: int,
    ) -> Optional[str]:
        for field, value in (
                ("left frame index", left_frame_index),
                ("right frame index", right_frame_index)):
            try:
                validate_virdyn_frame_index(value, field)
            except ValueError as exc:
                return (
                    "dual glove pair stream fault: invalid "
                    f"{field} (current={value}): {exc}; "
                    "reader restart is required"
                )
        previous = self._latest_pair
        if previous is None:
            return None
        if self._enforce_pair_gap:
            try:
                validate_virdyn_dual_pair_gap(
                    previous.callback_index,
                    self._count,
                    previous.recv_monotonic_ns,
                    recv_monotonic_ns,
                )
            except ValueError as exc:
                return (
                    "dual glove pair stream fault: unsafe pair gap "
                    f"(previous_callback={previous.callback_index}, "
                    f"current_callback={self._count}, "
                    f"previous_recv={previous.recv_monotonic_ns}, "
                    f"current_recv={recv_monotonic_ns}): {exc}; "
                    "reader restart is required"
                )
        for field, old, new in (
                ("left frame index", previous.left.frame_index,
                 left_frame_index),
                ("right frame index", previous.right.frame_index,
                 right_frame_index)):
            try:
                virdyn_frame_index_forward_delta(old, new)
            except ValueError as exc:
                return (
                    "dual glove pair stream fault: non-forward "
                    f"{field} (previous={old}, current={new}): {exc}; "
                    "reader restart is required"
                )
        return None

    def _raise_pair_fault_locked(self) -> None:
        if self._pair_fault is not None:
            raise PairStreamFaultError(self._pair_fault)

    def start(self) -> int:
        """dlopen + start streaming in the EXACT mHand Studio order, returning
        the connect state.

        Before ANY SDK call we ensure the pose solver's CalibrationFiles working
        directory exists and holds CQ_HR_0.xml/CQ_HL_0.xml (see
        sdk_workdir.ensure_calibration_dir). The SDK looks for that dir next to
        the running interpreter (dirname(realpath('/proc/self/exe'))); if it is
        MISSING/unwritable the per-node quaternions stay FROZEN while frameIndex
        keeps incrementing. ensure_calibration_dir() auto-creates it when
        writable and otherwise prints the exact sudo fix -- we do NOT suppress
        the SDK's own "Failed to create directory" diagnostic.

        Studio's decompiled init sequence (Assembly-CSharp.dll) is, IN ORDER:
            1. SetGloveDataCallBackFunc(cb)   -- register callback FIRST
            2. Initial(WorldSpace, rInit, lInit) -- WS_Unity + Unity-frame rest
               rig (frame-consistent; see virdyn.WS_GEO/WS_UNITY note)
            3. Connect()                      -- returns ConnectState 0/1/2/3
            4. GetFrequency(&r,&l)            -- informational
            5. SetFrequency(60)               -- match Studio's 60Hz
            6. SetFingersHorizontalDimension(True) -- enable four-finger
               abduction (lateral spread). Default OFF leaves the four
               finger-base quats (nodes 4/8/12/16) equal to the wrist quat
               (no spread); ON makes the SDK publish the real finger
               orientation (flexion AND lateral yaw). Best-effort + guarded so
               an older .so without the export never breaks streaming.
        Data then arrives purely via the callback (~60Hz). Studio does NOT poll
        RecvMocapData and does NOT StartCalibration at startup; there is no
        SetHandDimension in the connect path. The previous code registered the
        callback AFTER Initial and called a bogus set_hand_dimension(True), which
        is why this is now ordered strictly to match Studio.
        """
        ensure_calibration_dir()                  # 0. SDK CalibrationFiles dir
        self._glove = self._create_glove()
        state = self._start_glove_session()
        self._configure_glove_frequency()
        self._enable_glove_spread()
        return state

    def _create_glove(self):
        return VirdynGlove(self._so_path)

    def _start_glove_session(self) -> int:
        # Initial/Connect starts a new vendor raw8 counter session. A failed
        # handshake can already have published callbacks; none belongs to the
        # subsequent connection attempt. Operator P/L never calls this path.
        with self._lock:
            self._session_generation += 1
            generation = self._session_generation
            self._latest = None
            self._latest_left = None
            self._latest_pair = None
            self._pair_history.clear()
            self._next_pair_sequence = 0
            self._pair_fault = None
            self._count = 0
            self._last_callback_info = None

        def on_session_data(right, left):
            self._on_data(right, left, session_generation=generation)

        self._glove.set_callback(on_session_data)   # 1. callback FIRST
        self._glove.initial()                     # 2. WS_Unity + Unity rest rig
        return self._glove.connect()              # 3. connect

    def _configure_glove_frequency(self) -> None:
        try:                                      # 4-5. freq (best-effort)
            self._glove.get_frequency()           #     informational
            self._glove.set_frequency(60)         #     match Studio's 60Hz
        except Exception:
            pass

    def _enable_glove_spread(self) -> None:
        try:                                      # 6. enable four-finger spread
            self._glove.set_fingers_horizontal_dimension(True)
        except Exception:
            pass

    def stop(self) -> None:
        # Drop the handle first: a raising vendor DisConnect() must not leave a
        # half-open reader behind, or the next start() refuses to run.
        glove, self._glove = self._glove, None
        if glove is not None:
            glove.disconnect()

    def diagnostic_snapshot(self) -> dict:
        """Observe both latest slots and the atomic pair under one reader lock.

        This reads cached metadata only. Last-callback update flags remain
        distinct from each side's last genuine update and never form a pair.
        """
        with self._lock:
            now_ns = self._monotonic_ns()

            def side_metadata(frame):
                if frame is None:
                    return None
                return {
                    "frame_index": frame.frame_index,
                    "recv_monotonic_ns": frame.recv_monotonic_ns,
                    "age_ms": (now_ns - frame.recv_monotonic_ns) / 1_000_000,
                    "is_update": frame.is_update,
                }

            pair = self._latest_pair
            return {
                "observed_monotonic_ns": now_ns,
                "callback_count": self._count,
                "last_callback": (None if self._last_callback_info is None
                                  else dict(self._last_callback_info)),
                "left": side_metadata(self._latest_left),
                "right": side_metadata(self._latest),
                "atomic_pair": None if pair is None else {
                    "pair_sequence": pair.pair_sequence,
                    "callback_index": pair.callback_index,
                    "recv_monotonic_ns": pair.recv_monotonic_ns,
                    "age_ms": (now_ns - pair.recv_monotonic_ns) / 1_000_000,
                },
            }

    def latest(self) -> Optional[GloveFrame]:
        with self._lock:
            return None if self._latest is None else _copy_frame(self._latest)

    def latest_left(self) -> Optional[GloveFrame]:
        with self._lock:
            return (
                None if self._latest_left is None
                else _copy_frame(self._latest_left)
            )

    @staticmethod
    def _validate_freshness_args(max_age_ms: float,
                                 now_monotonic_ns: int) -> None:
        if type(max_age_ms) not in (int, float):
            raise TypeError("max_age_ms must be a finite non-negative number")
        if not math.isfinite(float(max_age_ms)) or max_age_ms < 0:
            raise ValueError("max_age_ms must be a finite non-negative number")
        if type(now_monotonic_ns) is not int:
            raise TypeError("now_monotonic_ns must be a built-in int")
        if now_monotonic_ns < 0:
            raise ValueError("now_monotonic_ns must be non-negative")

    @staticmethod
    def _fresh_frame(frame: Optional[GloveFrame], max_age_ms: float,
                     now_monotonic_ns: int) -> Optional[GloveFrame]:
        GloveStreamReader._validate_freshness_args(
            max_age_ms, now_monotonic_ns)
        if frame is None or not frame.is_update:
            return None
        if type(frame.recv_monotonic_ns) is not int or frame.recv_monotonic_ns < 0:
            return None
        age_ns = now_monotonic_ns - frame.recv_monotonic_ns
        # A clock reset/backward jump is not evidence that a frame is fresh.
        if age_ns < 0 or age_ns >= float(max_age_ms) * 1_000_000:
            return None
        return frame

    def latest_fresh(self, max_age_ms: float,
                     now_monotonic_ns: Optional[int] = None) -> Optional[GloveFrame]:
        """Return the right sample only while fresh in this receiver's clock."""
        with self._lock:
            frame = None if self._latest is None else _copy_frame(self._latest)
        # When the caller requests the reader's own clock, sample it after
        # latching the frame. A callback may publish between a pre-lock clock
        # sample and the copy, which would otherwise make a genuinely new frame
        # look spuriously future-dated.
        now = self._monotonic_ns() if now_monotonic_ns is None else now_monotonic_ns
        return self._fresh_frame(frame, max_age_ms, now)

    def latest_left_fresh(self, max_age_ms: float,
                          now_monotonic_ns: Optional[int] = None) -> Optional[GloveFrame]:
        """Return the left sample only while fresh, independently of right."""
        with self._lock:
            frame = (
                None if self._latest_left is None
                else _copy_frame(self._latest_left)
            )
        now = self._monotonic_ns() if now_monotonic_ns is None else now_monotonic_ns
        return self._fresh_frame(frame, max_age_ms, now)

    def latest_pair(self) -> Optional[DualGloveFramePair]:
        """Return the newest callback-local pair where both sides updated."""
        with self._lock:
            self._raise_pair_fault_locked()
            return (
                None if self._latest_pair is None
                else _copy_pair(self._latest_pair)
            )

    @staticmethod
    def _fresh_pair(pair: Optional[DualGloveFramePair], max_age_ms: float,
                    now_monotonic_ns: int) -> Optional[DualGloveFramePair]:
        GloveStreamReader._validate_freshness_args(
            max_age_ms, now_monotonic_ns)
        if pair is None:
            return None
        # GloveFrame is intentionally mutable for legacy callers. Revalidate the
        # pair identity here so accidental mutation fails closed.
        if (not pair.left.is_update or not pair.right.is_update
                or pair.left.side != "left" or pair.right.side != "right"
                or pair.left.recv_monotonic_ns != pair.recv_monotonic_ns
                or pair.right.recv_monotonic_ns != pair.recv_monotonic_ns):
            return None
        received = pair.recv_monotonic_ns
        if type(received) is not int or received < 0:
            return None
        age_ns = now_monotonic_ns - received
        if age_ns < 0 or age_ns >= float(max_age_ms) * 1_000_000:
            return None
        return pair

    def latest_pair_fresh(
            self, max_age_ms: float,
            now_monotonic_ns: Optional[int] = None,
    ) -> Optional[DualGloveFramePair]:
        """Return the latest true dual update while strictly younger than age."""
        # Latch first, then sample the default clock. Otherwise a callback that
        # arrives between those operations can look spuriously newer than now.
        with self._lock:
            self._raise_pair_fault_locked()
            pair = (
                None if self._latest_pair is None
                else _copy_pair(self._latest_pair)
            )
        now = self._monotonic_ns() if now_monotonic_ns is None else now_monotonic_ns
        fresh = self._fresh_pair(pair, max_age_ms, now)
        return None if fresh is None else _copy_pair(fresh)

    def pair_history_since(
            self, pair_sequence: int,
    ) -> Tuple[DualGloveFramePair, ...]:
        """Return retained pairs after an exclusive pair-sequence cursor.

        ``-1`` starts before pair sequence zero. If any requested pair has
        already fallen out of the bounded ring, ``PairHistoryOverflowError`` is
        raised rather than silently returning a discontinuous calibration
        window. ``callback_index`` remains diagnostic metadata and may contain
        truthful gaps where only one side updated.
        """
        if type(pair_sequence) is not int:
            raise TypeError("pair_sequence cursor must be a built-in int")
        if pair_sequence < -1:
            raise ValueError("pair_sequence cursor must be >= -1")
        with self._lock:
            self._raise_pair_fault_locked()
            if self._pair_history:
                first_retained = self._pair_history[0].pair_sequence
                first_requested = pair_sequence + 1
                if first_requested < first_retained:
                    raise PairHistoryOverflowError(
                        "dual glove pair history overflow: "
                        f"pair sequence {first_requested} is no longer retained; "
                        f"earliest retained is {first_retained}"
                    )
            pairs = tuple(
                _copy_pair(pair) for pair in self._pair_history
                if pair.pair_sequence > pair_sequence)
        return pairs

    @property
    def frame_count(self) -> int:
        with self._lock:
            return self._count


@dataclass
class ReplayFrame:
    """A recorded frame re-shaped to the interface the viz consumes from a live
    GloveFrame: it exposes ``.quaternions`` (20 wxyz) and ``.sensor_states``
    (20) -- what the skeleton FK and quaternion Revo2 solve read -- plus
    ``.frame_index``, the recorded clamped 6-vector ``.positions``, and
    placeholder ``.power`` / ``.frequency`` so HUD code never crashes. Note:
    unlike GloveFrame.positions (20 node xyz), ReplayFrame.positions is the 6
    Revo2 channel targets that were actually sent/computed when recording."""
    frame_index: int
    quaternions: List[Tuple[float, float, float, float]]
    sensor_states: List[int]
    positions: List[int]
    power: float = 0.0
    frequency: int = 0
    side: str = "right"
    is_update: bool = True
    recv_monotonic_ns: int = 0
    target_valid: bool = True

    @property
    def isUpdate(self) -> bool:
        return self.is_update


class ReplayFrameSource:
    """A legacy-right or v2-dual recording as a glove-frame source.

    Exposes the SAME tiny interface the viz consumes from GloveStreamReader --
    start() / stop() / latest() / latest_left() / frame_count -- so the existing
    3D viz can be driven with NO glove and NO hardware. Frames are played on a
    background daemon thread, paced by the recorded timestamps via
    recording.iter_playback (``speed`` multiplies, ``sleep`` is injectable for
    tests). For an old single-hand recording, latest_left() remains None. For a
    versioned dual fixture, right and left are published atomically from each
    control frame. With ``loop=True`` playback restarts until stopped.

    stop() signals the thread to finish; join() waits for it (handy in tests
    with a no-op sleep so the whole file plays synchronously).
    """

    def __init__(self, path: str, speed: float = 1.0, loop: bool = False,
                 sleep=None):
        import time as _time
        self._path = path
        self._speed = speed
        self._loop = loop
        self._sleep = sleep if sleep is not None else _time.sleep
        self._lock = threading.Lock()
        self._latest: Optional[ReplayFrame] = None
        self._latest_left: Optional[ReplayFrame] = None
        self._count = 0
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._recording_schema = detect_recording_schema(path)
        if self._recording_schema == DUAL_RECORDING_SCHEMA:
            self._meta, self._frames = load_dual_recording(path, with_meta=True)
        else:
            self._meta, self._frames = load_recording(path, with_meta=True)

    @property
    def meta(self) -> dict:
        return self._meta

    def _publish(self, rf: ReplayFrame) -> None:
        with self._lock:
            self._latest = rf
            self._count += 1

    def _publish_dual(self, left: ReplayFrame, right: ReplayFrame) -> None:
        with self._lock:
            self._latest_left = left
            self._latest = right
            self._count += 1

    @staticmethod
    def _dual_replay_frame(hand) -> ReplayFrame:
        return ReplayFrame(
            frame_index=hand.source_frame_index,
            quaternions=list(hand.quaternions),
            sensor_states=list(hand.sensor_states),
            positions=list(normalized_to_raw(hand.target)),
            side=hand.side,
            is_update=hand.is_update,
            recv_monotonic_ns=hand.recv_monotonic_ns,
            target_valid=hand.target_valid,
        )

    def _run(self) -> None:
        # interruptible sleep: stop() between frames ends playback promptly
        def sleep(dt):
            if self._stop.is_set():
                return
            self._sleep(dt)

        while not self._stop.is_set():
            if self._recording_schema == DUAL_RECORDING_SCHEMA:
                frames = iter_dual_playback(
                    self._frames, speed=self._speed, sleep=sleep
                )
            else:
                frames = iter_playback(self._frames, speed=self._speed, sleep=sleep)
            for rec in frames:
                if self._stop.is_set():
                    return
                if self._recording_schema == DUAL_RECORDING_SCHEMA:
                    self._publish_dual(
                        self._dual_replay_frame(rec.left),
                        self._dual_replay_frame(rec.right),
                    )
                else:
                    self._publish(ReplayFrame(
                        frame_index=rec.frame_index,
                        quaternions=list(rec.quaternions),
                        sensor_states=list(rec.sensor_states),
                        positions=list(rec.positions),
                    ))
            if not self._loop:
                return

    def start(self) -> int:
        """Begin replay. Returns 1 for legacy-right or 3 for explicit dual."""
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        return 3 if self._recording_schema == DUAL_RECORDING_SCHEMA else 1

    def stop(self) -> None:
        self._stop.set()

    def join(self, timeout: Optional[float] = None) -> None:
        if self._thread is not None:
            self._thread.join(timeout)

    @property
    def playback_finished(self) -> bool:
        """Whether a non-looping replay consumed its complete recording."""
        return (
            not self._loop
            and self._thread is not None
            and not self._thread.is_alive()
        )

    def latest(self) -> Optional[ReplayFrame]:
        with self._lock:
            return self._latest

    def latest_left(self) -> Optional[ReplayFrame]:
        with self._lock:
            return self._latest_left

    @property
    def frame_count(self) -> int:
        with self._lock:
            return self._count
