"""Pure SONIC <-> Revo2 hand-topology wire contract.

This module is deliberately dependency-free: it does not import NumPy, the
BrainCo SDK, serial, ZMQ, or msgpack.  Decoded wire objects are validated into
frozen dataclasses before any control code may consume them.

All six-channel vectors use the canonical order
``thumb_flex, thumb_opposition, index, middle, ring, pinky``.  Commands and
dataset actions are normalized to ``[0, 1]``; all six BrainCo SDK normalized
hardware raw scales are ``1000``.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Dict, Mapping, Optional, Sequence, Tuple

from .safety import COMMAND_MAX


COMMAND_SCHEMA = "revo2.command.v2"
COMMAND_SCHEMA_V3 = "revo2.command.v3"
FEEDBACK_SCHEMA = "revo2.feedback.v2"
FEEDBACK_SCHEMA_V3 = "revo2.feedback.v3"
TACTILE_SCHEMA = "revo2.tactile.v1"
BODY_CONTROL_STATUS_SCHEMA = "sonic.body_control_status.v1"

CANONICAL_CHANNEL_ORDER: Tuple[str, ...] = (
    "thumb_flex",
    "thumb_opposition",
    "index",
    "middle",
    "ring",
    "pinky",
)
RAW_SCALES: Tuple[int, ...] = COMMAND_MAX
NUM_CHANNELS = len(CANONICAL_CHANNEL_ORDER)

CANONICAL_SIDE_ORDER: Tuple[str, ...] = ("left", "right")
SIDES = frozenset(CANONICAL_SIDE_ORDER)
COMMAND_SOURCE_MAX_LENGTH = 128
COMMAND_MODES = frozenset(("disarm", "arm", "enable", "hold", "stop"))
HAND_STATES = frozenset(
    ("disarmed", "armed", "enabled", "holding", "stopped", "stale",
     "fault", "unavailable")
)
TACTILE_MODALITIES = frozenset(
    ("touch", "pressure_summary", "pressure_detail", "array_pressure")
)
BODY_CONTROL_STATES = frozenset(
    ("disarmed", "armed", "enabled", "stopped", "fault")
)
BODY_CONTROL_SOURCES = frozenset(("sonic_deploy", "manual_test"))

NormalizedVector = Tuple[float, float, float, float, float, float]
RawVector = Tuple[int, int, int, int, int, int]
BoolVector = Tuple[bool, bool, bool, bool, bool, bool]
IntVector = Tuple[int, int, int, int, int, int]


class ContractError(ValueError):
    """The decoded packet is not safe to consume."""


def _mapping(value: Any, path: str) -> Mapping[str, Any]:
    if type(value) is not dict:
        raise ContractError(f"{path} must be a dict, got {type(value).__name__}")
    return value


def _exact_keys(value: Mapping[str, Any], required: Sequence[str], path: str) -> None:
    expected = set(required)
    actual = set(value)
    missing = sorted(expected - actual)
    unknown = sorted(actual - expected)
    if missing or unknown:
        details = []
        if missing:
            details.append(f"missing={missing}")
        if unknown:
            details.append(f"unknown={unknown}")
        raise ContractError(f"{path} fields invalid: {', '.join(details)}")


def _string(value: Any, path: str, *, allowed=None, allow_empty: bool = False) -> str:
    if type(value) is not str:
        raise ContractError(f"{path} must be str, got {type(value).__name__}")
    if not allow_empty and not value:
        raise ContractError(f"{path} must not be empty")
    if allowed is not None and value not in allowed:
        raise ContractError(f"{path} must be one of {sorted(allowed)}, got {value!r}")
    return value


def _boolean(value: Any, path: str) -> bool:
    if type(value) is not bool:
        raise ContractError(f"{path} must be bool, got {type(value).__name__}")
    return value


def _integer(value: Any, path: str, *, minimum: Optional[int] = None) -> int:
    # Exact type checks intentionally reject bool and NumPy integer scalars.
    if type(value) is not int:
        raise ContractError(f"{path} must be built-in int, got {type(value).__name__}")
    if minimum is not None and value < minimum:
        raise ContractError(f"{path} must be >= {minimum}, got {value}")
    return value


def _number(value: Any, path: str) -> float:
    # Exact type checks intentionally reject bool and NumPy floating scalars.
    if type(value) not in (int, float):
        raise ContractError(
            f"{path} must be a built-in finite number, got {type(value).__name__}"
        )
    result = float(value)
    if not math.isfinite(result):
        raise ContractError(f"{path} must be finite, got {value!r}")
    return result


def _sequence(value: Any, path: str) -> Sequence[Any]:
    # A NumPy array must never pass as a wire vector accidentally.
    if type(value) not in (list, tuple):
        raise ContractError(f"{path} must be list/tuple, got {type(value).__name__}")
    return value


def canonical_actuated_sides(
    value: Any, path: str = "actuated_sides"
) -> Tuple[str, ...]:
    """Validate a non-empty hand subset in canonical left-then-right order."""
    values = _sequence(value, path)
    if not values:
        raise ContractError(f"{path} must contain at least one side")
    parsed = tuple(
        _string(item, f"{path}[{index}]", allowed=SIDES)
        for index, item in enumerate(values)
    )
    canonical = tuple(side for side in CANONICAL_SIDE_ORDER if side in parsed)
    if parsed != canonical:
        raise ContractError(
            f"{path} must be a unique canonical subset of "
            f"{list(CANONICAL_SIDE_ORDER)}, got {list(parsed)}"
        )
    return parsed


def normalized_vector(value: Any, path: str = "target") -> NormalizedVector:
    values = _sequence(value, path)
    if len(values) != NUM_CHANNELS:
        raise ContractError(f"{path} must have {NUM_CHANNELS} elements, got {len(values)}")
    out = tuple(_number(v, f"{path}[{i}]") for i, v in enumerate(values))
    for i, component in enumerate(out):
        if not 0.0 <= component <= 1.0:
            raise ContractError(f"{path}[{i}] must be in [0, 1], got {component}")
    return out  # type: ignore[return-value]


def raw_vector(value: Any, path: str = "raw") -> RawVector:
    values = _sequence(value, path)
    if len(values) != NUM_CHANNELS:
        raise ContractError(f"{path} must have {NUM_CHANNELS} elements, got {len(values)}")
    out = []
    for i, (component, scale) in enumerate(zip(values, RAW_SCALES)):
        raw = _integer(component, f"{path}[{i}]", minimum=0)
        if raw > scale:
            raise ContractError(f"{path}[{i}] must be <= {scale}, got {raw}")
        out.append(raw)
    return tuple(out)  # type: ignore[return-value]


def raw_to_normalized(value: Any) -> NormalizedVector:
    """Validate a hardware raw vector and convert it to canonical ``[0, 1]``."""
    raw = raw_vector(value)
    return tuple(v / scale for v, scale in zip(raw, RAW_SCALES))  # type: ignore[return-value]


def normalized_to_raw(value: Any) -> RawVector:
    """Validate a normalized vector and quantize it to hardware integer units."""
    target = normalized_vector(value)
    # Values are non-negative, so floor(x + 0.5) is an explicit half-up rule.
    return tuple(
        int(math.floor(component * scale + 0.5))
        for component, scale in zip(target, RAW_SCALES)
    )  # type: ignore[return-value]


# More descriptive aliases used by recording/export code.
normalize_raw = raw_to_normalized
denormalize_target = normalized_to_raw


def _bool_vector(value: Any, path: str) -> BoolVector:
    values = _sequence(value, path)
    if len(values) != NUM_CHANNELS:
        raise ContractError(f"{path} must have {NUM_CHANNELS} elements, got {len(values)}")
    return tuple(_boolean(v, f"{path}[{i}]") for i, v in enumerate(values))  # type: ignore[return-value]


def _int_vector(value: Any, path: str) -> IntVector:
    values = _sequence(value, path)
    if len(values) != NUM_CHANNELS:
        raise ContractError(f"{path} must have {NUM_CHANNELS} elements, got {len(values)}")
    return tuple(_integer(v, f"{path}[{i}]") for i, v in enumerate(values))  # type: ignore[return-value]


def _json_object(value: Any, path: str) -> Dict[str, Any]:
    obj = _mapping(value, path)

    def validate(item: Any, item_path: str) -> None:
        if item is None or type(item) in (str, bool, int):
            return
        if type(item) is float:
            if not math.isfinite(item):
                raise ContractError(f"{item_path} must be finite")
            return
        if type(item) is list:
            for i, child in enumerate(item):
                validate(child, f"{item_path}[{i}]")
            return
        if type(item) is dict:
            for key, child in item.items():
                if type(key) is not str:
                    raise ContractError(f"{item_path} keys must be str")
                validate(child, f"{item_path}.{key}")
            return
        raise ContractError(
            f"{item_path} is not a JSON built-in value: {type(item).__name__}"
        )

    validate(obj, path)
    return dict(obj)


@dataclass(frozen=True)
class HandCommand:
    target: NormalizedVector
    valid: bool
    source_frame_index: int


@dataclass(frozen=True)
class CommandPacket:
    session_id: str
    seq: int
    control_frame_index: int
    sender_monotonic_ns: int
    lease_ms: int
    source: str
    mode: str
    left: HandCommand
    right: HandCommand
    schema: str = COMMAND_SCHEMA


@dataclass(frozen=True)
class TopologyCommandPacket:
    session_id: str
    seq: int
    control_frame_index: int
    sender_monotonic_ns: int
    lease_ms: int
    source: str
    mode: str
    actuated_sides: Tuple[str, ...]
    hands: Mapping[str, HandCommand]
    schema: str = COMMAND_SCHEMA_V3


CommandPacketLike = CommandPacket | TopologyCommandPacket


def command_actuated_sides(packet: CommandPacketLike) -> Tuple[str, ...]:
    if isinstance(packet, TopologyCommandPacket):
        return packet.actuated_sides
    return CANONICAL_SIDE_ORDER


def command_hand(packet: CommandPacketLike, side: str) -> HandCommand:
    if side not in SIDES:
        raise ContractError(f"command side must be left or right, got {side!r}")
    if isinstance(packet, TopologyCommandPacket):
        try:
            return packet.hands[side]
        except KeyError as exc:
            raise ContractError(
                f"command has no target for inactive side {side!r}"
            ) from exc
    return packet.left if side == "left" else packet.right


def _hand_command(value: Any, path: str) -> HandCommand:
    obj = _mapping(value, path)
    _exact_keys(obj, ("target", "valid", "source_frame_index"), path)
    return HandCommand(
        target=normalized_vector(obj["target"], f"{path}.target"),
        valid=_boolean(obj["valid"], f"{path}.valid"),
        source_frame_index=_integer(
            obj["source_frame_index"], f"{path}.source_frame_index", minimum=0
        ),
    )


def _check_previous_seq(
    *, packet_stream_id: str, packet_seq: int,
    previous_stream_id: Optional[str], previous_seq: Optional[int], path: str,
) -> None:
    if (previous_stream_id is None) != (previous_seq is None):
        raise ContractError(
            f"{path}: previous_stream_id and previous_seq must be supplied together"
        )
    if previous_stream_id is None:
        return
    _string(previous_stream_id, f"{path}.previous_stream_id")
    previous = _integer(previous_seq, f"{path}.previous_seq", minimum=0)
    if packet_stream_id == previous_stream_id and packet_seq <= previous:
        raise ContractError(
            f"{path} sequence rollback/duplicate: {packet_seq} <= {previous}"
        )


def _check_receiver_lease(
    lease_ms: int, received_monotonic_ns: Optional[int],
    now_monotonic_ns: Optional[int], path: str,
) -> None:
    if (received_monotonic_ns is None) != (now_monotonic_ns is None):
        raise ContractError(
            f"{path}: received_monotonic_ns and now_monotonic_ns must be supplied together"
        )
    if received_monotonic_ns is None:
        return
    received = _integer(received_monotonic_ns, f"{path}.received_monotonic_ns", minimum=0)
    now = _integer(now_monotonic_ns, f"{path}.now_monotonic_ns", minimum=0)
    if now < received:
        raise ContractError(f"{path}: receiver monotonic clock moved backwards")
    if now - received >= lease_ms * 1_000_000:
        raise ContractError(f"{path}: command lease expired")


def validate_command(
    value: Any, *, previous_session_id: Optional[str] = None,
    previous_seq: Optional[int] = None,
    received_monotonic_ns: Optional[int] = None,
    now_monotonic_ns: Optional[int] = None,
) -> CommandPacketLike:
    """Parse and validate one v2 dual or v3 topology-aware command envelope.

    Freshness is computed only from the receiver's local arrival timestamp.
    ``sender_monotonic_ns`` is retained for sender-domain diagnostics and is
    deliberately never compared with receiver time.
    """
    obj = _mapping(value, "command")
    common_fields = (
        "schema", "session_id", "seq", "control_frame_index",
        "sender_monotonic_ns", "lease_ms", "source", "mode",
    )
    schema = _string(obj.get("schema"), "command.schema")
    if schema == COMMAND_SCHEMA:
        _exact_keys(obj, (*common_fields, "left", "right"), "command")
        actuated_sides = CANONICAL_SIDE_ORDER
        hands = {
            "left": _hand_command(obj["left"], "command.left"),
            "right": _hand_command(obj["right"], "command.right"),
        }
    elif schema == COMMAND_SCHEMA_V3:
        _exact_keys(
            obj, (*common_fields, "actuated_sides", "hands"), "command"
        )
        actuated_sides = canonical_actuated_sides(
            obj["actuated_sides"], "command.actuated_sides"
        )
        hands_obj = _mapping(obj["hands"], "command.hands")
        _exact_keys(hands_obj, actuated_sides, "command.hands")
        hands = {
            side: _hand_command(hands_obj[side], f"command.hands.{side}")
            for side in actuated_sides
        }
    else:
        raise ContractError(
            "command.schema must be "
            f"{COMMAND_SCHEMA!r} or {COMMAND_SCHEMA_V3!r}, got {schema!r}"
        )
    session_id = _string(obj["session_id"], "command.session_id")
    seq = _integer(obj["seq"], "command.seq", minimum=0)
    lease_ms = _integer(obj["lease_ms"], "command.lease_ms", minimum=1)
    _check_previous_seq(
        packet_stream_id=session_id,
        packet_seq=seq,
        previous_stream_id=previous_session_id,
        previous_seq=previous_seq,
        path="command",
    )
    _check_receiver_lease(
        lease_ms, received_monotonic_ns, now_monotonic_ns, "command"
    )
    packet_fields = dict(
        session_id=session_id,
        seq=seq,
        control_frame_index=_integer(
            obj["control_frame_index"], "command.control_frame_index", minimum=0
        ),
        sender_monotonic_ns=_integer(
            obj["sender_monotonic_ns"], "command.sender_monotonic_ns", minimum=0
        ),
        lease_ms=lease_ms,
        source=_string(obj["source"], "command.source"),
        mode=_string(obj["mode"], "command.mode", allowed=COMMAND_MODES),
    )
    if len(packet_fields["source"]) > COMMAND_SOURCE_MAX_LENGTH:
        raise ContractError(
            f"command.source must be at most {COMMAND_SOURCE_MAX_LENGTH} characters"
        )
    if schema == COMMAND_SCHEMA_V3:
        return TopologyCommandPacket(
            actuated_sides=actuated_sides,
            hands=MappingProxyType(dict(hands)),
            **packet_fields,
        )
    return CommandPacket(
        left=hands["left"],
        right=hands["right"],
        **packet_fields,
    )


class CommandSequenceGuard:
    """Stateful replay/rollback guard for one command receiver.

    A new session is accepted once, allowing its sequence to restart.  Retired
    session ids are remembered so a delayed packet from an old process cannot
    be mistaken for another restart.  The agent must still transition to
    DISARMED when ``session_changed`` is true.
    """

    def __init__(self) -> None:
        self.session_id: Optional[str] = None
        self.last_seq: Optional[int] = None
        self.retired_session_ids = set()
        self.session_changed = False

    def accept(
        self, value: Any, *, received_monotonic_ns: int,
        now_monotonic_ns: Optional[int] = None,
    ) -> CommandPacketLike:
        now = received_monotonic_ns if now_monotonic_ns is None else now_monotonic_ns
        packet = validate_command(
            value,
            received_monotonic_ns=received_monotonic_ns,
            now_monotonic_ns=now,
        )
        if packet.session_id in self.retired_session_ids:
            raise ContractError(
                f"command session {packet.session_id!r} is retired (old-session replay)"
            )
        self.session_changed = self.session_id is not None and packet.session_id != self.session_id
        if packet.session_id == self.session_id:
            assert self.last_seq is not None
            if packet.seq <= self.last_seq:
                raise ContractError(
                    f"command sequence rollback/duplicate: {packet.seq} <= {self.last_seq}"
                )
        elif self.session_id is not None:
            self.retired_session_ids.add(self.session_id)
        self.session_id = packet.session_id
        self.last_seq = packet.seq
        return packet


@dataclass(frozen=True)
class BodyControlStatus:
    """SONIC body-control interlock heartbeat consumed by the hand agent."""

    run_id: str
    controller_boot_id: str
    seq: int
    sender_monotonic_ns: int
    lease_ms: int
    state: str
    estop: bool
    fault: str
    source: str
    schema: str = BODY_CONTROL_STATUS_SCHEMA


def validate_body_control_status(
    value: Any,
    *,
    previous_controller_boot_id: Optional[str] = None,
    previous_seq: Optional[int] = None,
) -> BodyControlStatus:
    """Validate one body interlock packet without comparing host clocks."""
    obj = _mapping(value, "body_control_status")
    fields = (
        "schema",
        "run_id",
        "controller_boot_id",
        "seq",
        "sender_monotonic_ns",
        "lease_ms",
        "state",
        "estop",
        "fault",
        "source",
    )
    _exact_keys(obj, fields, "body_control_status")
    schema = _string(obj["schema"], "body_control_status.schema")
    if schema != BODY_CONTROL_STATUS_SCHEMA:
        raise ContractError(
            "body_control_status.schema must be "
            f"{BODY_CONTROL_STATUS_SCHEMA!r}, got {schema!r}"
        )
    boot_id = _string(
        obj["controller_boot_id"], "body_control_status.controller_boot_id"
    )
    seq = _integer(obj["seq"], "body_control_status.seq", minimum=0)
    _check_previous_seq(
        packet_stream_id=boot_id,
        packet_seq=seq,
        previous_stream_id=previous_controller_boot_id,
        previous_seq=previous_seq,
        path="body_control_status",
    )
    return BodyControlStatus(
        run_id=_string(obj["run_id"], "body_control_status.run_id"),
        controller_boot_id=boot_id,
        seq=seq,
        sender_monotonic_ns=_integer(
            obj["sender_monotonic_ns"],
            "body_control_status.sender_monotonic_ns",
            minimum=0,
        ),
        lease_ms=_integer(obj["lease_ms"], "body_control_status.lease_ms", minimum=1),
        state=_string(
            obj["state"], "body_control_status.state", allowed=BODY_CONTROL_STATES
        ),
        estop=_boolean(obj["estop"], "body_control_status.estop"),
        fault=_string(obj["fault"], "body_control_status.fault", allow_empty=True),
        source=_string(
            obj["source"], "body_control_status.source", allowed=BODY_CONTROL_SOURCES
        ),
    )


class BodyControlStatusSequenceGuard:
    """Reject rollback/replay and expose controller restarts to the hand agent."""

    def __init__(self) -> None:
        self.controller_boot_id: Optional[str] = None
        self.last_seq: Optional[int] = None
        self.retired_boot_ids = set()
        self.boot_changed = False

    def accept(self, value: Any) -> BodyControlStatus:
        packet = validate_body_control_status(value)
        if packet.controller_boot_id in self.retired_boot_ids:
            raise ContractError(
                "body control boot id "
                f"{packet.controller_boot_id!r} is retired (old-process replay)"
            )
        self.boot_changed = (
            self.controller_boot_id is not None
            and packet.controller_boot_id != self.controller_boot_id
        )
        if packet.controller_boot_id == self.controller_boot_id:
            assert self.last_seq is not None
            if packet.seq <= self.last_seq:
                raise ContractError(
                    "body control sequence rollback/duplicate: "
                    f"{packet.seq} <= {self.last_seq}"
                )
        elif self.controller_boot_id is not None:
            self.retired_boot_ids.add(self.controller_boot_id)
        self.controller_boot_id = packet.controller_boot_id
        self.last_seq = packet.seq
        return packet


@dataclass(frozen=True)
class HandFeedback:
    state: str
    last_received_seq: int
    last_applied_seq: int
    last_applied_control_frame_index: int
    received_agent_monotonic_ns: int
    applied_agent_monotonic_ns: int
    requested: NormalizedVector
    applied: NormalizedVector
    clipped_mask: BoolVector
    position_raw: RawVector
    position_norm: NormalizedVector
    speed_raw: IntVector
    current_raw: IntVector
    motor_state: IntVector
    measured_agent_monotonic_ns: int
    valid: bool
    fault: str
    reject_reason: str


@dataclass(frozen=True)
class FeedbackPacket:
    session_id: str
    agent_boot_id: str
    feedback_seq: int
    agent_monotonic_ns: int
    accepted_mode: str
    last_mode_seq: int
    lease_valid: bool
    lease_remaining_ms: int
    mode_reject_reason: str
    global_fault: str
    capabilities: Mapping[str, bool]
    left: HandFeedback
    right: HandFeedback
    schema: str = FEEDBACK_SCHEMA


@dataclass(frozen=True)
class TopologyFeedbackPacket:
    session_id: str
    agent_boot_id: str
    feedback_seq: int
    agent_monotonic_ns: int
    accepted_mode: str
    last_mode_seq: int
    lease_valid: bool
    lease_remaining_ms: int
    mode_reject_reason: str
    global_fault: str
    capabilities: Mapping[str, bool]
    actuated_sides: Tuple[str, ...]
    hands: Mapping[str, HandFeedback]
    schema: str = FEEDBACK_SCHEMA_V3


FeedbackPacketLike = FeedbackPacket | TopologyFeedbackPacket


def feedback_actuated_sides(packet: FeedbackPacketLike) -> Tuple[str, ...]:
    if isinstance(packet, TopologyFeedbackPacket):
        return packet.actuated_sides
    return CANONICAL_SIDE_ORDER


def feedback_hand(packet: FeedbackPacketLike, side: str) -> HandFeedback:
    if side not in SIDES:
        raise ContractError(f"feedback side must be left or right, got {side!r}")
    if isinstance(packet, TopologyFeedbackPacket):
        try:
            return packet.hands[side]
        except KeyError as exc:
            raise ContractError(
                f"feedback has no real measurement for inactive side {side!r}"
            ) from exc
    return packet.left if side == "left" else packet.right


def _hand_feedback(value: Any, path: str) -> HandFeedback:
    obj = _mapping(value, path)
    fields = (
        "state", "last_received_seq", "last_applied_seq",
        "last_applied_control_frame_index", "received_agent_monotonic_ns",
        "applied_agent_monotonic_ns", "requested", "applied", "clipped_mask",
        "position_raw", "position_norm", "speed_raw", "current_raw",
        "motor_state", "measured_agent_monotonic_ns", "valid", "fault",
        "reject_reason",
    )
    _exact_keys(obj, fields, path)
    return HandFeedback(
        state=_string(obj["state"], f"{path}.state", allowed=HAND_STATES),
        last_received_seq=_integer(
            obj["last_received_seq"], f"{path}.last_received_seq", minimum=-1
        ),
        last_applied_seq=_integer(
            obj["last_applied_seq"], f"{path}.last_applied_seq", minimum=-1
        ),
        last_applied_control_frame_index=_integer(
            obj["last_applied_control_frame_index"],
            f"{path}.last_applied_control_frame_index", minimum=-1,
        ),
        received_agent_monotonic_ns=_integer(
            obj["received_agent_monotonic_ns"],
            f"{path}.received_agent_monotonic_ns", minimum=0,
        ),
        applied_agent_monotonic_ns=_integer(
            obj["applied_agent_monotonic_ns"],
            f"{path}.applied_agent_monotonic_ns", minimum=0,
        ),
        requested=normalized_vector(obj["requested"], f"{path}.requested"),
        applied=normalized_vector(obj["applied"], f"{path}.applied"),
        clipped_mask=_bool_vector(obj["clipped_mask"], f"{path}.clipped_mask"),
        position_raw=raw_vector(obj["position_raw"], f"{path}.position_raw"),
        position_norm=normalized_vector(obj["position_norm"], f"{path}.position_norm"),
        speed_raw=_int_vector(obj["speed_raw"], f"{path}.speed_raw"),
        current_raw=_int_vector(obj["current_raw"], f"{path}.current_raw"),
        motor_state=_int_vector(obj["motor_state"], f"{path}.motor_state"),
        measured_agent_monotonic_ns=_integer(
            obj["measured_agent_monotonic_ns"],
            f"{path}.measured_agent_monotonic_ns", minimum=0,
        ),
        valid=_boolean(obj["valid"], f"{path}.valid"),
        fault=_string(obj["fault"], f"{path}.fault", allow_empty=True),
        reject_reason=_string(
            obj["reject_reason"], f"{path}.reject_reason", allow_empty=True
        ),
    )


def validate_feedback(
    value: Any, *, previous_agent_boot_id: Optional[str] = None,
    previous_feedback_seq: Optional[int] = None,
) -> FeedbackPacketLike:
    obj = _mapping(value, "feedback")
    common_fields = (
        "schema", "session_id", "agent_boot_id", "feedback_seq",
        "agent_monotonic_ns", "accepted_mode", "last_mode_seq", "lease_valid",
        "lease_remaining_ms", "mode_reject_reason", "global_fault", "capabilities",
    )
    schema = _string(obj.get("schema"), "feedback.schema")
    if schema == FEEDBACK_SCHEMA:
        _exact_keys(obj, (*common_fields, "left", "right"), "feedback")
        actuated_sides = CANONICAL_SIDE_ORDER
        hands = {
            "left": _hand_feedback(obj["left"], "feedback.left"),
            "right": _hand_feedback(obj["right"], "feedback.right"),
        }
    elif schema == FEEDBACK_SCHEMA_V3:
        _exact_keys(obj, (*common_fields, "actuated_sides", "hands"), "feedback")
        actuated_sides = canonical_actuated_sides(
            obj["actuated_sides"], "feedback.actuated_sides"
        )
        hands_obj = _mapping(obj["hands"], "feedback.hands")
        _exact_keys(hands_obj, actuated_sides, "feedback.hands")
        hands = {
            side: _hand_feedback(hands_obj[side], f"feedback.hands.{side}")
            for side in actuated_sides
        }
    else:
        raise ContractError(
            "feedback.schema must be "
            f"{FEEDBACK_SCHEMA!r} or {FEEDBACK_SCHEMA_V3!r}, got {schema!r}"
        )
    boot_id = _string(obj["agent_boot_id"], "feedback.agent_boot_id")
    seq = _integer(obj["feedback_seq"], "feedback.feedback_seq", minimum=0)
    _check_previous_seq(
        packet_stream_id=boot_id,
        packet_seq=seq,
        previous_stream_id=previous_agent_boot_id,
        previous_seq=previous_feedback_seq,
        path="feedback",
    )
    capabilities_obj = _mapping(obj["capabilities"], "feedback.capabilities")
    _exact_keys(
        capabilities_obj,
        ("direct_enable", "source_diagnostic_only", "body_control_interlock"),
        "feedback.capabilities",
    )
    capabilities = MappingProxyType({
        name: _boolean(capabilities_obj[name], f"feedback.capabilities.{name}")
        for name in capabilities_obj
    })
    if capabilities != {
        "direct_enable": True,
        "source_diagnostic_only": True,
        "body_control_interlock": False,
    }:
        raise ContractError("feedback.capabilities does not identify unified control")
    packet_fields = dict(
        session_id=_string(obj["session_id"], "feedback.session_id"),
        agent_boot_id=boot_id,
        feedback_seq=seq,
        agent_monotonic_ns=_integer(
            obj["agent_monotonic_ns"], "feedback.agent_monotonic_ns", minimum=0
        ),
        accepted_mode=_string(
            obj["accepted_mode"], "feedback.accepted_mode", allowed=COMMAND_MODES
        ),
        last_mode_seq=_integer(
            obj["last_mode_seq"], "feedback.last_mode_seq", minimum=-1
        ),
        lease_valid=_boolean(obj["lease_valid"], "feedback.lease_valid"),
        lease_remaining_ms=_integer(
            obj["lease_remaining_ms"], "feedback.lease_remaining_ms", minimum=0
        ),
        mode_reject_reason=_string(
            obj["mode_reject_reason"], "feedback.mode_reject_reason", allow_empty=True
        ),
        global_fault=_string(
            obj["global_fault"], "feedback.global_fault", allow_empty=True
        ),
        capabilities=capabilities,
    )
    if schema == FEEDBACK_SCHEMA_V3:
        return TopologyFeedbackPacket(
            actuated_sides=actuated_sides,
            hands=MappingProxyType(dict(hands)),
            **packet_fields,
        )
    return FeedbackPacket(
        left=hands["left"],
        right=hands["right"],
        **packet_fields,
    )


@dataclass(frozen=True)
class TactilePacket:
    agent_boot_id: str
    side: str
    modality: str
    sample_seq: int
    sample_agent_monotonic_ns: int
    publish_agent_monotonic_ns: int
    sample_age_ms_at_send: float
    hardware_type: str
    present: bool
    valid: bool
    status: Dict[str, Any]
    raw: Dict[str, Any]
    derived: Dict[str, Any]
    derived_valid: bool
    derived_error: str
    derived_schema_version: str
    calibration_id: str
    error: str
    schema: str = TACTILE_SCHEMA


def validate_tactile(
    value: Any, *, previous_agent_boot_id: Optional[str] = None,
    previous_side: Optional[str] = None, previous_modality: Optional[str] = None,
    previous_sample_seq: Optional[int] = None,
) -> TactilePacket:
    obj = _mapping(value, "tactile")
    fields = (
        "schema", "agent_boot_id", "side", "modality", "sample_seq",
        "sample_agent_monotonic_ns", "publish_agent_monotonic_ns",
        "sample_age_ms_at_send", "hardware_type", "present", "valid", "status",
        "raw", "derived", "derived_valid", "derived_error",
        "derived_schema_version", "calibration_id", "error",
    )
    _exact_keys(obj, fields, "tactile")
    schema = _string(obj["schema"], "tactile.schema")
    if schema != TACTILE_SCHEMA:
        raise ContractError(f"tactile.schema must be {TACTILE_SCHEMA!r}, got {schema!r}")
    boot_id = _string(obj["agent_boot_id"], "tactile.agent_boot_id")
    side = _string(obj["side"], "tactile.side", allowed=SIDES)
    modality = _string(
        obj["modality"], "tactile.modality", allowed=TACTILE_MODALITIES
    )
    seq = _integer(obj["sample_seq"], "tactile.sample_seq", minimum=0)
    previous_parts = (
        previous_agent_boot_id, previous_side, previous_modality, previous_sample_seq
    )
    if any(part is not None for part in previous_parts):
        if any(part is None for part in previous_parts):
            raise ContractError(
                "tactile previous boot/side/modality/sample_seq must be supplied together"
            )
        previous_stream = f"{previous_agent_boot_id}:{previous_side}:{previous_modality}"
        stream = f"{boot_id}:{side}:{modality}"
        _check_previous_seq(
            packet_stream_id=stream,
            packet_seq=seq,
            previous_stream_id=previous_stream,
            previous_seq=previous_sample_seq,
            path="tactile",
        )
    sample_ns = _integer(
        obj["sample_agent_monotonic_ns"],
        "tactile.sample_agent_monotonic_ns", minimum=0,
    )
    publish_ns = _integer(
        obj["publish_agent_monotonic_ns"],
        "tactile.publish_agent_monotonic_ns", minimum=0,
    )
    if publish_ns < sample_ns:
        raise ContractError(
            "tactile.publish_agent_monotonic_ns must not precede the sample"
        )
    age = _number(obj["sample_age_ms_at_send"], "tactile.sample_age_ms_at_send")
    if age < 0:
        raise ContractError("tactile.sample_age_ms_at_send must be >= 0")
    expected_age = (publish_ns - sample_ns) / 1_000_000.0
    if not math.isclose(age, expected_age, rel_tol=0.0, abs_tol=1e-9):
        raise ContractError(
            "tactile.sample_age_ms_at_send is inconsistent with local timestamps"
        )
    present = _boolean(obj["present"], "tactile.present")
    valid = _boolean(obj["valid"], "tactile.valid")
    derived_valid = _boolean(obj["derived_valid"], "tactile.derived_valid")
    if not present and valid:
        raise ContractError("tactile.valid cannot be true when present is false")
    if not valid and derived_valid:
        raise ContractError("tactile.derived_valid cannot be true when raw is invalid")
    status = _json_object(obj["status"], "tactile.status")
    raw = _json_object(obj["raw"], "tactile.raw")
    derived = _json_object(obj["derived"], "tactile.derived")
    error = _string(obj["error"], "tactile.error", allow_empty=True)
    derived_error = _string(
        obj["derived_error"], "tactile.derived_error", allow_empty=True
    )
    if valid and error:
        raise ContractError("tactile.error must be empty for a valid raw sample")
    if not valid and not error:
        raise ContractError("tactile.error must explain an invalid raw sample")
    if derived_valid and derived_error:
        raise ContractError("tactile.derived_error must be empty when derived is valid")
    if not derived_valid and not derived_error:
        raise ContractError("tactile.derived_error must explain invalid derived data")
    if not present:
        if status or raw or derived:
            raise ContractError("absent tactile modality must not fabricate payload values")
    elif valid and not raw:
        raise ContractError("valid tactile sample must contain raw values")
    elif not raw and (status or derived):
        raise ContractError(
            "tactile read failure without raw values must not retain partial payloads"
        )

    derived_schema_version = _string(
        obj["derived_schema_version"], "tactile.derived_schema_version"
    )

    def exact_payload(mapping: Mapping[str, Any], keys: Sequence[str], path: str) -> None:
        _exact_keys(mapping, keys, path)

    def int_list(value: Any, length: int, path: str, *, minimum=None, maximum=None):
        values = _sequence(value, path)
        if len(values) != length:
            raise ContractError(f"{path} must have {length} elements, got {len(values)}")
        result = []
        for index, component in enumerate(values):
            item = _integer(component, f"{path}[{index}]", minimum=minimum)
            if maximum is not None and item > maximum:
                raise ContractError(f"{path}[{index}] must be <= {maximum}, got {item}")
            result.append(item)
        return result

    if raw:
        if modality == "touch":
            touch_fields = ("normal", "tangential", "direction", "proximity", "status")
            exact_payload(raw, touch_fields, "tactile.raw")
            for key in touch_fields:
                values = int_list(raw[key], 5, f"tactile.raw.{key}")
                if key == "status" and any(
                    value < 0 or value > 0xFFFF
                    for value in values
                ):
                    raise ContractError("tactile.raw.status must be packed uint16")
            exact_payload(status, ("finger_valid",), "tactile.status")
            finger_valid = _sequence(status["finger_valid"], "tactile.status.finger_valid")
            if len(finger_valid) != 5:
                raise ContractError("tactile.status.finger_valid must have 5 elements")
            parsed_valid = [
                _boolean(value, f"tactile.status.finger_valid[{index}]")
                for index, value in enumerate(finger_valid)
            ]
            expected_valid = [(value & 0xFF) == 0 for value in raw["status"]]
            if parsed_valid != expected_valid or valid != all(expected_valid):
                raise ContractError("touch valid mask is inconsistent with raw status")
            if derived or derived_schema_version != "none":
                raise ContractError("touch derived payload is not defined in v1")
        elif modality in ("pressure_summary", "pressure_detail"):
            exact_payload(raw, ("values", "data_type"), "tactile.raw")
            length = 6 if modality == "pressure_summary" else 91
            int_list(raw["values"], length, "tactile.raw.values")
            data_type = _string(raw["data_type"], "tactile.raw.data_type")
            exact_payload(status, ("data_type",), "tactile.status")
            if _string(status["data_type"], "tactile.status.data_type") != data_type:
                raise ContractError("pressure status/raw data_type mismatch")
            if derived or derived_schema_version != "none":
                raise ContractError("pressure derived payload is not defined in v1")
        elif modality == "array_pressure":
            exact_payload(raw, ("values_u16",), "tactile.raw")
            int_list(
                raw["values_u16"], 25, "tactile.raw.values_u16",
                minimum=0, maximum=0xFFFF,
            )
            exact_payload(
                status,
                ("sensor_status", "warmup_complete", "status_ok"),
                "tactile.status",
            )
            sensor_status = _integer(
                status["sensor_status"], "tactile.status.sensor_status", minimum=0
            )
            if sensor_status > 0x1F:
                raise ContractError("tactile.status.sensor_status must fit five bits")
            warmup = _boolean(
                status["warmup_complete"], "tactile.status.warmup_complete"
            )
            mask = _sequence(status["status_ok"], "tactile.status.status_ok")
            if len(mask) != 5:
                raise ContractError("tactile.status.status_ok must have 5 elements")
            parsed_mask = [
                _boolean(value, f"tactile.status.status_ok[{index}]")
                for index, value in enumerate(mask)
            ]
            expected_mask = [not bool((sensor_status >> index) & 1) for index in range(5)]
            if parsed_mask != expected_mask or valid != (warmup and all(expected_mask)):
                raise ContractError("array pressure validity is inconsistent with status")
            if not derived:
                raise ContractError("array pressure raw values require derived payload")
            if derived_schema_version != "array-pressure-int16-div100-v1":
                raise ContractError(
                    "array pressure derived_schema_version is not supported"
                )
            if derived:
                exact_payload(
                    derived, ("force_n", "torque_nm", "status_ok"), "tactile.derived"
                )
                force = _sequence(derived["force_n"], "tactile.derived.force_n")
                torque = _sequence(derived["torque_nm"], "tactile.derived.torque_nm")
                if len(force) != 5 or any(
                    len(_sequence(row, f"tactile.derived.force_n[{index}]")) != 3
                    for index, row in enumerate(force)
                ):
                    raise ContractError("tactile.derived.force_n must have shape [5,3]")
                if len(torque) != 5 or any(
                    len(_sequence(row, f"tactile.derived.torque_nm[{index}]")) != 2
                    for index, row in enumerate(torque)
                ):
                    raise ContractError("tactile.derived.torque_nm must have shape [5,2]")
                for name, rows in (("force_n", force), ("torque_nm", torque)):
                    for row_index, row in enumerate(rows):
                        for column_index, component in enumerate(row):
                            _number(
                                component,
                                f"tactile.derived.{name}[{row_index}][{column_index}]",
                            )
                derived_mask = _sequence(
                    derived["status_ok"], "tactile.derived.status_ok"
                )
                if len(derived_mask) != 5:
                    raise ContractError(
                        "tactile.derived.status_ok must have 5 elements"
                    )
                if [
                    _boolean(value, f"tactile.derived.status_ok[{index}]")
                    for index, value in enumerate(derived_mask)
                ] != expected_mask:
                    raise ContractError("array pressure derived status mask mismatch")
    elif derived_schema_version != "none":
        raise ContractError("unavailable tactile samples require derived schema 'none'")
    return TactilePacket(
        agent_boot_id=boot_id,
        side=side,
        modality=modality,
        sample_seq=seq,
        sample_agent_monotonic_ns=sample_ns,
        publish_agent_monotonic_ns=publish_ns,
        sample_age_ms_at_send=age,
        hardware_type=_string(obj["hardware_type"], "tactile.hardware_type"),
        present=present,
        valid=valid,
        status=status,
        raw=raw,
        derived=derived,
        derived_valid=derived_valid,
        derived_error=derived_error,
        derived_schema_version=derived_schema_version,
        calibration_id=_string(obj["calibration_id"], "tactile.calibration_id"),
        error=error,
    )


__all__ = [
    "COMMAND_SCHEMA", "COMMAND_SCHEMA_V3", "FEEDBACK_SCHEMA",
    "FEEDBACK_SCHEMA_V3", "TACTILE_SCHEMA",
    "BODY_CONTROL_STATUS_SCHEMA",
    "CANONICAL_CHANNEL_ORDER", "CANONICAL_SIDE_ORDER", "RAW_SCALES",
    "NUM_CHANNELS", "SIDES",
    "ContractError", "HandCommand", "CommandPacket", "TopologyCommandPacket",
    "CommandPacketLike", "HandFeedback", "FeedbackPacket",
    "TopologyFeedbackPacket", "FeedbackPacketLike", "TactilePacket",
    "BodyControlStatus",
    "CommandSequenceGuard", "BodyControlStatusSequenceGuard",
    "canonical_actuated_sides", "command_actuated_sides", "command_hand",
    "feedback_actuated_sides", "feedback_hand",
    "normalized_vector", "raw_vector", "raw_to_normalized",
    "normalized_to_raw", "normalize_raw", "denormalize_target",
    "validate_command", "validate_feedback", "validate_tactile",
    "validate_body_control_status",
]
