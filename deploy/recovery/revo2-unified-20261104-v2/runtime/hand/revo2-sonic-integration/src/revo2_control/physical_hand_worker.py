"""Isolated, fail-closed worker for one physical Revo2 hand.

The public dataclasses in this module are deliberately dependency-free and
pickle-safe so a left and a right hand can each live in a ``spawn`` process.
The process owns exactly one serial client.  Motion uses a latest-only queue;
cancel/close requests use a separate lossless control queue and are always
drained first.

No hardware is opened by importing this module.  The BrainCo wrapper is loaded
only by :func:`connect_verified_hand` inside the child process.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import multiprocessing
from multiprocessing.context import BaseContext
import os
import queue
import time
from typing import Any, Awaitable, Callable, Iterator, Mapping, Protocol, Tuple, Union

from .hand import (
    IncompleteTouchSensorMask,
    SDKTransportCloseUnconfirmed,
    SDKTransportOperationError,
)
from .safety import MOVE_DURATION_MAX_MS, MOVE_DURATION_MIN_MS
from .sonic_contract import raw_vector
from .sonic_hand_identity import device_info_snapshot, verify_hand_device
from .sdk_diagnostics import SDKTrace, current_trace, trace_scope, traced_call

Raw6 = Tuple[int, int, int, int, int, int]
IdentityItems = Tuple[Tuple[str, str], ...]
CONNECT_ATTEMPTS = 3
CONNECT_RETRY_SECONDS = 1.000
MEASUREMENT_ATTEMPTS = 3
MEASUREMENT_RETRY_SECONDS = 0.010
# Connection deadlines belong to the parent process. Cancelling a native SDK
# read and then awaiting modbus_close can deadlock the vendor transport. The
# parent retires this serial owner on expiry, before any replacement opens it.
SDK_MOVE_TIMEOUT_SECONDS = 0.150
SDK_READ_STATE_TIMEOUT_SECONDS = 0.150
SDK_STOP_TIMEOUT_SECONDS = 0.200
SDK_CLOSE_TIMEOUT_SECONDS = 1.500
TOUCH_SENSOR_ENABLE_SETTLE_SECONDS = 1.0
TOUCH_SENSOR_RESET_SETTLE_SECONDS = 2.0
# Active tactile reads share the hand's serial transport with 50 Hz motor
# control.  Bound one sensor transaction to half of the 200 ms command lease so
# a missing sensor response cannot indefinitely starve motion/measurement work.
TACTILE_TRANSACTION_TIMEOUT_SECONDS = 0.100
# Touch setup deliberately includes the vendor's one-second enable settle and,
# for a reported sensor fault, one two-second reset settle.  Complete that work
# before READY; active-loop tactile reads always use the shorter bound above.
TOUCH_TACTILE_STARTUP_TIMEOUT_SECONDS = (
    TOUCH_SENSOR_ENABLE_SETTLE_SECONDS
    + TOUCH_SENSOR_RESET_SETTLE_SECONDS
    + 1.0
)
# Retry one partial enable/transport failure before READY. Together with the
# bounded connect and the existing 0.5 s backoff this fits the field launcher's
# 20 s startup budget; the long sensor settles never enter active following.
TOUCH_TACTILE_STARTUP_ATTEMPTS = 2
RECOVERY_FRESH_MEASUREMENTS = 3
RECOVERY_MEASUREMENT_INTERVAL_SECONDS = 0.020
RECOVERY_BACKOFF_SECONDS = (0.250, 0.500, 1.000, 2.000)
TACTILE_RECOVERY_COOLDOWN_SECONDS = (0.500, 1.000, 2.000, 5.000)
TACTILE_ACQUISITION_DISABLED_ERROR = (
    "tactile_acquisition_disabled_after_transport_recovery"
)


class PhysicalHandWorkerError(RuntimeError):
    """A worker envelope or physical-hand operation violated its contract."""


class SDKOperationTimeout(PhysicalHandWorkerError):
    """One bounded SDK operation exceeded its transport availability budget."""


async def _bounded_sdk_call(
    operation: str,
    awaitable: Awaitable[Any],
    timeout_seconds: float,
) -> Any:
    """Await one SDK operation with a named, deterministic timeout."""
    async def bounded() -> Any:
        try:
            return await asyncio.wait_for(awaitable, timeout=timeout_seconds)
        except asyncio.TimeoutError as exc:
            raise SDKOperationTimeout(
                f"{operation} timed out after {timeout_seconds:.3f}s"
            ) from exc

    return await traced_call(operation, bounded(), timeout_seconds=timeout_seconds)


def _exact_int(value: Any, name: str, minimum: int | None = None) -> int:
    if type(value) is not int:
        raise ValueError(f"{name} must be a built-in int")
    if minimum is not None and value < minimum:
        raise ValueError(f"{name} must be >= {minimum}")
    return value


def _context_fields(
    generation: Any,
    session_id: Any,
    seq: Any,
    control_frame_index: Any,
    deadline_ns: Any,
    *,
    lifecycle: bool,
) -> None:
    _exact_int(generation, "generation", -1 if lifecycle else 0)
    if type(session_id) is not str or not session_id:
        raise ValueError("session_id must be a non-empty str")
    _exact_int(seq, "seq", -1 if lifecycle else 0)
    _exact_int(
        control_frame_index,
        "control_frame_index",
        -1 if lifecycle else 0,
    )
    _exact_int(deadline_ns, "deadline_ns", 0)


def _strict_raw6(value: Any, name: str) -> Raw6:
    try:
        checked = raw_vector(value, name)
    except Exception as exc:
        raise ValueError(str(exc)) from exc
    return checked


def _strict_int6(value: Any, name: str) -> Raw6:
    if type(value) not in (tuple, list) or len(value) != 6:
        raise ValueError(f"{name} must be a 6-element list/tuple")
    out = []
    for index, component in enumerate(value):
        out.append(_exact_int(component, f"{name}[{index}]"))
    return tuple(out)  # type: ignore[return-value]


def _strict_int_tuple(value: Any, name: str, length: int) -> Tuple[int, ...]:
    if type(value) not in (tuple, list) or len(value) != length:
        raise ValueError(f"{name} must be a {length}-element list/tuple")
    out = []
    for index, component in enumerate(value):
        out.append(_exact_int(component, f"{name}[{index}]"))
    return tuple(out)


@dataclass(frozen=True, slots=True)
class HandEndpointConfig:
    """Immutable physical identity and timing for one serial-owned hand."""

    side: str
    port: str
    expected_hand_serial: str
    expected_hardware_type: str
    baudrate: int = 460800
    slave_id: int = 127
    move_durations_ms: Raw6 = (200, 200, 200, 200, 200, 200)
    move_duration_min_ms: int = MOVE_DURATION_MIN_MS
    measurement_interval_ms: int = 20
    queue_poll_interval_ms: int = 2
    tactile_kind: str = "none"
    # BrainCo's Revo2Touch Modbus reference polls the capacitive status at
    # 50 ms. Faster rates documented for other collector APIs do not apply to
    # this sequential Python register path on the CH341/CH340 transport.
    tactile_interval_ms: int = 50
    tactile_detail_interval_ms: int = 100

    def __post_init__(self) -> None:
        if self.side not in ("left", "right"):
            raise ValueError("side must be left or right")
        if type(self.port) is not str or not os.path.isabs(self.port):
            raise ValueError("port must be an explicit absolute path")
        if type(self.expected_hand_serial) is not str or not self.expected_hand_serial:
            raise ValueError("expected_hand_serial is required")
        if (
            type(self.expected_hardware_type) is not str
            or not self.expected_hardware_type
        ):
            raise ValueError("expected_hardware_type is required")
        _exact_int(self.baudrate, "baudrate", 1)
        _exact_int(self.slave_id, "slave_id", 1)
        if self.slave_id > 247:
            raise ValueError("slave_id must be <= 247")
        durations = _strict_int6(self.move_durations_ms, "move_durations_ms")
        _exact_int(self.move_duration_min_ms, "move_duration_min_ms", 1)
        if self.move_duration_min_ms > MOVE_DURATION_MAX_MS:
            raise ValueError(
                f"move_duration_min_ms must be in [1, {MOVE_DURATION_MAX_MS}]"
            )
        if any(
            value < self.move_duration_min_ms or value > MOVE_DURATION_MAX_MS
            for value in durations
        ):
            raise ValueError(
                "move_durations_ms values must be in "
                f"[{self.move_duration_min_ms}, {MOVE_DURATION_MAX_MS}]"
            )
        object.__setattr__(self, "move_durations_ms", durations)
        _exact_int(self.measurement_interval_ms, "measurement_interval_ms", 1)
        _exact_int(self.queue_poll_interval_ms, "queue_poll_interval_ms", 1)
        if self.tactile_kind not in ("none", "touch", "pressure", "array"):
            raise ValueError("tactile_kind must be none, touch, pressure, or array")
        _exact_int(self.tactile_interval_ms, "tactile_interval_ms", 1)
        _exact_int(
            self.tactile_detail_interval_ms,
            "tactile_detail_interval_ms",
            1,
        )


@dataclass(frozen=True, slots=True)
class MoveRequest:
    generation: int
    session_id: str
    seq: int
    control_frame_index: int
    deadline_ns: int
    positions_raw: Raw6

    def __post_init__(self) -> None:
        _context_fields(
            self.generation,
            self.session_id,
            self.seq,
            self.control_frame_index,
            self.deadline_ns,
            lifecycle=False,
        )
        if self.deadline_ns <= 0:
            raise ValueError("move deadline_ns must be > 0")
        object.__setattr__(
            self,
            "positions_raw",
            _strict_raw6(self.positions_raw, "positions_raw"),
        )


@dataclass(frozen=True, slots=True)
class CancelRequest:
    generation: int
    session_id: str
    seq: int
    control_frame_index: int
    deadline_ns: int
    reason: str

    def __post_init__(self) -> None:
        _context_fields(
            self.generation,
            self.session_id,
            self.seq,
            self.control_frame_index,
            self.deadline_ns,
            lifecycle=False,
        )
        if type(self.reason) is not str or not self.reason:
            raise ValueError("cancel reason must be a non-empty str")


@dataclass(frozen=True, slots=True)
class CloseRequest:
    generation: int
    session_id: str
    seq: int
    control_frame_index: int
    deadline_ns: int
    reason: str

    def __post_init__(self) -> None:
        _context_fields(
            self.generation,
            self.session_id,
            self.seq,
            self.control_frame_index,
            self.deadline_ns,
            lifecycle=False,
        )
        if type(self.reason) is not str or not self.reason:
            raise ValueError("close reason must be a non-empty str")


WorkerRequest = Union[MoveRequest, CancelRequest, CloseRequest]


@dataclass(frozen=True, slots=True)
class Ready:
    generation: int
    session_id: str
    seq: int
    control_frame_index: int
    deadline_ns: int
    side: str
    device_identity: IdentityItems

    def __post_init__(self) -> None:
        _context_fields(
            self.generation,
            self.session_id,
            self.seq,
            self.control_frame_index,
            self.deadline_ns,
            lifecycle=True,
        )
        if self.side not in ("left", "right"):
            raise ValueError("ready side must be left or right")
        if type(self.device_identity) is not tuple or not self.device_identity:
            raise ValueError("device_identity must be a non-empty tuple")
        for item in self.device_identity:
            if (
                type(item) is not tuple
                or len(item) != 2
                or type(item[0]) is not str
                or type(item[1]) is not str
            ):
                raise ValueError("device_identity items must be (str, str)")


@dataclass(frozen=True, slots=True)
class Measurement:
    generation: int
    session_id: str
    seq: int
    control_frame_index: int
    deadline_ns: int
    side: str
    measured_monotonic_ns: int
    position_raw: Raw6
    speed_raw: Raw6
    current_raw: Raw6
    motor_state: Raw6

    def __post_init__(self) -> None:
        _context_fields(
            self.generation,
            self.session_id,
            self.seq,
            self.control_frame_index,
            self.deadline_ns,
            lifecycle=True,
        )
        if self.side not in ("left", "right"):
            raise ValueError("measurement side must be left or right")
        _exact_int(self.measured_monotonic_ns, "measured_monotonic_ns", 0)
        object.__setattr__(
            self, "position_raw", _strict_raw6(self.position_raw, "position_raw")
        )
        for field_name in ("speed_raw", "current_raw", "motor_state"):
            object.__setattr__(
                self,
                field_name,
                _strict_int6(getattr(self, field_name), field_name),
            )


@dataclass(frozen=True, slots=True)
class Applied:
    generation: int
    session_id: str
    seq: int
    control_frame_index: int
    deadline_ns: int
    side: str
    applied_monotonic_ns: int
    requested_raw: Raw6
    applied_raw: Raw6

    def __post_init__(self) -> None:
        _context_fields(
            self.generation,
            self.session_id,
            self.seq,
            self.control_frame_index,
            self.deadline_ns,
            lifecycle=False,
        )
        if self.side not in ("left", "right"):
            raise ValueError("applied side must be left or right")
        _exact_int(self.applied_monotonic_ns, "applied_monotonic_ns", 0)
        object.__setattr__(
            self, "requested_raw", _strict_raw6(self.requested_raw, "requested_raw")
        )
        object.__setattr__(
            self, "applied_raw", _strict_raw6(self.applied_raw, "applied_raw")
        )


@dataclass(frozen=True, slots=True)
class Cancelled:
    """One accepted CancelRequest completed the existing SDK stop path.

    This is an internal execution receipt, not a measured zero-speed or
    torque-disable assertion. Close/shutdown never produce this receipt.
    """

    generation: int
    session_id: str
    seq: int
    control_frame_index: int
    deadline_ns: int
    side: str
    cancelled_monotonic_ns: int

    def __post_init__(self) -> None:
        _context_fields(
            self.generation,
            self.session_id,
            self.seq,
            self.control_frame_index,
            self.deadline_ns,
            lifecycle=False,
        )
        if self.side not in ("left", "right"):
            raise ValueError("cancelled side must be left or right")
        _exact_int(self.cancelled_monotonic_ns, "cancelled_monotonic_ns", 0)


@dataclass(frozen=True, slots=True)
class MoveDropped:
    """Terminal non-fatal outcome for a move that never reached the SDK."""

    generation: int
    session_id: str
    seq: int
    control_frame_index: int
    deadline_ns: int
    side: str
    dropped_monotonic_ns: int
    reason: str
    requested_raw: Raw6

    def __post_init__(self) -> None:
        _context_fields(
            self.generation,
            self.session_id,
            self.seq,
            self.control_frame_index,
            self.deadline_ns,
            lifecycle=False,
        )
        if self.side not in ("left", "right"):
            raise ValueError("dropped move side must be left or right")
        _exact_int(self.dropped_monotonic_ns, "dropped_monotonic_ns", 0)
        if self.dropped_monotonic_ns < self.deadline_ns:
            raise ValueError("dropped move timestamp must be at/after its deadline")
        if type(self.reason) is not str or not self.reason:
            raise ValueError("dropped move reason must be a non-empty str")
        object.__setattr__(
            self,
            "requested_raw",
            _strict_raw6(self.requested_raw, "requested_raw"),
        )


@dataclass(frozen=True, slots=True)
class Fault:
    generation: int
    session_id: str
    seq: int
    control_frame_index: int
    deadline_ns: int
    side: str
    fault_monotonic_ns: int
    code: str
    detail: str
    fatal: bool

    def __post_init__(self) -> None:
        _context_fields(
            self.generation,
            self.session_id,
            self.seq,
            self.control_frame_index,
            self.deadline_ns,
            lifecycle=True,
        )
        if self.side not in ("left", "right"):
            raise ValueError("fault side must be left or right")
        _exact_int(self.fault_monotonic_ns, "fault_monotonic_ns", 0)
        if type(self.code) is not str or not self.code:
            raise ValueError("fault code must be a non-empty str")
        if type(self.detail) is not str or not self.detail:
            raise ValueError("fault detail must be a non-empty str")
        if type(self.fatal) is not bool:
            raise ValueError("fault fatal must be bool")


@dataclass(frozen=True, slots=True)
class TransportStatus:
    """One explicit serial-ownership state transition from the worker.

    ``busy`` brackets a bounded SDK call, ``recovering`` means the old
    transport is no longer trusted, and ``ready`` is emitted only after the
    verified connection can again return fresh motor feedback.
    """

    generation: int
    session_id: str
    seq: int
    control_frame_index: int
    deadline_ns: int
    side: str
    status_monotonic_ns: int
    state: str
    operation: str
    detail: str = ""
    attempt: int = 0

    def __post_init__(self) -> None:
        _context_fields(
            self.generation,
            self.session_id,
            self.seq,
            self.control_frame_index,
            self.deadline_ns,
            lifecycle=True,
        )
        if self.side not in ("left", "right"):
            raise ValueError("transport status side must be left or right")
        _exact_int(self.status_monotonic_ns, "status_monotonic_ns", 0)
        if self.state not in ("busy", "recovering", "ready"):
            raise ValueError("transport state must be busy, recovering, or ready")
        if type(self.operation) is not str or not self.operation:
            raise ValueError("transport operation must be a non-empty str")
        if type(self.detail) is not str:
            raise ValueError("transport detail must be str")
        _exact_int(self.attempt, "transport attempt", 0)


@dataclass(frozen=True, slots=True)
class TactileSample:
    """One real tactile read, including a non-fatal failed read.

    ``values`` is fixed-shape by modality.  Touch uses five concatenated
    5-vectors in ``normal, tangential, direction, proximity, status`` order.
    A failed read has no values and carries a non-empty ``error``; it is still
    emitted so the parent can durably preserve the gap without stopping motor
    control.
    """

    generation: int
    session_id: str
    seq: int
    control_frame_index: int
    deadline_ns: int
    side: str
    sample_monotonic_ns: int
    hardware_type: str
    modality: str
    values: Tuple[int, ...]
    data_type: str = ""
    sensor_status: int = 0
    warmup_complete: bool = False
    valid: bool = True
    error: str = ""

    def __post_init__(self) -> None:
        _context_fields(
            self.generation,
            self.session_id,
            self.seq,
            self.control_frame_index,
            self.deadline_ns,
            lifecycle=True,
        )
        if self.side not in ("left", "right"):
            raise ValueError("tactile side must be left or right")
        _exact_int(self.sample_monotonic_ns, "sample_monotonic_ns", 0)
        if type(self.hardware_type) is not str or not self.hardware_type:
            raise ValueError("tactile hardware_type must be a non-empty str")
        lengths = {
            "touch": 25,
            "pressure_summary": 6,
            "pressure_detail": 91,
            "array_pressure": 25,
        }
        if self.modality not in lengths:
            raise ValueError("unsupported tactile modality")
        if type(self.values) not in (tuple, list):
            raise ValueError("tactile values must be a tuple/list")
        values = tuple(self.values)
        if any(type(value) is not int for value in values):
            raise ValueError("tactile values must contain built-in ints")
        object.__setattr__(self, "values", values)
        if type(self.data_type) is not str:
            raise ValueError("tactile data_type must be str")
        _exact_int(self.sensor_status, "tactile sensor_status", 0)
        if self.sensor_status > 0x1F:
            raise ValueError("tactile sensor_status must fit five bits")
        if type(self.warmup_complete) is not bool:
            raise ValueError("tactile warmup_complete must be bool")
        if type(self.valid) is not bool or type(self.error) is not str:
            raise ValueError("tactile valid/error types are invalid")
        if self.valid:
            if self.error:
                raise ValueError("valid tactile sample must not have an error")
            if len(values) != lengths[self.modality]:
                raise ValueError(
                    f"{self.modality} must contain {lengths[self.modality]} values"
                )
            if self.modality.startswith("pressure_") and not self.data_type:
                raise ValueError("pressure tactile sample requires data_type")
            if self.modality == "array_pressure" and any(
                value < 0 or value > 0xFFFF for value in values
            ):
                raise ValueError("array pressure values must be uint16")
        elif values or not self.error:
            raise ValueError(
                "invalid tactile sample must have no values and a non-empty error"
            )


WorkerEvent = Union[
    Ready,
    Measurement,
    Applied,
    Cancelled,
    MoveDropped,
    Fault,
    TransportStatus,
    TactileSample,
]


class AsyncHand(Protocol):
    async def read_state(self) -> Any: ...

    async def move(
        self,
        positions: Tuple[int, ...],
        durations_ms: Tuple[int, ...],
        min_ms: int = MOVE_DURATION_MIN_MS,
        max_ms: int = MOVE_DURATION_MAX_MS,
    ) -> Any: ...

    async def stop(self) -> None: ...

    async def close(self) -> None: ...

    async def enable_touch_sensors(self, bits: int = 0x1F) -> None: ...

    async def verify_touch_sensors_enabled(self, bits: int = 0x1F) -> int: ...

    async def reset_touch_sensors(self, bits: int) -> None: ...

    async def read_touch_raw_fixed(self) -> Mapping[str, Any]: ...

    async def read_pressure_data_type(self) -> str: ...

    async def read_pressure_summary_raw(self) -> Any: ...

    async def read_pressure_detail_raw(self) -> Any: ...

    async def read_array_pressure_raw(self) -> Mapping[str, Any]: ...


@dataclass(frozen=True, slots=True)
class ConnectedHand:
    hand: AsyncHand
    identity: Mapping[str, Any]


Clock = Callable[[], int]
BeforeApplied = Callable[[], Awaitable[None]]


_STARTUP = (-1, "worker_startup", -1, -1, 0)


def _identity_items(snapshot: Mapping[str, Any]) -> IdentityItems:
    return tuple(sorted((str(key), str(value)) for key, value in snapshot.items()))


def _request_context(request: WorkerRequest) -> tuple[int, str, int, int, int]:
    return (
        request.generation,
        request.session_id,
        request.seq,
        request.control_frame_index,
        request.deadline_ns,
    )


async def connect_verified_hand(config: HandEndpointConfig) -> ConnectedHand:
    """Production connector: explicit tty, strict register map, exact identity."""
    from .hand import Revo2Hand

    async def open_with_fast_retries() -> Any:
        for attempt in range(CONNECT_ATTEMPTS):
            try:
                trace = current_trace()
                if trace is not None:
                    trace.new_connection()
                return await Revo2Hand.connect(
                    port=config.port,
                    baudrate=config.baudrate,
                    slave_id=config.slave_id,
                    strict_hardware_type=True,
                )
            except SDKTransportCloseUnconfirmed:
                # A retry in this process could overlap the unclosed client.
                raise
            except Exception:
                if attempt + 1 >= CONNECT_ATTEMPTS:
                    raise
                await asyncio.sleep(CONNECT_RETRY_SECONDS)
        raise AssertionError("unreachable connect retry state")

    # Keep the native handshake intact. Startup/reconnect are supervised by
    # the parent's process watchdog, including a native call that never returns.
    hand = await traced_call("connect", open_with_fast_retries())
    try:
        info = hand.info
        if info is None:
            info = await _bounded_sdk_call(
                "device_info",
                hand.device_info(),
                SDK_READ_STATE_TIMEOUT_SECONDS,
            )
        snapshot = device_info_snapshot(info)
        verify_hand_device(
            config.side,
            snapshot,
            expected_serial=config.expected_hand_serial,
            expected_hardware_type=config.expected_hardware_type,
        )
        await _bounded_sdk_call(
            "set_unit_mode_normalized",
            hand.set_unit_mode_normalized(),
            SDK_MOVE_TIMEOUT_SECONDS,
        )
    except BaseException as operation_error:
        try:
            await _bounded_sdk_call(
                "connect_cleanup_close",
                hand.close(),
                SDK_CLOSE_TIMEOUT_SECONDS,
            )
        except BaseException as close_error:
            raise SDKTransportCloseUnconfirmed(
                f"transport_close_unconfirmed:connect_verification:"
                f"{type(operation_error).__name__}:{operation_error};"
                f"close:{type(close_error).__name__}:{close_error}"
            ) from close_error
        raise
    return ConnectedHand(hand=hand, identity=dict(snapshot))


class HandWorkerCore:
    """Async, hardware-agnostic command core used inside one serial process."""

    def __init__(
        self,
        config: HandEndpointConfig,
        hand: AsyncHand,
        identity: Mapping[str, Any],
        *,
        clock_ns: Clock = time.monotonic_ns,
    ) -> None:
        if not identity:
            raise ValueError("verified device identity is required")
        self.config = config
        self.hand = hand
        self.identity = dict(identity)
        self.clock_ns = clock_ns
        self.active_generation = -1
        self.active_session_id = ""
        self.last_started_seq = -1
        self.last_context = _STARTUP
        self.cancelled = False
        self._cancel_request: CancelRequest | None = None
        self.closing = False
        self.faulted = False
        self._closed = False
        # A new serial owner does not power-cycle the hand. A trajectory from
        # a lost previous process may still exist even before our first move.
        # Only a successful stop establishes a known stopped SDK context.
        self._motion_may_be_active = True
        self._pressure_data_type = ""
        self._touch_sensors_enabled = False
        self._touch_reset_attempted = False
        self._touch_incomplete_mask_bits = 0
        self._bind_trace()

    def _bind_trace(self) -> SDKTrace | None:
        trace = current_trace()
        if trace is not None:
            trace.context = lambda: dict(zip(
                ("generation", "session_id", "seq", "control_frame_index", "deadline_ns"),
                self.last_context,
            ))
        return trace

    def ready(self) -> Ready:
        return Ready(
            *_STARTUP,
            side=self.config.side,
            device_identity=_identity_items(self.identity),
        )

    def _advance_generation(self, generation: int, session_id: str) -> bool:
        if generation < self.active_generation:
            return False
        if generation == self.active_generation:
            return session_id == self.active_session_id
        self.active_generation = generation
        self.active_session_id = session_id
        self.last_started_seq = -1
        self.cancelled = False
        self._cancel_request = None
        return True

    def observe_superseding_move(self, request: MoveRequest) -> None:
        """Advance generation without writing, used after an in-flight SDK call."""
        self._advance_generation(request.generation, request.session_id)

    def _accept_control(self, request: Union[CancelRequest, CloseRequest]) -> bool:
        if isinstance(request, CloseRequest):
            # Local shutdown is fail-closed even if an obsolete producer supplied
            # the correlation envelope.
            if request.generation >= self.active_generation:
                self._advance_generation(request.generation, request.session_id)
                self.last_context = _request_context(request)
            self.cancelled = True
            self.closing = True
            self._cancel_request = None
            return True
        # Stopping is fail-closed for the same reason a close is.  A glove-source
        # restart bumps the parent's cancel generation to exactly this worker's
        # active generation while changing the session id, so requiring an exact
        # session match here silently dropped the revoke: no stop reached the
        # hardware and a retired-session target could still be written.  A stale
        # request (lower generation) is still refused.
        if request.generation < self.active_generation:
            return False
        self._advance_generation(request.generation, request.session_id)
        self.last_context = _request_context(request)
        self.cancelled = True
        self._cancel_request = request
        return True

    async def _stop_motion(
        self,
        request: WorkerRequest | None,
        *,
        reason: str,
    ) -> Tuple[WorkerEvent, ...]:
        """Stop possible motion, including unknown context from a lost owner."""
        if not self._motion_may_be_active:
            return ()
        try:
            await _bounded_sdk_call(
                "stop",
                self.hand.stop(),
                SDK_STOP_TIMEOUT_SECONDS,
            )
        except BaseException as exc:
            self.faulted = True
            return (
                self.fault_for(
                    request,
                    code=(
                        "stop_timeout"
                        if isinstance(exc, SDKOperationTimeout)
                        else "stop_failed"
                    ),
                    detail=f"{reason}:{type(exc).__name__}: {exc}",
                    fatal=True,
                ),
            )
        self._motion_may_be_active = False
        return ()

    async def handle(
        self,
        request: WorkerRequest,
        *,
        before_applied: BeforeApplied | None = None,
    ) -> Tuple[WorkerEvent, ...]:
        self._bind_trace()
        if isinstance(request, (CancelRequest, CloseRequest)):
            if not self._accept_control(request):
                return ()
            events = await self._stop_motion(request, reason=request.reason)
            if events or self.faulted or isinstance(request, CloseRequest):
                return events
            self._cancel_request = None
            return (
                Cancelled(
                    *_request_context(request),
                    side=self.config.side,
                    cancelled_monotonic_ns=self.clock_ns(),
                ),
            )
        if not isinstance(request, MoveRequest):
            raise TypeError(f"unsupported worker request: {type(request).__name__}")
        if self.closing or self.faulted:
            return ()
        if not self._advance_generation(request.generation, request.session_id):
            return ()
        if self.cancelled or request.seq <= self.last_started_seq:
            return ()
        now_ns = self.clock_ns()
        if now_ns < 0:
            raise PhysicalHandWorkerError("worker clock returned a negative value")
        if now_ns >= request.deadline_ns:
            return (
                MoveDropped(
                    request.generation,
                    request.session_id,
                    request.seq,
                    request.control_frame_index,
                    request.deadline_ns,
                    side=self.config.side,
                    dropped_monotonic_ns=now_ns,
                    reason="deadline_expired",
                    requested_raw=request.positions_raw,
                ),
            )

        self.last_started_seq = request.seq
        self.last_context = _request_context(request)
        # The SDK call is non-blocking with respect to the physical trajectory.
        # Mark motion possible before awaiting it: an exception can happen after
        # the device accepted the write, so the fault path must still stop.
        self._motion_may_be_active = True
        try:
            sent = await _bounded_sdk_call(
                "move",
                self.hand.move(
                    request.positions_raw,
                    self.config.move_durations_ms,
                    min_ms=self.config.move_duration_min_ms,
                    max_ms=MOVE_DURATION_MAX_MS,
                ),
                SDK_MOVE_TIMEOUT_SECONDS,
            )
            applied_raw = _strict_raw6(sent, "sdk_applied_raw")
        except BaseException as exc:
            self.faulted = True
            move_fault = self.fault_for(
                    request,
                    code=(
                        "move_timeout"
                        if isinstance(exc, SDKOperationTimeout)
                        else "move_failed"
                    ),
                    detail=f"{type(exc).__name__}: {exc}",
                    fatal=True,
            )
            stop_events = await self._stop_motion(request, reason="move_failed")
            return (move_fault, *stop_events)

        if before_applied is not None:
            await before_applied()
        if (
            self.closing
            or self.cancelled
            or request.generation != self.active_generation
            or request.session_id != self.active_session_id
        ):
            return ()
        return (
            Applied(
                request.generation,
                request.session_id,
                request.seq,
                request.control_frame_index,
                request.deadline_ns,
                side=self.config.side,
                applied_monotonic_ns=self.clock_ns(),
                requested_raw=request.positions_raw,
                applied_raw=applied_raw,
            ),
        )

    async def measure(self) -> Measurement:
        self._bind_trace()
        if self.closing or self.faulted:
            raise PhysicalHandWorkerError("measurement requested after worker stop")

        async def read_with_fast_retries() -> Any:
            state = None
            last_error: Exception | None = None
            for attempt in range(1, MEASUREMENT_ATTEMPTS + 1):
                try:
                    state = await self.hand.read_state()
                    break
                except SDKTransportOperationError:
                    # RTU has no request transaction ID. Reusing this client
                    # can assign a late reply to a later motor request.
                    raise
                except Exception as exc:
                    last_error = exc
                    if attempt < MEASUREMENT_ATTEMPTS:
                        await asyncio.sleep(MEASUREMENT_RETRY_SECONDS)
            if state is None:
                assert last_error is not None
                raise PhysicalHandWorkerError(
                    "read_state failed after "
                    f"{MEASUREMENT_ATTEMPTS} attempts: "
                    f"{type(last_error).__name__}: {last_error}"
                ) from last_error
            return state

        # The 150 ms budget covers all fast retries, rather than allowing each
        # retry to consume another full command-lease-sized interval.
        state = await _bounded_sdk_call(
            "read_state",
            read_with_fast_retries(),
            SDK_READ_STATE_TIMEOUT_SECONDS,
        )
        generation, session_id, seq, frame, deadline = self.last_context
        return Measurement(
            generation,
            session_id,
            seq,
            frame,
            deadline,
            side=self.config.side,
            measured_monotonic_ns=self.clock_ns(),
            position_raw=tuple(state.positions),
            speed_raw=tuple(state.speeds),
            current_raw=tuple(state.currents),
            motor_state=tuple(state.states),
        )

    async def tactile(
        self, modality: str, *, allow_setup_recovery: bool = False
    ) -> TactileSample:
        """Read tactile data; long touch setup/recovery is allowed before READY."""
        self._bind_trace()
        if self.closing or self.faulted:
            raise PhysicalHandWorkerError("tactile requested after worker stop")
        generation, session_id, seq, frame, deadline = self.last_context
        now_ns = self.clock_ns
        try:
            data_type = ""
            sensor_status = 0
            warmup_complete = False
            if modality == "touch":
                if not self._touch_sensors_enabled:
                    if not allow_setup_recovery:
                        raise PhysicalHandWorkerError(
                            "touch sensor setup is unavailable during active reads"
                        )
                    if (
                        self._touch_incomplete_mask_bits
                        and not self._touch_reset_attempted
                    ):
                        # The previous failed read remains an invalid startup
                        # sample. Recover only its genuinely missing channels,
                        # once, while no active following is possible.
                        self._touch_reset_attempted = True
                        await self.hand.reset_touch_sensors(
                            bits=self._touch_incomplete_mask_bits
                        )
                        await asyncio.sleep(TOUCH_SENSOR_RESET_SETTLE_SECONDS)
                    # Revo2Touch does not reliably report the five capacitive
                    # groups until the SDK setup register has enabled them.
                    # A setup failure is caught below and preserved as a
                    # non-fatal invalid tactile gap; motor control continues.
                    await self.hand.enable_touch_sensors(bits=0x1F)
                    # BrainCo's official Modbus example waits one second before
                    # verifying the enable mask or reading the first sample.
                    await asyncio.sleep(TOUCH_SENSOR_ENABLE_SETTLE_SECONDS)
                    await self.hand.verify_touch_sensors_enabled(bits=0x1F)
                    self._touch_sensors_enabled = True
                    self._touch_incomplete_mask_bits = 0
                raw = await self.hand.read_touch_raw_fixed()
                fields = ("normal", "tangential", "direction", "proximity", "status")
                if type(raw) is not dict or set(raw) != set(fields):
                    raise PhysicalHandWorkerError(
                        "touch read must return the exact fixed-shape fields"
                    )
                values = tuple(
                    component
                    for field in fields
                    for component in _strict_int_tuple(raw[field], f"touch.{field}", 5)
                )
                status_words = values[20:25]
                reset_bits = sum(
                    1 << index
                    for index, value in enumerate(status_words)
                    if 0 <= value <= 0xFFFF and value & 0x06
                )
                resetter = getattr(self.hand, "reset_touch_sensors", None)
                if (
                    allow_setup_recovery
                    and reset_bits
                    and not self._touch_reset_attempted
                    and resetter is not None
                ):
                    # A low-byte sensor fault is commonly a stale acquisition
                    # channel after power-up. Reset only the affected channels,
                    # once, before policy enable; this is not a motor command.
                    self._touch_reset_attempted = True
                    await resetter(bits=reset_bits)
                    await asyncio.sleep(TOUCH_SENSOR_RESET_SETTLE_SECONDS)
                    raw = await self.hand.read_touch_raw_fixed()
                    if type(raw) is not dict or set(raw) != set(fields):
                        raise PhysicalHandWorkerError(
                            "touch read after reset must return exact fields"
                        )
                    values = tuple(
                        component
                        for field in fields
                        for component in _strict_int_tuple(
                            raw[field], f"touch.{field}", 5
                        )
                    )
                if any(
                    not 0 <= value <= 0xFFFF
                    for value in values[20:25]
                ):
                    raise PhysicalHandWorkerError(
                        "touch status must be packed uint16"
                    )
            elif modality in ("pressure_summary", "pressure_detail"):
                if not self._pressure_data_type:
                    value = await self.hand.read_pressure_data_type()
                    if type(value) is not str or not value:
                        raise PhysicalHandWorkerError(
                            "pressure data type must be a non-empty str"
                        )
                    self._pressure_data_type = value
                data_type = self._pressure_data_type
                if modality == "pressure_summary":
                    raw_values = await self.hand.read_pressure_summary_raw()
                    values = _strict_int_tuple(raw_values, "pressure_summary", 6)
                else:
                    raw_values = await self.hand.read_pressure_detail_raw()
                    values = _strict_int_tuple(raw_values, "pressure_detail", 91)
            elif modality == "array_pressure":
                raw = await self.hand.read_array_pressure_raw()
                if type(raw) is not dict or set(raw) != {
                    "values_u16",
                    "sensor_status",
                    "warmup_complete",
                }:
                    raise PhysicalHandWorkerError(
                        "array pressure read must return exact fixed-shape fields"
                    )
                values = _strict_int_tuple(raw["values_u16"], "array_pressure", 25)
                if any(value < 0 or value > 0xFFFF for value in values):
                    raise PhysicalHandWorkerError(
                        "array pressure values must be uint16"
                    )
                sensor_status = _exact_int(
                    raw["sensor_status"], "array_pressure.sensor_status", 0
                )
                if sensor_status > 0x1F:
                    raise PhysicalHandWorkerError(
                        "array pressure sensor_status must fit five bits"
                    )
                warmup_complete = raw["warmup_complete"]
                if type(warmup_complete) is not bool:
                    raise PhysicalHandWorkerError(
                        "array pressure warmup_complete must be bool"
                    )
            else:
                raise PhysicalHandWorkerError(
                    f"unsupported configured tactile modality {modality!r}"
                )
            return TactileSample(
                generation,
                session_id,
                seq,
                frame,
                deadline,
                side=self.config.side,
                sample_monotonic_ns=now_ns(),
                hardware_type=self.config.expected_hardware_type,
                modality=modality,
                values=values,
                data_type=data_type,
                sensor_status=sensor_status,
                warmup_complete=warmup_complete,
            )
        except SDKTransportOperationError:
            raise
        except Exception as exc:
            if isinstance(exc, IncompleteTouchSensorMask):
                self._touch_incomplete_mask_bits = exc.missing_bits
            return TactileSample(
                generation,
                session_id,
                seq,
                frame,
                deadline,
                side=self.config.side,
                sample_monotonic_ns=now_ns(),
                hardware_type=self.config.expected_hardware_type,
                modality=modality,
                values=(),
                valid=False,
                error=f"{type(exc).__name__}: {exc}",
            )

    def fault_for(
        self,
        request: WorkerRequest | None,
        *,
        code: str,
        detail: str,
        fatal: bool,
    ) -> Fault:
        context = _STARTUP if request is None else _request_context(request)
        return Fault(
            *context,
            side=self.config.side,
            fault_monotonic_ns=self.clock_ns(),
            code=code,
            detail=detail,
            fatal=fatal,
        )

    def transport_status(
        self,
        state: str,
        operation: str,
        *,
        detail: str = "",
        attempt: int = 0,
    ) -> TransportStatus:
        trace = self._bind_trace()
        if trace is not None:
            trace.emit("transport", state=state, operation=operation,
                       detail=detail[:512], attempt=attempt, context=trace.context())
        return TransportStatus(
            *self.last_context,
            side=self.config.side,
            status_monotonic_ns=self.clock_ns(),
            state=state,
            operation=operation,
            detail=detail,
            attempt=attempt,
        )

    def unavailable_tactile(self, modality: str, error: str) -> TactileSample:
        generation, session_id, seq, frame, deadline = self.last_context
        return TactileSample(
            generation,
            session_id,
            seq,
            frame,
            deadline,
            side=self.config.side,
            sample_monotonic_ns=self.clock_ns(),
            hardware_type=self.config.expected_hardware_type,
            modality=modality,
            values=(),
            valid=False,
            error=error,
        )

    async def shutdown(self) -> Tuple[WorkerEvent, ...]:
        self._bind_trace()
        if self._closed:
            return ()
        self._closed = True
        self.closing = True
        events = [
            event
            for event in await self._stop_motion(None, reason="worker_shutdown")
            if not (
                isinstance(event, Fault)
                and event.code == "stop_timeout"
            )
        ]
        try:
            await _bounded_sdk_call(
                "close",
                self.hand.close(),
                SDK_CLOSE_TIMEOUT_SECONDS,
            )
        except SDKOperationTimeout:
            # Shutdown timeout means this transport is unavailable, not that a
            # confirmed motor hardware fault occurred. The process can exit.
            pass
        except BaseException as exc:
            events.append(
                self.fault_for(
                    None,
                    code="close_failed",
                    detail=f"{type(exc).__name__}: {exc}",
                    fatal=True,
                )
            )
        return tuple(events)


def put_latest(
    target_queue: Any,
    item: MoveRequest,
    *,
    max_wait_ms: int = 10,
) -> int:
    """Put one motion request, evicting queued motion frames if necessary.

    This helper is intentionally typed for :class:`MoveRequest`; stop/close
    requests belong on the separate control queue and must never be evicted.
    Returns the number of discarded motion frames.
    """
    if not isinstance(item, MoveRequest):
        raise TypeError("put_latest accepts MoveRequest only")
    _exact_int(max_wait_ms, "max_wait_ms", 1)
    discarded = 0
    deadline_ns = time.monotonic_ns() + max_wait_ms * 1_000_000
    while True:
        try:
            target_queue.put_nowait(item)
            return discarded
        except queue.Full:
            try:
                target_queue.get_nowait()
                discarded += 1
            except queue.Empty:
                # multiprocessing.Queue can report Full briefly while its feeder
                # transfers an item.  This path must remain bounded: an unhealthy
                # feeder may otherwise hang the parent control watchdog forever.
                if time.monotonic_ns() >= deadline_ns:
                    raise PhysicalHandWorkerError(
                        "motion queue stayed full while no queued frame could be evicted"
                    )
                time.sleep(0.001)


def _drain_latest(target_queue: Any) -> MoveRequest | None:
    latest = None
    while True:
        try:
            value = target_queue.get_nowait()
        except queue.Empty:
            return latest
        if not isinstance(value, MoveRequest):
            raise PhysicalHandWorkerError("motion queue contained a non-MoveRequest")
        latest = value


def _drain_controls(
    target_queue: Any,
) -> Iterator[Union[CancelRequest, CloseRequest]]:
    """Consume FIFO controls only as their caller handles each item.

    A stop failure can leave the loop for recovery. Its unconsumed Cancel or
    Close tail must stay in this queue for the existing recovery drain.
    """
    while True:
        try:
            value = target_queue.get_nowait()
        except queue.Empty:
            return
        if not isinstance(value, (CancelRequest, CloseRequest)):
            raise PhysicalHandWorkerError("control queue contained a motion request")
        yield value


def _tactile_schedule(config: HandEndpointConfig) -> Tuple[Tuple[str, int], ...]:
    interval = config.tactile_interval_ms
    if config.tactile_kind == "none":
        return ()
    if config.tactile_kind == "touch":
        return (("touch", interval),)
    if config.tactile_kind == "pressure":
        return (
            ("pressure_summary", interval),
            ("pressure_detail", config.tactile_detail_interval_ms),
        )
    if config.tactile_kind == "array":
        return (("array_pressure", interval),)
    raise PhysicalHandWorkerError(f"unsupported tactile kind {config.tactile_kind!r}")


def _continued_core(
    previous: HandWorkerCore,
    connected: ConnectedHand,
) -> HandWorkerCore:
    """Bind a verified replacement transport without losing command context."""
    current = HandWorkerCore(
        previous.config,
        connected.hand,
        connected.identity,
        clock_ns=previous.clock_ns,
    )
    current.active_generation = previous.active_generation
    current.active_session_id = previous.active_session_id
    # The final write on the discarded transport may have timed out without an
    # Applied acknowledgement. Let the parent resend its still-pending latest
    # sequence after the replacement transport reports a fresh measurement.
    current.last_started_seq = -1
    current.last_context = previous.last_context
    current.cancelled = previous.cancelled
    current._cancel_request = previous._cancel_request
    # Closing is handled before a reconnect is attempted.  A replacement is
    # therefore always a live transport, never a way to undo a close request.
    current.closing = False
    current._pressure_data_type = previous._pressure_data_type
    # Closing and reopening the host serial transport does not power-cycle the
    # hand. Preserve the already-verified sensor setup so recovery does not
    # insert a one-second tactile setup sleep into active following.
    current._touch_sensors_enabled = previous._touch_sensors_enabled
    current._touch_reset_attempted = previous._touch_reset_attempted
    current._touch_incomplete_mask_bits = previous._touch_incomplete_mask_bits
    return current


async def _close_for_transport_recovery(core: HandWorkerCore) -> str:
    """Best-effort stop and fully close one suspect SDK transport."""
    errors = []
    if core._motion_may_be_active:
        try:
            await _bounded_sdk_call(
                "recovery_stop",
                core.hand.stop(),
                SDK_STOP_TIMEOUT_SECONDS,
            )
        except BaseException as exc:
            errors.append(f"stop:{type(exc).__name__}:{exc}")
    core._motion_may_be_active = False
    close_error = None
    try:
        await _bounded_sdk_call(
            "recovery_close",
            core.hand.close(),
            SDK_CLOSE_TIMEOUT_SECONDS,
        )
    except BaseException as exc:
        errors.append(f"close:{type(exc).__name__}:{exc}")
        close_error = exc
    # Retire this client's lifecycle even when close failed: the process must
    # then exit, so its parent can confirm death before opening a new owner.
    # Finally/shutdown must not issue more requests on the suspect client.
    core._closed = True
    core.faulted = True
    if close_error is not None:
        raise SDKTransportCloseUnconfirmed(
            f"transport_close_unconfirmed:{';'.join(errors)}"
        ) from close_error
    return ";".join(errors)


async def _spawned_worker_loop(
    config: HandEndpointConfig,
    motion_queue: Any,
    control_queue: Any,
    result_queue: Any,
) -> None:
    result_queue.put(TransportStatus(
        *_STARTUP, side=config.side, status_monotonic_ns=time.monotonic_ns(),
        state="busy", operation="connect",
    ))
    try:
        connected = await connect_verified_hand(config)
    except BaseException as exc:
        result_queue.put(
            Fault(
                *_STARTUP,
                side=config.side,
                fault_monotonic_ns=time.monotonic_ns(),
                code="connect_or_identity_failed",
                detail=f"{type(exc).__name__}: {exc}",
                fatal=True,
            )
        )
        return

    core = HandWorkerCore(config, connected.hand, connected.identity)
    result_queue.put(core.transport_status("busy", "startup_setup"))
    deferred_move: MoveRequest | None = None
    next_measurement_ns = 0
    tactile_schedule = _tactile_schedule(config)
    tactile_acquisition_enabled = bool(tactile_schedule)
    next_tactile_ns = {modality: 0 for modality, _ in tactile_schedule}
    tactile_failure_count = 0
    tactile_pending_motor_check = False

    def fatal_detail(events: Tuple[WorkerEvent, ...]) -> str:
        return ";".join(
            f"{event.code}:{event.detail}"
            for event in events
            if isinstance(event, Fault) and event.fatal
        )

    def emit_nonfatal(events: Tuple[WorkerEvent, ...]) -> None:
        for event in events:
            if not isinstance(event, Fault) or not event.fatal:
                result_queue.put(event)

    def schedule_tactile_retry(sample: TactileSample) -> None:
        """Publish one gap and retry tactile later without blocking motors."""

        nonlocal tactile_failure_count, tactile_pending_motor_check
        nonlocal next_measurement_ns
        result_queue.put(sample)
        tactile_failure_count += 1
        cooldown_seconds = TACTILE_RECOVERY_COOLDOWN_SECONDS[
            min(
                tactile_failure_count - 1,
                len(TACTILE_RECOVERY_COOLDOWN_SECONDS) - 1,
            )
        ]
        retry_ns = (
            time.monotonic_ns() + int(cooldown_seconds * 1_000_000_000)
        )
        for modality in next_tactile_ns:
            next_tactile_ns[modality] = retry_ns

        # A cancelled or invalid sensor transaction may have left the shared
        # serial transport unhealthy.  Give motor feedback the next SDK slot;
        # a failed measurement enters the existing transport recovery path.
        # Once that measurement succeeds, motor commands continue throughout
        # the tactile-only backoff.
        tactile_pending_motor_check = True
        next_measurement_ns = 0

    async def drain_while_write_returns() -> None:
        nonlocal deferred_move
        for control in _drain_controls(control_queue):
            events = await core.handle(control)
            emit_nonfatal(events)
        latest = _drain_latest(motion_queue)
        if latest is not None:
            core.observe_superseding_move(latest)
            deferred_move = latest

    async def drain_recovery_inputs() -> bool:
        """Keep close/cancel responsive and discard pre-READY motion."""
        nonlocal deferred_move
        # The parent retires its in-flight correlation ledger when it observes
        # RECOVERING.  Carrying any request across the reconnect would therefore
        # produce an orphan Applied/MoveDropped event and abort the parent.
        deferred_move = None
        for control in _drain_controls(control_queue):
            events = await core.handle(control)
            emit_nonfatal(events)
        _drain_latest(motion_queue)
        return core.closing

    async def recovery_pause(seconds: float) -> bool:
        deadline_ns = time.monotonic_ns() + int(seconds * 1_000_000_000)
        while time.monotonic_ns() < deadline_ns:
            if await drain_recovery_inputs():
                return False
            remaining = (deadline_ns - time.monotonic_ns()) / 1_000_000_000
            await asyncio.sleep(max(0.0, min(0.050, remaining)))
        return not core.closing

    async def recover_transport(
        operation: str,
        detail: str,
        *,
        tactile_gap_already_emitted: bool = False,
    ) -> bool:
        """Reopen, re-identify, stop, and prove fresh feedback before resume."""
        nonlocal core, deferred_move, next_measurement_ns
        nonlocal tactile_pending_motor_check
        # RECOVERING is a correlation boundary.  The parent clears in-flight
        # requests and will resend its current target only after READY.
        tactile_pending_motor_check = False
        deferred_move = None
        _drain_latest(motion_queue)
        result_queue.put(
            core.transport_status(
                "recovering",
                operation,
                detail=detail,
            )
        )
        if not tactile_gap_already_emitted:
            for modality, _interval_ms in tactile_schedule:
                result_queue.put(
                    core.unavailable_tactile(
                        modality,
                        f"transport_recovering:{operation}:{detail}",
                    )
                )

        try:
            close_detail = await _close_for_transport_recovery(core)
        except SDKTransportCloseUnconfirmed as exc:
            result_queue.put(core.transport_status(
                "recovering", "transport_close_unconfirmed",
                detail=f"{detail};{exc}",
            ))
            return False
        if close_detail:
            result_queue.put(
                core.transport_status(
                    "recovering",
                    operation,
                    detail=f"{detail};{close_detail}",
                )
            )

        attempt = 0
        while not core.closing:
            if await drain_recovery_inputs():
                return False
            attempt += 1
            candidate: HandWorkerCore | None = None
            try:
                result_queue.put(core.transport_status("recovering", "connect", attempt=attempt))
                replacement = await connect_verified_hand(config)
                candidate = _continued_core(core, replacement)
                result_queue.put(candidate.transport_status("recovering", "verify_feedback"))

                # A write may have reached the device even though its SDK
                # acknowledgement timed out.  Zero-speed all motors on the new
                # verified transport before accepting any new glove target.
                await _bounded_sdk_call(
                    "reconnect_stop",
                    candidate.hand.stop(),
                    SDK_STOP_TIMEOUT_SECONDS,
                )
                candidate._motion_may_be_active = False
                cancelled_ns = candidate.clock_ns()

                measurements = []
                for index in range(RECOVERY_FRESH_MEASUREMENTS):
                    measurements.append(await candidate.measure())
                    if index + 1 < RECOVERY_FRESH_MEASUREMENTS:
                        await asyncio.sleep(RECOVERY_MEASUREMENT_INTERVAL_SECONDS)

                # A close/cancel can arrive while identity and feedback are
                # being checked. Apply it to the candidate before READY.
                for control in _drain_controls(control_queue):
                    events = await candidate.handle(control)
                    if fatal_detail(events):
                        raise PhysicalHandWorkerError(fatal_detail(events))
                    emit_nonfatal(events)
                if candidate.closing:
                    await candidate.shutdown()
                    core = candidate
                    return False

                # Drop every request that arrived before reconnect READY.  The
                # parent still owns the latest desired target and will issue a
                # newly correlated request after observing READY.
                deferred_move = None
                _drain_latest(motion_queue)

                core = candidate
                if core._cancel_request is not None:
                    # A Cancel that failed on the old transport was actually
                    # executed by reconnect_stop. Keep its original envelope;
                    # unrelated close/shutdown recovery cannot acknowledge it.
                    result_queue.put(
                        Cancelled(
                            *_request_context(core._cancel_request),
                            side=config.side,
                            cancelled_monotonic_ns=cancelled_ns,
                        )
                    )
                    core._cancel_request = None
                for measurement in measurements:
                    result_queue.put(measurement)
                result_queue.put(
                    core.transport_status(
                        "ready",
                        "reconnect",
                        detail=f"recovered_from:{operation}",
                        attempt=attempt,
                    )
                )
                next_measurement_ns = 0
                cooldown_ns = int(
                    TACTILE_RECOVERY_COOLDOWN_SECONDS[
                        min(
                            max(tactile_failure_count - 1, 0),
                            len(TACTILE_RECOVERY_COOLDOWN_SECONDS) - 1,
                        )
                    ]
                    * 1_000_000_000
                )
                for modality in next_tactile_ns:
                    next_tactile_ns[modality] = (
                        time.monotonic_ns() + cooldown_ns
                    )
                return True
            except BaseException as exc:
                close_error = None
                if candidate is not None:
                    try:
                        await _bounded_sdk_call(
                            "reconnect_cleanup_close",
                            candidate.hand.close(),
                            SDK_CLOSE_TIMEOUT_SECONDS,
                        )
                    except BaseException as cleanup_error:
                        close_error = cleanup_error
                if close_error is not None or isinstance(exc, SDKTransportCloseUnconfirmed):
                    # No in-process retry after any unconfirmed cleanup. The
                    # parent already replaces only a confirmed-dead owner.
                    result_queue.put(core.transport_status(
                        "recovering", "transport_close_unconfirmed",
                        detail=f"{type(exc).__name__}:{exc};"
                        f"close:{type(close_error).__name__}:{close_error}",
                        attempt=attempt,
                    ))
                    return False
                result_queue.put(
                    core.transport_status(
                        "recovering",
                        "reconnect",
                        detail=f"{type(exc).__name__}: {exc}",
                        attempt=attempt,
                    )
                )
                for modality, _interval_ms in tactile_schedule:
                    result_queue.put(
                        core.unavailable_tactile(
                            modality,
                            f"transport_reconnect_attempt_{attempt}_failed:"
                            f"{type(exc).__name__}:{exc}",
                        )
                    )
                backoff = RECOVERY_BACKOFF_SECONDS[
                    min(attempt - 1, len(RECOVERY_BACKOFF_SECONDS) - 1)
                ]
                if not await recovery_pause(backoff):
                    return False
        return False

    try:
        # Finish optional touch setup before READY. Transport failures retire
        # the shared client before even the next startup or motor transaction;
        # ordinary sensor/data errors keep their existing bounded retry.
        if tactile_acquisition_enabled and config.tactile_kind == "touch":
            startup_tactile = None
            for attempt in range(TOUCH_TACTILE_STARTUP_ATTEMPTS):
                transport_error = ""
                try:
                    startup_tactile = await asyncio.wait_for(
                        traced_call("tactile_startup:touch", core.tactile("touch", allow_setup_recovery=True)),
                        timeout=TOUCH_TACTILE_STARTUP_TIMEOUT_SECONDS,
                    )
                except (SDKTransportOperationError, asyncio.TimeoutError) as exc:
                    transport_error = (
                        "tactile_startup_timeout"
                        if isinstance(exc, asyncio.TimeoutError)
                        else f"{type(exc).__name__}: {exc}"
                    )
                    startup_tactile = core.unavailable_tactile("touch", transport_error)
                result_queue.put(startup_tactile)
                if transport_error:
                    if not await recover_transport(
                        "tactile:startup", transport_error, tactile_gap_already_emitted=True,
                    ):
                        return
                if startup_tactile.valid:
                    break
                if attempt + 1 < TOUCH_TACTILE_STARTUP_ATTEMPTS:
                    await asyncio.sleep(TACTILE_RECOVERY_COOLDOWN_SECONDS[0])
            if not startup_tactile.valid:
                tactile_acquisition_enabled = False
                result_queue.put(core.unavailable_tactile(
                    "touch", TACTILE_ACQUISITION_DISABLED_ERROR,
                ))
            else:
                tactile_pending_motor_check = True
                next_tactile_ns["touch"] = (
                    time.monotonic_ns() + config.tactile_interval_ms * 1_000_000
                )
        # Recovery measurements may precede the touch retry cooldown/setup.
        # Publish a new motor sample immediately before initial READY so the
        # real parent never admits readiness using that older cached sample.
        result_queue.put(core.transport_status("busy", "measurement"))
        try:
            result_queue.put(await core.measure())
        except BaseException as exc:
            if not await recover_transport("measurement", f"{type(exc).__name__}: {exc}"):
                return
        result_queue.put(core.transport_status("ready", "measurement"))
        tactile_pending_motor_check = False
        next_measurement_ns = time.monotonic_ns() + config.measurement_interval_ms * 1_000_000
        result_queue.put(core.ready())

        while not core.closing:
            recovery_reason = ""
            for control in _drain_controls(control_queue):
                events = await core.handle(control)
                detail = fatal_detail(events)
                emit_nonfatal(events)
                if detail:
                    recovery_reason = f"control:{detail}"
                    break
            if core.closing:
                break
            if recovery_reason:
                if not await recover_transport("control", recovery_reason):
                    break
                continue

            request = None
            if not tactile_pending_motor_check:
                request = deferred_move
                deferred_move = None
                if request is None:
                    request = _drain_latest(motion_queue)
            if request is not None:
                result_queue.put(core.transport_status("busy", "move"))
                events = await core.handle(
                    request,
                    before_applied=drain_while_write_returns,
                )
                detail = fatal_detail(events)
                emit_nonfatal(events)
                if core.closing:
                    break
                if detail:
                    if not await recover_transport("move", detail):
                        break
                    continue
                # Keep the side BUSY until the immediate post-write motor read
                # below succeeds.  Publishing READY on the write ACK alone
                # would create a brief stale-feedback window.
                next_measurement_ns = 0

            now_ns = time.monotonic_ns()
            if now_ns >= next_measurement_ns:
                result_queue.put(core.transport_status("busy", "measurement"))
                try:
                    result_queue.put(await core.measure())
                except BaseException as exc:
                    detail = f"{type(exc).__name__}: {exc}"
                    if not await recover_transport("measurement", detail):
                        break
                    continue
                tactile_pending_motor_check = False
                result_queue.put(core.transport_status("ready", "measurement"))
                next_measurement_ns = (
                    time.monotonic_ns()
                    + config.measurement_interval_ms * 1_000_000
                )

            # Tactile work is deliberately below control, motion, and motor
            # measurement.  Re-check both parent queues immediately before a
            # tactile bus transaction so a queued move never waits behind a
            # merely scheduled sensor poll.
            if (
                not core.closing
                and tactile_acquisition_enabled
                and not tactile_pending_motor_check
            ):
                for control in _drain_controls(control_queue):
                    events = await core.handle(control)
                    detail = fatal_detail(events)
                    emit_nonfatal(events)
                    if detail:
                        recovery_reason = f"control:{detail}"
                        break
                if core.closing:
                    break
                if recovery_reason:
                    if not await recover_transport("control", recovery_reason):
                        break
                    continue
                latest = _drain_latest(motion_queue)
                if latest is not None:
                    core.observe_superseding_move(latest)
                    deferred_move = latest
                else:
                    now_ns = time.monotonic_ns()
                    due = next(
                        (
                            (modality, interval_ms)
                            for modality, interval_ms in tactile_schedule
                            if now_ns >= next_tactile_ns[modality]
                        ),
                        None,
                    )
                    if due is not None:
                        modality, interval_ms = due
                        result_queue.put(
                            core.transport_status("busy", f"tactile:{modality}")
                        )
                        try:
                            sample = await asyncio.wait_for(
                                traced_call(f"tactile:{modality}", core.tactile(modality)),
                                timeout=TACTILE_TRANSACTION_TIMEOUT_SECONDS,
                            )
                        except (SDKTransportOperationError, asyncio.TimeoutError) as exc:
                            error = (
                                "tactile_transaction_timeout"
                                if isinstance(exc, asyncio.TimeoutError)
                                else f"{type(exc).__name__}: {exc}"
                            )
                            sample = core.unavailable_tactile(
                                modality,
                                error,
                            )
                            result_queue.put(sample)
                            if not await recover_transport(
                                f"tactile:{modality}", error,
                                tactile_gap_already_emitted=True,
                            ):
                                break
                            continue
                        if not sample.valid:
                            schedule_tactile_retry(sample)
                            continue
                        result_queue.put(sample)
                        tactile_failure_count = 0
                        # Give motor feedback the next SDK slot after every
                        # tactile transaction. Until it succeeds the side
                        # remains BUSY and no new motion is dispatched.
                        tactile_pending_motor_check = True
                        next_measurement_ns = 0
                        delay_ns = interval_ms * 1_000_000
                        next_tactile_ns[modality] = (
                            time.monotonic_ns() + delay_ns
                        )
                        continue
            await asyncio.sleep(config.queue_poll_interval_ms / 1000.0)
    except BaseException as exc:
        result_queue.put(
            core.fault_for(
                None,
                code="worker_loop_failed",
                detail=f"{type(exc).__name__}: {exc}",
                fatal=True,
            )
        )
    finally:
        for event in await core.shutdown():
            result_queue.put(event)


def hand_worker_process_main(
    config: HandEndpointConfig,
    motion_queue: Any,
    control_queue: Any,
    result_queue: Any,
    diagnostic_queue: Any = None,
) -> None:
    """Top-level pickleable child entrypoint used by ``spawn``."""
    trace = None
    if diagnostic_queue is not None:
        # A failed/stalled writer must not strand a serial owner at process exit.
        diagnostic_queue.cancel_join_thread()
        trace = SDKTrace(diagnostic_queue, side=config.side, port=config.port,
                         slave_id=config.slave_id)
        trace.emit("worker_start")
    with trace_scope(trace):
        try:
            asyncio.run(_spawned_worker_loop(config, motion_queue, control_queue, result_queue))
        finally:
            if trace is not None:
                trace.emit("worker_end")


@dataclass(slots=True)
class SpawnedHandWorker:
    config: HandEndpointConfig
    process: Any
    motion_queue: Any
    control_queue: Any
    result_queue: Any

    def submit_move(self, request: MoveRequest) -> int:
        return put_latest(self.motion_queue, request)

    def submit_control(self, request: Union[CancelRequest, CloseRequest]) -> None:
        if not isinstance(request, (CancelRequest, CloseRequest)):
            raise TypeError("submit_control requires CancelRequest or CloseRequest")
        # Parent watchdogs must never wait behind a multiprocessing feeder.
        # This queue is lossless/unbounded; feeder failure is surfaced to the
        # parent as an exception and causes a fail-closed session stop.
        self.control_queue.put_nowait(request)


def spawn_hand_worker(
    config: HandEndpointConfig,
    *,
    context: BaseContext | None = None,
    diagnostic_queue: Any = None,
) -> SpawnedHandWorker:
    """Start one serial-owner process using the multiprocessing spawn method."""
    ctx = context or multiprocessing.get_context("spawn")
    if ctx.get_start_method() != "spawn":
        raise ValueError("physical hand workers require multiprocessing spawn")
    motion_queue = ctx.Queue(maxsize=1)
    control_queue = ctx.Queue()
    result_queue = ctx.Queue()
    process = ctx.Process(
        target=hand_worker_process_main,
        args=(config, motion_queue, control_queue, result_queue, diagnostic_queue),
        name=f"revo2-{config.side}-serial-worker",
        daemon=False,
    )
    process.start()
    return SpawnedHandWorker(
        config=config,
        process=process,
        motion_queue=motion_queue,
        control_queue=control_queue,
        result_queue=result_queue,
    )


__all__ = [
    "Applied",
    "CancelRequest",
    "Cancelled",
    "CloseRequest",
    "ConnectedHand",
    "Fault",
    "HandEndpointConfig",
    "HandWorkerCore",
    "Measurement",
    "MoveDropped",
    "MoveRequest",
    "PhysicalHandWorkerError",
    "Ready",
    "SpawnedHandWorker",
    "TACTILE_ACQUISITION_DISABLED_ERROR",
    "TactileSample",
    "TransportStatus",
    "WorkerEvent",
    "WorkerRequest",
    "connect_verified_hand",
    "hand_worker_process_main",
    "put_latest",
    "spawn_hand_worker",
]
