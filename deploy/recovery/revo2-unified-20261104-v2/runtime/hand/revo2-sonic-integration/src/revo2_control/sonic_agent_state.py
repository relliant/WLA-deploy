"""Canonical dual-Revo2 command state shared by simulation and hardware agents.

The class in this module is deliberately free of ZMQ, serial, SDK and asyncio
imports.  It validates the public ``revo2.command.v2`` contract, owns the
ARM/ENABLE/lease/session state machine, and emits ``revo2.feedback.v2`` only
from explicitly acknowledged writes and measured motor state.

No timeout or STOP transition fabricates an all-zero target.  A physical agent
must cancel queued writes and stop writing the bus; the actual hold/disable
policy remains a hardware-level decision and is never approximated here by
``open_hand()``.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Mapping, Sequence, Tuple
import uuid

from .sonic_contract import (
    CANONICAL_SIDE_ORDER,
    COMMAND_SCHEMA,
    COMMAND_SCHEMA_V3,
    FEEDBACK_SCHEMA,
    FEEDBACK_SCHEMA_V3,
    CommandPacket,
    CommandPacketLike,
    CommandSequenceGuard,
    ContractError,
    canonical_actuated_sides,
    command_actuated_sides,
    command_hand,
    normalized_to_raw,
    normalized_vector,
    raw_to_normalized,
    raw_vector,
    validate_command,
    validate_feedback,
)


SIDES = CANONICAL_SIDE_ORDER
CHANNELS_PER_SIDE = 6
ZERO_NORMALIZED = (0.0,) * CHANNELS_PER_SIDE
ZERO_RAW = (0,) * CHANNELS_PER_SIDE
_PENDING_HISTORY_LIMIT = 256


class DualHandAgentStateError(RuntimeError):
    """The dual-hand state machine cannot safely continue."""


def _nonnegative_int(value: Any, path: str) -> int:
    if type(value) is not int or value < 0:
        raise DualHandAgentStateError(
            f"{path} must be a non-negative built-in int"
        )
    return value


def _int6(value: Sequence[Any], path: str) -> Tuple[int, ...]:
    if type(value) not in (list, tuple) or len(value) != CHANNELS_PER_SIDE:
        raise DualHandAgentStateError(f"{path} must contain exactly 6 values")
    out = []
    for index, component in enumerate(value):
        if type(component) is not int:
            raise DualHandAgentStateError(
                f"{path}[{index}] must be a built-in int"
            )
        out.append(component)
    return tuple(out)


@dataclass(frozen=True)
class MotorMeasurement:
    """One validated hardware motor snapshot in the agent clock domain."""

    position_raw: Tuple[int, ...]
    speed_raw: Tuple[int, ...]
    current_raw: Tuple[int, ...]
    motor_state: Tuple[int, ...]
    measured_agent_monotonic_ns: int
    valid: bool = True
    fault: str = ""

    @classmethod
    def build(
        cls,
        *,
        position_raw: Sequence[Any],
        speed_raw: Sequence[Any],
        current_raw: Sequence[Any],
        motor_state: Sequence[Any],
        measured_agent_monotonic_ns: int,
        valid: bool = True,
        fault: str = "",
    ) -> "MotorMeasurement":
        if type(valid) is not bool:
            raise DualHandAgentStateError("measurement.valid must be bool")
        if type(fault) is not str:
            raise DualHandAgentStateError("measurement.fault must be str")
        return cls(
            position_raw=tuple(raw_vector(position_raw, "measurement.position_raw")),
            speed_raw=_int6(speed_raw, "measurement.speed_raw"),
            current_raw=_int6(current_raw, "measurement.current_raw"),
            motor_state=_int6(motor_state, "measurement.motor_state"),
            measured_agent_monotonic_ns=_nonnegative_int(
                measured_agent_monotonic_ns,
                "measurement.measured_agent_monotonic_ns",
            ),
            valid=valid,
            fault=fault,
        )

    @classmethod
    def unavailable(cls, now_ns: int, fault: str = "no_measurement") -> "MotorMeasurement":
        return cls.build(
            position_raw=ZERO_RAW,
            speed_raw=ZERO_RAW,
            current_raw=ZERO_RAW,
            motor_state=ZERO_RAW,
            measured_agent_monotonic_ns=now_ns,
            valid=False,
            fault=fault,
        )


@dataclass(frozen=True)
class ApplyPlan:
    """Latest safe targets in canonical left6+right6 order."""

    normalized: Tuple[float, ...]
    apply_left: bool
    apply_right: bool
    left_seq: int
    right_seq: int
    left_control_frame_index: int
    right_control_frame_index: int
    left_deadline_ns: int
    right_deadline_ns: int
    session_id: str


@dataclass
class _PendingTarget:
    control_frame_index: int
    normalized: Tuple[float, ...]
    received_ns: int
    deadline_ns: int


@dataclass
class _SideState:
    requested: Tuple[float, ...] = ZERO_NORMALIZED
    applied: Tuple[float, ...] = ZERO_NORMALIZED
    applied_raw: Tuple[int, ...] = ZERO_RAW
    clipped_mask: Tuple[bool, ...] = (False,) * CHANNELS_PER_SIDE
    source_frame_index: int = 0
    last_received_seq: int = -1
    last_applied_seq: int = -1
    last_applied_control_frame_index: int = -1
    received_ns: int = 0
    applied_ns: int = 0
    last_valid_source_ns: int = 0
    pending_seq: int = -1
    source_valid: bool = False
    reject_reason: str = "no_source_frame"
    ready: bool = True
    hardware_fault: str = ""
    transport_state: str = "ready"
    transport_reason: str = ""
    cancel_pending: bool = False
    measurement: MotorMeasurement | None = None
    pending: Dict[int, _PendingTarget] = field(default_factory=dict)

    def reset_for_session(self) -> None:
        self.requested = self.applied
        self.source_valid = False
        self.pending_seq = -1
        self.pending.clear()
        self.last_applied_seq = -1
        self.last_applied_control_frame_index = -1
        self.applied_ns = 0
        self.reject_reason = "session_changed"

    def clear_pending(self) -> None:
        self.pending_seq = -1
        self.pending.clear()


@dataclass
class DualHandAgentState:
    """Fail-closed command state for a simulator or two physical hands.

    ``require_ready=False`` preserves the simulator behavior.  A physical
    runtime must use ``require_ready=True`` and mark each side ready only after
    explicit port identity checks and a valid read-only motor snapshot.
    """

    agent_boot_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    require_ready: bool = False
    actuation_permitted: bool = True
    measurement_max_age_ms: int = 100
    expected_command_lease_ms: int | None = None
    actuated_sides: Sequence[str] = SIDES
    command_schema: str = COMMAND_SCHEMA

    def __post_init__(self) -> None:
        if type(self.require_ready) is not bool:
            raise ValueError("require_ready must be bool")
        if type(self.actuation_permitted) is not bool:
            raise ValueError("actuation_permitted must be bool")
        if type(self.measurement_max_age_ms) is not int or self.measurement_max_age_ms < 1:
            raise ValueError("measurement_max_age_ms must be a positive built-in int")
        if self.expected_command_lease_ms is not None and (
            type(self.expected_command_lease_ms) is not int
            or self.expected_command_lease_ms < 1
        ):
            raise ValueError("expected_command_lease_ms must be None or a positive int")
        try:
            self.actuated_sides = canonical_actuated_sides(
                self.actuated_sides, "actuated_sides"
            )
        except ContractError as exc:
            raise ValueError(str(exc)) from exc
        if self.command_schema not in (COMMAND_SCHEMA, COMMAND_SCHEMA_V3):
            raise ValueError("command_schema must be revo2.command.v2 or v3")
        if (
            self.command_schema == COMMAND_SCHEMA
            and tuple(self.actuated_sides) != SIDES
        ):
            raise ValueError("revo2.command.v2 requires both actuated sides")
        self.guard = CommandSequenceGuard()
        self.session_id = "none"
        self.accepted_mode = "disarm"
        self.last_mode_seq = -1
        self.mode_reject_reason = ""
        self.last_packet_ns = 0
        self.lease_ms = 1
        default_ready = not self.require_ready
        self.left = _SideState(ready=default_ready)
        self.right = _SideState(ready=default_ready)
        self.feedback_seq = 0
        self.last_transport_reject = ""
        self.cancel_generation = 0

    def _is_actuated(self, side: str) -> bool:
        return side in self.actuated_sides

    def _side(self, side: str) -> _SideState:
        if side == "left":
            return self.left
        if side == "right":
            return self.right
        raise DualHandAgentStateError(f"invalid side {side!r}")

    def set_side_ready(self, side_name: str, ready: bool, *, fault: str = "") -> None:
        if not self._is_actuated(side_name):
            raise DualHandAgentStateError(
                f"cannot set readiness for inactive side {side_name!r}"
            )
        side = self._side(side_name)
        if type(ready) is not bool or type(fault) is not str:
            raise DualHandAgentStateError("side readiness requires bool ready and str fault")
        side.ready = ready
        side.hardware_fault = fault
        if not ready:
            side.clear_pending()
            side.source_valid = False
            side.reject_reason = fault or "hardware_unavailable"
            self.cancel_generation += 1

    def set_measurement(self, side_name: str, measurement: MotorMeasurement) -> None:
        if not isinstance(measurement, MotorMeasurement):
            raise DualHandAgentStateError("measurement must be MotorMeasurement")
        if not self._is_actuated(side_name):
            raise DualHandAgentStateError(
                f"cannot set a measurement for inactive side {side_name!r}"
            )
        self._side(side_name).measurement = measurement

    def note_side_fault(self, side_name: str, reason: str) -> None:
        if type(reason) is not str or not reason:
            raise DualHandAgentStateError("side fault reason must be a non-empty str")
        self.set_side_ready(side_name, False, fault=reason)

    def clear_side_fault(self, side_name: str) -> None:
        if not self._is_actuated(side_name):
            raise DualHandAgentStateError(
                f"cannot clear a fault for inactive side {side_name!r}"
            )
        side = self._side(side_name)
        side.hardware_fault = ""

    def set_transport_state(
        self,
        side_name: str,
        state: str,
        *,
        reason: str = "",
    ) -> None:
        """Track a recoverable SDK transaction without disarming the session."""
        if not self._is_actuated(side_name):
            raise DualHandAgentStateError(
                f"cannot set transport state for inactive side {side_name!r}"
            )
        if state not in ("ready", "busy", "recovering"):
            raise DualHandAgentStateError(
                "transport state must be ready, busy, or recovering"
            )
        if type(reason) is not str:
            raise DualHandAgentStateError("transport reason must be str")
        side = self._side(side_name)
        side.transport_state = state
        side.transport_reason = reason if state != "ready" else ""

    def _hardware_ready(self, now_ns: int) -> bool:
        return all(
            side.ready
            and not side.hardware_fault
            and side.transport_state == "ready"
            and side.measurement is not None
            and side.measurement.valid
            and self._measurement_fresh(side.measurement, now_ns)
            for side in (self._side(name) for name in self.actuated_sides)
        )

    def _hardware_available_for_active_session(self, now_ns: int) -> bool:
        """Allow an already-enabled session to retain targets during recovery."""
        for side_name in self.actuated_sides:
            side = self._side(side_name)
            if not side.ready or side.hardware_fault:
                return False
            if side.transport_state in ("busy", "recovering"):
                continue
            if (
                side.measurement is None
                or not side.measurement.valid
                or not self._measurement_fresh(side.measurement, now_ns)
            ):
                return False
        return True

    def _accept_mode(self, packet: CommandPacket, received_ns: int) -> bool:
        mode = packet.mode
        self.mode_reject_reason = ""
        if mode in ("disarm", "hold", "stop", "arm"):
            self.accepted_mode = mode
            self.left.clear_pending()
            self.right.clear_pending()
            self.cancel_generation += 1
            return True
        if mode == "enable":
            if not self.actuation_permitted:
                self.mode_reject_reason = "actuation_not_permitted"
                return False
            if self.require_ready and not self._hardware_ready(received_ns):
                continuing_recovery = (
                    self.accepted_mode == "enable"
                    and self._hardware_available_for_active_session(received_ns)
                )
                if not continuing_recovery:
                    self.mode_reject_reason = "hands_not_ready"
                    return False
            self.accepted_mode = "enable"
            return True
        self.mode_reject_reason = f"unsupported_mode_{mode}"
        return False

    def ingest(
        self, value: Mapping[str, Any], received_monotonic_ns: int
    ) -> CommandPacketLike:
        received_ns = _nonnegative_int(received_monotonic_ns, "received_monotonic_ns")
        # Check production-local ownership and lease policy before the sequence
        # guard mutates.  A rejected packet must never retire a session, advance
        # seq, or refresh the local command lease.
        checked = validate_command(value)
        if checked.schema != self.command_schema:
            raise ContractError(
                f"command.schema must match pinned {self.command_schema!r}"
            )
        if command_actuated_sides(checked) != tuple(self.actuated_sides):
            raise ContractError(
                "command.actuated_sides does not match the pinned physical topology"
            )
        if (
            self.expected_command_lease_ms is not None
            and checked.lease_ms != self.expected_command_lease_ms
        ):
            raise ContractError(
                "command.lease_ms must equal the receiver policy "
                f"{self.expected_command_lease_ms}, got {checked.lease_ms}"
            )
        if checked.mode == "enable":
            if not self.actuation_permitted:
                self.mode_reject_reason = "actuation_not_permitted"
                return checked
            if self.require_ready and not self._hardware_ready(received_ns):
                continuing_recovery = (
                    self.accepted_mode == "enable"
                    and self._hardware_available_for_active_session(received_ns)
                )
                if not continuing_recovery:
                    self.mode_reject_reason = "hands_not_ready"
                    return checked
        packet = self.guard.accept(value, received_monotonic_ns=received_ns)
        self.last_transport_reject = ""
        session_changed = bool(self.guard.session_changed)
        self.session_id = packet.session_id
        self.last_packet_ns = received_ns
        self.lease_ms = packet.lease_ms

        for side_name in self.actuated_sides:
            side = self._side(side_name)
            side.last_received_seq = packet.seq
            side.received_ns = received_ns

        if session_changed:
            self.accepted_mode = "disarm"
            self.last_mode_seq = packet.seq
            self.mode_reject_reason = "session_changed"
            self.left.reset_for_session()
            self.right.reset_for_session()
            self.cancel_generation += 1

        mode_accepted = self._accept_mode(packet, received_ns)
        self.last_mode_seq = packet.seq
        if not mode_accepted:
            return packet

        for side_name in self.actuated_sides:
            side = self._side(side_name)
            hand = command_hand(packet, side_name)
            if not hand.valid:
                side.source_valid = False
                side.reject_reason = "source_invalid"
                continue
            side.requested = tuple(hand.target)
            side.source_frame_index = hand.source_frame_index
            side.last_valid_source_ns = received_ns
            side.source_valid = True
            side.reject_reason = ""
            if self.accepted_mode == "enable":
                deadline_ns = received_ns + packet.lease_ms * 1_000_000
                side.pending_seq = packet.seq
                side.pending[packet.seq] = _PendingTarget(
                    control_frame_index=packet.control_frame_index,
                    normalized=tuple(hand.target),
                    received_ns=received_ns,
                    deadline_ns=deadline_ns,
                )
                while len(side.pending) > _PENDING_HISTORY_LIMIT:
                    side.pending.pop(next(iter(side.pending)))
        return packet

    def note_transport_reject(self, reason: str) -> None:
        self.last_transport_reject = str(reason)

    def force_disarm(self, reason: str) -> None:
        """Locally revoke actuation without emitting any replacement target."""
        if type(reason) is not str or not reason:
            raise DualHandAgentStateError("force_disarm reason must be a non-empty str")
        cancel_required = self.accepted_mode in ("arm", "enable", "hold")
        self.accepted_mode = "disarm"
        self.mode_reject_reason = reason
        self.left.clear_pending()
        self.right.clear_pending()
        # Body status is continuous. Repeated disabled packets while already
        # disarmed must not keep advancing the cancel generation and invalidate
        # otherwise current command context.
        if cancel_required:
            self.cancel_generation += 1

    def revoke_expired_leases(self, now_monotonic_ns: int) -> str:
        """Latch active control back to DISARMED when either lease expires."""
        now_ns = _nonnegative_int(now_monotonic_ns, "now_monotonic_ns")
        if self.accepted_mode not in ("arm", "enable", "hold"):
            return ""
        if not self.lease_valid(now_ns):
            self.force_disarm("command_lease_expired")
            return "command_lease_expired"
        return ""

    def _lease_remaining_ms(self, now_ns: int) -> int:
        if self.last_packet_ns <= 0:
            return 0
        remaining_ns = self.lease_ms * 1_000_000 - (now_ns - self.last_packet_ns)
        return max(0, int(remaining_ns // 1_000_000))

    def lease_valid(self, now_monotonic_ns: int) -> bool:
        now_ns = _nonnegative_int(now_monotonic_ns, "now_monotonic_ns")
        if self.last_packet_ns <= 0 or now_ns < self.last_packet_ns:
            return False
        return now_ns - self.last_packet_ns < self.lease_ms * 1_000_000

    def _side_fresh(self, side: _SideState, now_ns: int) -> bool:
        if not self.lease_valid(now_ns) or not side.source_valid:
            return False
        if side.last_valid_source_ns <= 0 or now_ns < side.last_valid_source_ns:
            return False
        return now_ns - side.last_valid_source_ns < self.lease_ms * 1_000_000

    def apply_plan(self, now_monotonic_ns: int) -> ApplyPlan:
        now_ns = _nonnegative_int(now_monotonic_ns, "now_monotonic_ns")
        lease_ok = self.lease_valid(now_ns)
        def effective_deadline(pending: _PendingTarget | None) -> int:
            return 0 if pending is None else pending.deadline_ns

        def can_apply(side_name: str, side: _SideState) -> bool:
            return (
                self._is_actuated(side_name)
                and self.accepted_mode == "enable"
                and lease_ok
                and self._side_fresh(side, now_ns)
                and side.ready
                and not side.hardware_fault
                and side.transport_state == "ready"
                and side.measurement is not None
                and self._measurement_fresh(side.measurement, now_ns)
                and side.pending_seq > side.last_applied_seq
                and side.pending_seq in side.pending
                and now_ns < effective_deadline(side.pending[side.pending_seq])
            )

        apply_left = can_apply("left", self.left)
        apply_right = can_apply("right", self.right)
        left_target = self.left.requested if apply_left else self.left.applied
        right_target = self.right.requested if apply_right else self.right.applied
        left_pending = self.left.pending.get(self.left.pending_seq)
        right_pending = self.right.pending.get(self.right.pending_seq)
        return ApplyPlan(
            normalized=tuple(left_target + right_target),
            apply_left=apply_left,
            apply_right=apply_right,
            left_seq=self.left.pending_seq,
            right_seq=self.right.pending_seq,
            left_control_frame_index=(
                left_pending.control_frame_index if left_pending is not None else -1
            ),
            right_control_frame_index=(
                right_pending.control_frame_index if right_pending is not None else -1
            ),
            left_deadline_ns=effective_deadline(left_pending),
            right_deadline_ns=effective_deadline(right_pending),
            session_id=self.session_id,
        )

    def mark_applied(
        self,
        side_name: str,
        seq: int,
        applied: Sequence[float],
        applied_monotonic_ns: int,
    ) -> None:
        side = self._side(side_name)
        if not self._is_actuated(side_name):
            raise DualHandAgentStateError(
                f"inactive side {side_name!r} cannot acknowledge a write"
            )
        if type(seq) is not int:
            raise DualHandAgentStateError("applied seq must be a built-in int")
        pending = side.pending.get(seq)
        if pending is None:
            raise DualHandAgentStateError(
                f"{side_name} applied seq {seq} has no pending target"
            )
        if seq <= side.last_applied_seq:
            raise DualHandAgentStateError(
                f"{side_name} applied seq {seq} <= last applied {side.last_applied_seq}"
            )
        now_ns = _nonnegative_int(applied_monotonic_ns, "applied_monotonic_ns")
        target = tuple(normalized_vector(applied, f"{side_name}.applied"))
        sent_raw = tuple(normalized_to_raw(target))
        requested_raw = tuple(normalized_to_raw(pending.normalized))
        side.applied = tuple(raw_to_normalized(sent_raw))
        side.applied_raw = sent_raw
        side.clipped_mask = tuple(
            actual != requested for actual, requested in zip(sent_raw, requested_raw)
        )
        side.last_applied_seq = seq
        side.last_applied_control_frame_index = pending.control_frame_index
        side.applied_ns = now_ns
        for old_seq in tuple(side.pending):
            if old_seq <= seq:
                side.pending.pop(old_seq, None)

    def mark_apply_failed(self, side_name: str, seq: int, reason: str) -> None:
        side = self._side(side_name)
        if type(seq) is not int or type(reason) is not str or not reason:
            raise DualHandAgentStateError("failed apply requires int seq and non-empty reason")
        side.pending.pop(seq, None)
        self.note_side_fault(side_name, f"apply_failed:{reason}")

    def _measurement_fresh(self, measurement: MotorMeasurement, now_ns: int) -> bool:
        if not measurement.valid or now_ns < measurement.measured_agent_monotonic_ns:
            return False
        max_age_ns = self.measurement_max_age_ms * 1_000_000
        return now_ns - measurement.measured_agent_monotonic_ns < max_age_ns

    def _side_feedback(self, side_name: str, now_ns: int) -> Dict[str, Any]:
        side = self._side(side_name)
        measurement = side.measurement or MotorMeasurement.unavailable(now_ns)
        measurement_fresh = self._measurement_fresh(measurement, now_ns)
        source_fresh = self._side_fresh(side, now_ns)
        lease_ok = self.lease_valid(now_ns)
        transport_unavailable = (
            side.transport_state == "recovering"
            or (
                side.transport_state == "busy"
                and (not measurement.valid or not measurement_fresh)
            )
        )

        if not side.ready:
            state = "fault" if side.hardware_fault else "unavailable"
        elif side.hardware_fault:
            state = "fault"
        elif transport_unavailable:
            state = "stale"
        elif self.require_ready and (not measurement.valid or not measurement_fresh):
            state = "unavailable" if not measurement.valid else "stale"
        elif self.accepted_mode == "disarm":
            state = "disarmed"
        elif self.accepted_mode == "arm":
            state = "armed"
        elif self.accepted_mode == "stop":
            state = "stopped"
        elif self.accepted_mode == "hold":
            state = "holding"
        elif not lease_ok or not source_fresh:
            state = "stale"
        else:
            state = "enabled"

        valid = (
            state in ("enabled", "holding")
            and lease_ok
            and source_fresh
            and measurement.valid
            and measurement_fresh
            and not side.hardware_fault
            and not transport_unavailable
        )
        fault = side.hardware_fault
        if transport_unavailable:
            # This is an explicit measured-data gap, not a fabricated healthy
            # sample and not a latched hardware fault.  The worker owns
            # reconnect and will only clear it after fresh feedback.
            fault = ""
        elif not fault and not measurement.valid:
            fault = measurement.fault or "measurement_invalid"
        elif not fault and self.require_ready and not measurement_fresh:
            fault = "measurement_stale"

        reject_reason = side.reject_reason
        if transport_unavailable:
            reject_reason = f"transport_{side.transport_state}"
            if side.transport_reason:
                reject_reason += f":{side.transport_reason}"
        elif side.cancel_pending:
            # Mode acceptance only enqueues cancellation. Existing feedback
            # consumers must wait for this side's correlated worker receipt.
            reject_reason = "cancel_pending"
        elif not lease_ok and self.last_packet_ns:
            reject_reason = "command_lease_expired"
        return {
            "state": state,
            "last_received_seq": side.last_received_seq,
            "last_applied_seq": side.last_applied_seq,
            "last_applied_control_frame_index": side.last_applied_control_frame_index,
            "received_agent_monotonic_ns": side.received_ns,
            "applied_agent_monotonic_ns": side.applied_ns,
            "requested": list(side.requested),
            "applied": list(side.applied),
            "clipped_mask": list(side.clipped_mask),
            "position_raw": list(measurement.position_raw),
            "position_norm": list(raw_to_normalized(measurement.position_raw)),
            "speed_raw": list(measurement.speed_raw),
            "current_raw": list(measurement.current_raw),
            "motor_state": list(measurement.motor_state),
            "measured_agent_monotonic_ns": measurement.measured_agent_monotonic_ns,
            "valid": valid,
            "fault": fault,
            "reject_reason": reject_reason,
        }

    def feedback_from_measurements(
        self,
        left: MotorMeasurement,
        right: MotorMeasurement,
        now_monotonic_ns: int,
    ) -> Dict[str, Any]:
        self.set_measurement("left", left)
        self.set_measurement("right", right)
        return self.feedback_packet(now_monotonic_ns)

    def feedback_from_active_measurements(
        self,
        measurements: Mapping[str, MotorMeasurement],
        now_monotonic_ns: int,
    ) -> Dict[str, Any]:
        if set(measurements) != set(self.actuated_sides):
            raise DualHandAgentStateError(
                "measurements must contain exactly the actuated sides"
            )
        for side_name in self.actuated_sides:
            self.set_measurement(side_name, measurements[side_name])
        return self.feedback_packet(now_monotonic_ns)

    def feedback(
        self,
        measured_left: Sequence[float],
        measured_right: Sequence[float],
        now_monotonic_ns: int,
    ) -> Dict[str, Any]:
        """Simulator-compatible feedback helper using normalized positions."""
        now_ns = _nonnegative_int(now_monotonic_ns, "now_monotonic_ns")
        left = MotorMeasurement.build(
            position_raw=normalized_to_raw(measured_left),
            speed_raw=ZERO_RAW,
            current_raw=ZERO_RAW,
            motor_state=ZERO_RAW,
            measured_agent_monotonic_ns=now_ns,
        )
        right = MotorMeasurement.build(
            position_raw=normalized_to_raw(measured_right),
            speed_raw=ZERO_RAW,
            current_raw=ZERO_RAW,
            motor_state=ZERO_RAW,
            measured_agent_monotonic_ns=now_ns,
        )
        return self.feedback_from_measurements(left, right, now_ns)

    def feedback_packet(self, now_monotonic_ns: int) -> Dict[str, Any]:
        now_ns = _nonnegative_int(now_monotonic_ns, "now_monotonic_ns")
        global_fault = self.last_transport_reject
        common = {
            "session_id": self.session_id,
            "agent_boot_id": self.agent_boot_id,
            "feedback_seq": self.feedback_seq,
            "agent_monotonic_ns": now_ns,
            "accepted_mode": self.accepted_mode,
            "last_mode_seq": self.last_mode_seq,
            "lease_valid": self.lease_valid(now_ns),
            "lease_remaining_ms": self._lease_remaining_ms(now_ns),
            "mode_reject_reason": self.mode_reject_reason,
            "global_fault": global_fault,
            "capabilities": {
                "direct_enable": True,
                "source_diagnostic_only": True,
                "body_control_interlock": False,
            },
        }
        if self.command_schema == COMMAND_SCHEMA_V3:
            packet = {
                "schema": FEEDBACK_SCHEMA_V3,
                **common,
                "actuated_sides": list(self.actuated_sides),
                "hands": {
                    side: self._side_feedback(side, now_ns)
                    for side in self.actuated_sides
                },
            }
        else:
            packet = {
                "schema": FEEDBACK_SCHEMA,
                **common,
                "left": self._side_feedback("left", now_ns),
                "right": self._side_feedback("right", now_ns),
            }
        validate_feedback(packet)
        self.feedback_seq += 1
        return packet


__all__ = [
    "ApplyPlan",
    "DualHandAgentState",
    "DualHandAgentStateError",
    "MotorMeasurement",
]
