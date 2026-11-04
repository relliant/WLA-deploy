"""Pure, fail-closed motion limits for the physical Revo2 hand runtime.

The guard is intentionally independent of the BrainCo SDK, serial transport,
ZMQ, and the parent runtime.  A profile is an explicit, owner-only deployment
artifact.  Merely installing this module does not enable the guard.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import stat
from typing import Any, Mapping, Sequence

from .sonic_contract import CANONICAL_CHANNEL_ORDER, RAW_SCALES, raw_vector


PROFILE_SCHEMA_V1 = "revo2.physical_safety_profile.v1"
PROFILE_SCHEMA_V2 = "revo2.physical_safety_profile.v2"
PROFILE_VERSION_V1 = 1
PROFILE_VERSION_V2 = 2
# Backward-compatible public aliases used by existing dual-hand deployments.
PROFILE_SCHEMA = PROFILE_SCHEMA_V1
PROFILE_VERSION = PROFILE_VERSION_V1
SIDES = ("left", "right")
_PROFILE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}\Z")
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_MAX_PROFILE_BYTES = 64 * 1024
_NS_PER_SECOND = 1_000_000_000


class PhysicalMotionGuardError(ValueError):
    """A profile or live hand state is unsafe to consume."""


class PhysicalMotionGuardStaleMeasurement(PhysicalMotionGuardError):
    """A delayed pre-reset measurement that must be dropped, not applied."""


RawVector = tuple[int, int, int, int, int, int]
StateVector = tuple[int, int, int, int, int, int]


def _mapping(value: Any, path: str) -> Mapping[str, Any]:
    if type(value) is not dict:
        raise PhysicalMotionGuardError(f"{path} must be a JSON object")
    return value


def _exact_keys(value: Mapping[str, Any], expected: Sequence[str], path: str) -> None:
    expected_set = set(expected)
    actual = set(value)
    if actual != expected_set:
        missing = sorted(expected_set - actual)
        unknown = sorted(actual - expected_set)
        raise PhysicalMotionGuardError(
            f"{path} fields invalid: missing={missing}, unknown={unknown}"
        )


def _integer(value: Any, path: str, *, minimum: int | None = None) -> int:
    if type(value) is not int:
        raise PhysicalMotionGuardError(f"{path} must be a built-in int")
    if minimum is not None and value < minimum:
        raise PhysicalMotionGuardError(f"{path} must be >= {minimum}")
    return value


def _six_ints(
    value: Any, path: str, *, minimum: int | None = None
) -> RawVector:
    if type(value) is not list or len(value) != len(RAW_SCALES):
        raise PhysicalMotionGuardError(f"{path} must be a six-element JSON list")
    return tuple(
        _integer(component, f"{path}[{index}]", minimum=minimum)
        for index, component in enumerate(value)
    )  # type: ignore[return-value]


@dataclass(frozen=True, slots=True)
class HandMotionLimits:
    raw_min: RawVector
    raw_max: RawVector
    max_velocity_raw_per_s: RawVector
    max_tracking_error_raw: RawVector
    max_abs_current_raw: RawVector
    allowed_motor_states: tuple[
        tuple[int, ...],
        tuple[int, ...],
        tuple[int, ...],
        tuple[int, ...],
        tuple[int, ...],
        tuple[int, ...],
    ]

    def __post_init__(self) -> None:
        vectors = (
            ("raw_min", self.raw_min, 0),
            ("raw_max", self.raw_max, 0),
            ("max_velocity_raw_per_s", self.max_velocity_raw_per_s, 1),
            ("max_tracking_error_raw", self.max_tracking_error_raw, 0),
            ("max_abs_current_raw", self.max_abs_current_raw, 0),
        )
        for name, values, minimum in vectors:
            if type(values) is not tuple or len(values) != len(RAW_SCALES):
                raise PhysicalMotionGuardError(f"{name} must be a six-int tuple")
            for index, value in enumerate(values):
                _integer(value, f"{name}[{index}]", minimum=minimum)
        for index, (minimum, maximum, scale) in enumerate(
            zip(self.raw_min, self.raw_max, RAW_SCALES)
        ):
            if minimum > maximum or maximum > scale:
                raise PhysicalMotionGuardError(
                    f"raw bounds[{index}] must satisfy 0 <= min <= max <= {scale}"
                )
        states = self.allowed_motor_states
        if type(states) is not tuple or len(states) != len(RAW_SCALES):
            raise PhysicalMotionGuardError(
                "allowed_motor_states must contain six tuples"
            )
        for index, channel_states in enumerate(states):
            if type(channel_states) is not tuple or not channel_states:
                raise PhysicalMotionGuardError(
                    f"allowed_motor_states[{index}] must be a non-empty tuple"
                )
            for state_index, value in enumerate(channel_states):
                _integer(value, f"allowed_motor_states[{index}][{state_index}]")
            if channel_states != tuple(sorted(set(channel_states))):
                raise PhysicalMotionGuardError(
                    f"allowed_motor_states[{index}] must be sorted and unique"
                )


@dataclass(frozen=True, slots=True)
class PhysicalMotionProfile:
    profile_id: str
    dt_cap_ms: int
    left: HandMotionLimits | None
    right: HandMotionLimits | None
    sha256: str
    source_path: str
    schema: str = PROFILE_SCHEMA
    version: int = PROFILE_VERSION
    approved: bool = True
    active_sides: tuple[str, ...] = SIDES

    def __post_init__(self) -> None:
        schema_version = (self.schema, self.version)
        if type(self.version) is not int or schema_version not in (
            (PROFILE_SCHEMA_V1, PROFILE_VERSION_V1),
            (PROFILE_SCHEMA_V2, PROFILE_VERSION_V2),
        ):
            raise PhysicalMotionGuardError("physical motion profile schema is invalid")
        if self.approved is not True:
            raise PhysicalMotionGuardError("physical motion profile is not approved")
        if type(self.profile_id) is not str or not _PROFILE_ID.fullmatch(
            self.profile_id
        ):
            raise PhysicalMotionGuardError("physical motion profile_id is invalid")
        if type(self.dt_cap_ms) is not int or not 1 <= self.dt_cap_ms <= 200:
            raise PhysicalMotionGuardError("physical motion dt_cap_ms is invalid")
        if (
            type(self.active_sides) is not tuple
            or not self.active_sides
            or self.active_sides
            != tuple(side for side in SIDES if side in self.active_sides)
            or len(set(self.active_sides)) != len(self.active_sides)
        ):
            raise PhysicalMotionGuardError(
                "physical motion active_sides must be a canonical non-empty tuple"
            )
        if self.schema == PROFILE_SCHEMA_V1 and self.active_sides != SIDES:
            raise PhysicalMotionGuardError(
                "v1 physical motion profiles must contain both active sides"
            )
        for side in SIDES:
            limits = self.left if side == "left" else self.right
            if side in self.active_sides:
                if type(limits) is not HandMotionLimits:
                    raise PhysicalMotionGuardError(
                        f"physical motion limits for active side {side!r} are invalid"
                    )
            elif limits is not None:
                raise PhysicalMotionGuardError(
                    f"inactive side {side!r} must not contain motion limits"
                )
        if type(self.sha256) is not str or not _SHA256.fullmatch(self.sha256):
            raise PhysicalMotionGuardError("physical motion SHA-256 is invalid")
        if (
            type(self.source_path) is not str
            or not Path(self.source_path).is_absolute()
        ):
            raise PhysicalMotionGuardError(
                "physical motion source_path must be absolute"
            )

    def limits_for(self, side: str) -> HandMotionLimits:
        if side not in SIDES:
            raise PhysicalMotionGuardError(f"side must be left or right, got {side!r}")
        if side not in self.active_sides:
            raise PhysicalMotionGuardError(
                f"side {side!r} is not active in physical motion profile"
            )
        if side == "left":
            assert self.left is not None
            return self.left
        assert self.right is not None
        return self.right


def _parse_hand_limits(value: Any, path: str) -> HandMotionLimits:
    obj = _mapping(value, path)
    _exact_keys(
        obj,
        (
            "raw_min",
            "raw_max",
            "max_velocity_raw_per_s",
            "max_tracking_error_raw",
            "max_abs_current_raw",
            "allowed_motor_states",
        ),
        path,
    )
    raw_min = _six_ints(obj["raw_min"], f"{path}.raw_min", minimum=0)
    raw_max = _six_ints(obj["raw_max"], f"{path}.raw_max", minimum=0)
    velocity = _six_ints(
        obj["max_velocity_raw_per_s"],
        f"{path}.max_velocity_raw_per_s",
        minimum=1,
    )
    tracking = _six_ints(
        obj["max_tracking_error_raw"],
        f"{path}.max_tracking_error_raw",
        minimum=0,
    )
    current = _six_ints(
        obj["max_abs_current_raw"],
        f"{path}.max_abs_current_raw",
        minimum=0,
    )
    states_value = obj["allowed_motor_states"]
    if type(states_value) is not list or len(states_value) != len(RAW_SCALES):
        raise PhysicalMotionGuardError(
            f"{path}.allowed_motor_states must contain six JSON lists"
        )
    states: list[tuple[int, ...]] = []
    for index, channel_states in enumerate(states_value):
        state_path = f"{path}.allowed_motor_states[{index}]"
        if type(channel_states) is not list or not channel_states:
            raise PhysicalMotionGuardError(f"{state_path} must be a non-empty list")
        parsed = tuple(
            _integer(item, f"{state_path}[{item_index}]")
            for item_index, item in enumerate(channel_states)
        )
        if parsed != tuple(sorted(set(parsed))):
            raise PhysicalMotionGuardError(
                f"{state_path} must be sorted with no duplicates"
            )
        states.append(parsed)
    for index, (minimum, maximum, scale) in enumerate(
        zip(raw_min, raw_max, RAW_SCALES)
    ):
        if maximum > scale:
            raise PhysicalMotionGuardError(
                f"{path}.raw_max[{index}] exceeds hardware scale {scale}"
            )
        if minimum > maximum:
            raise PhysicalMotionGuardError(
                f"{path}.raw_min[{index}] exceeds raw_max"
            )
    return HandMotionLimits(
        raw_min=raw_min,
        raw_max=raw_max,
        max_velocity_raw_per_s=velocity,
        max_tracking_error_raw=tracking,
        max_abs_current_raw=current,
        allowed_motor_states=tuple(states),  # type: ignore[arg-type]
    )


def _parse_profile(
    value: Any, *, sha256: str, source_path: str
) -> PhysicalMotionProfile:
    obj = _mapping(value, "profile")
    schema = obj.get("schema")
    version = obj.get("version")
    if type(version) is not int:
        raise PhysicalMotionGuardError("profile.version must be a built-in int")
    common_keys = {
        "schema",
        "version",
        "approved",
        "profile_id",
        "channel_order",
        "raw_scales",
        "dt_cap_ms",
    }
    if schema == PROFILE_SCHEMA_V1 and version == PROFILE_VERSION_V1:
        active_sides = SIDES
        _exact_keys(obj, (*common_keys, *SIDES), "profile")
    elif schema == PROFILE_SCHEMA_V2 and version == PROFILE_VERSION_V2:
        sides_value = obj.get("active_sides")
        if (
            type(sides_value) is not list
            or not sides_value
            or sides_value
            != [side for side in SIDES if side in sides_value]
            or len(set(sides_value)) != len(sides_value)
        ):
            raise PhysicalMotionGuardError(
                "profile.active_sides must be a canonical non-empty list"
            )
        active_sides = tuple(sides_value)
        _exact_keys(
            obj,
            (*common_keys, "active_sides", *active_sides),
            "profile",
        )
    else:
        raise PhysicalMotionGuardError(
            "profile schema/version must be "
            f"({PROFILE_SCHEMA_V1!r}, {PROFILE_VERSION_V1}) or "
            f"({PROFILE_SCHEMA_V2!r}, {PROFILE_VERSION_V2})"
        )
    if obj["approved"] is not True:
        raise PhysicalMotionGuardError("profile.approved must be exactly true")
    profile_id = obj["profile_id"]
    if type(profile_id) is not str or not _PROFILE_ID.fullmatch(profile_id):
        raise PhysicalMotionGuardError("profile.profile_id is invalid")
    if obj["channel_order"] != list(CANONICAL_CHANNEL_ORDER):
        raise PhysicalMotionGuardError("profile.channel_order is not canonical")
    if obj["raw_scales"] != list(RAW_SCALES):
        raise PhysicalMotionGuardError("profile.raw_scales is not canonical")
    dt_cap_ms = _integer(obj["dt_cap_ms"], "profile.dt_cap_ms", minimum=1)
    if dt_cap_ms > 200:
        raise PhysicalMotionGuardError("profile.dt_cap_ms must be <= 200")
    return PhysicalMotionProfile(
        profile_id=profile_id,
        dt_cap_ms=dt_cap_ms,
        left=(
            _parse_hand_limits(obj["left"], "profile.left")
            if "left" in active_sides
            else None
        ),
        right=(
            _parse_hand_limits(obj["right"], "profile.right")
            if "right" in active_sides
            else None
        ),
        sha256=sha256,
        source_path=source_path,
        schema=schema,
        version=version,
        active_sides=active_sides,
    )


def canonical_profile_bytes(value: Mapping[str, Any]) -> bytes:
    """Return the only accepted byte representation for a profile mapping."""
    try:
        text = json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
            allow_nan=False,
        )
    except (TypeError, ValueError) as exc:
        raise PhysicalMotionGuardError(f"profile is not canonical JSON: {exc}") from exc
    return (text + "\n").encode("ascii")


def write_physical_motion_profile(
    path: str | os.PathLike[str],
    value: Mapping[str, Any],
) -> str:
    """Validate and exclusively create one canonical owner-only profile."""

    target = Path(path)
    if not target.is_absolute() or ".." in target.parts:
        raise PhysicalMotionGuardError(
            "physical motion profile output must be absolute without '..'"
        )
    raw = canonical_profile_bytes(value)
    digest = hashlib.sha256(raw).hexdigest()
    _parse_profile(value, sha256=digest, source_path=str(target))
    expected_uid = os.geteuid()
    try:
        parent = target.parent.lstat()
    except OSError as exc:
        raise PhysicalMotionGuardError(
            f"cannot inspect profile output parent: {exc}"
        ) from exc
    if (
        not stat.S_ISDIR(parent.st_mode)
        or parent.st_uid != expected_uid
        or stat.S_IMODE(parent.st_mode) != 0o700
    ):
        raise PhysicalMotionGuardError(
            "profile output parent must be owner-owned mode 0700"
        )
    flags = (
        os.O_WRONLY
        | os.O_CREAT
        | os.O_EXCL
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_NOFOLLOW", 0)
    )
    descriptor = None
    try:
        descriptor = os.open(target, flags, 0o600)
        os.fchmod(descriptor, 0o600)
        view = memoryview(raw)
        while view:
            written = os.write(descriptor, view)
            if written <= 0:
                raise OSError("short profile write")
            view = view[written:]
        os.fdatasync(descriptor)
    except OSError as exc:
        raise PhysicalMotionGuardError(
            f"cannot exclusively create physical motion profile: {exc}"
        ) from exc
    finally:
        if descriptor is not None:
            os.close(descriptor)
    parent_descriptor = os.open(
        target.parent,
        os.O_RDONLY | getattr(os, "O_DIRECTORY", 0),
    )
    try:
        os.fsync(parent_descriptor)
    finally:
        os.close(parent_descriptor)
    return digest


def load_physical_motion_profile(
    path: str | os.PathLike[str], *, expected_sha256: str
) -> PhysicalMotionProfile:
    """Load one canonical, owner-only profile bound to an expected SHA-256."""
    if type(expected_sha256) is not str or not _SHA256.fullmatch(expected_sha256):
        raise PhysicalMotionGuardError(
            "expected_sha256 must be 64 lowercase hexadecimal characters"
        )
    profile_path = Path(path)
    if not profile_path.is_absolute():
        raise PhysicalMotionGuardError("physical motion profile path must be absolute")
    try:
        parent_stat = profile_path.parent.lstat()
    except OSError as exc:
        raise PhysicalMotionGuardError(
            f"cannot stat physical motion profile: {exc}"
        ) from exc
    expected_uid = os.geteuid()
    if not stat.S_ISDIR(parent_stat.st_mode) or parent_stat.st_uid != expected_uid:
        raise PhysicalMotionGuardError(
            "profile parent must be an owner-owned directory"
        )
    if stat.S_IMODE(parent_stat.st_mode) != 0o700:
        raise PhysicalMotionGuardError(
            "profile parent permissions must be exactly 0700"
        )
    common_flags = (
        os.O_RDONLY
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_NOFOLLOW", 0)
    )
    parent_flags = common_flags | getattr(os, "O_DIRECTORY", 0)
    parent_descriptor: int | None = None
    descriptor: int | None = None
    try:
        parent_descriptor = os.open(profile_path.parent, parent_flags)
        opened_parent_stat = os.fstat(parent_descriptor)
        if (opened_parent_stat.st_dev, opened_parent_stat.st_ino) != (
            parent_stat.st_dev,
            parent_stat.st_ino,
        ):
            raise PhysicalMotionGuardError(
                "profile parent changed while it was opened"
            )
        if (
            not stat.S_ISDIR(opened_parent_stat.st_mode)
            or opened_parent_stat.st_uid != expected_uid
            or stat.S_IMODE(opened_parent_stat.st_mode) != 0o700
        ):
            raise PhysicalMotionGuardError(
                "opened profile parent must remain owner-owned with mode 0700"
            )
        path_stat = os.stat(
            profile_path.name,
            dir_fd=parent_descriptor,
            follow_symlinks=False,
        )
        if not stat.S_ISREG(path_stat.st_mode) or path_stat.st_uid != expected_uid:
            raise PhysicalMotionGuardError(
                "profile must be an owner-owned regular file"
            )
        if stat.S_IMODE(path_stat.st_mode) != 0o600:
            raise PhysicalMotionGuardError(
                "profile permissions must be exactly 0600"
            )
        descriptor = os.open(
            profile_path.name,
            common_flags,
            dir_fd=parent_descriptor,
        )
        opened_stat = os.fstat(descriptor)
        if (opened_stat.st_dev, opened_stat.st_ino) != (
            path_stat.st_dev,
            path_stat.st_ino,
        ):
            raise PhysicalMotionGuardError("profile changed while it was opened")
        if (
            not stat.S_ISREG(opened_stat.st_mode)
            or opened_stat.st_uid != expected_uid
            or stat.S_IMODE(opened_stat.st_mode) != 0o600
        ):
            raise PhysicalMotionGuardError(
                "opened profile must remain owner-owned with mode 0600"
            )
        if opened_stat.st_size > _MAX_PROFILE_BYTES:
            raise PhysicalMotionGuardError("profile exceeds the 64 KiB size limit")
        chunks: list[bytes] = []
        remaining = _MAX_PROFILE_BYTES + 1
        while remaining:
            chunk = os.read(descriptor, min(remaining, 16 * 1024))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        raw = b"".join(chunks)
        final_stat = os.fstat(descriptor)
        if (
            final_stat.st_size != opened_stat.st_size
            or final_stat.st_mtime_ns != opened_stat.st_mtime_ns
            or final_stat.st_ctime_ns != opened_stat.st_ctime_ns
        ):
            raise PhysicalMotionGuardError("profile changed while it was read")
        if (
            not stat.S_ISREG(final_stat.st_mode)
            or final_stat.st_uid != expected_uid
            or stat.S_IMODE(final_stat.st_mode) != 0o600
        ):
            raise PhysicalMotionGuardError(
                "profile ownership or permissions changed while it was read"
            )
        final_parent_stat = os.fstat(parent_descriptor)
        if (
            not stat.S_ISDIR(final_parent_stat.st_mode)
            or final_parent_stat.st_uid != expected_uid
            or stat.S_IMODE(final_parent_stat.st_mode) != 0o700
        ):
            raise PhysicalMotionGuardError(
                "profile parent ownership or permissions changed while it was read"
            )
    except OSError as exc:
        raise PhysicalMotionGuardError(
            f"cannot securely open physical motion profile: {exc}"
        ) from exc
    finally:
        if descriptor is not None:
            os.close(descriptor)
        if parent_descriptor is not None:
            os.close(parent_descriptor)
    if len(raw) > _MAX_PROFILE_BYTES:
        raise PhysicalMotionGuardError("profile exceeds the 64 KiB size limit")
    actual_sha256 = hashlib.sha256(raw).hexdigest()
    if actual_sha256 != expected_sha256:
        raise PhysicalMotionGuardError("physical motion profile SHA-256 mismatch")
    try:
        value = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PhysicalMotionGuardError(f"profile is not valid JSON: {exc}") from exc
    if raw != canonical_profile_bytes(value):
        raise PhysicalMotionGuardError("profile bytes are not canonical JSON")
    return _parse_profile(
        value,
        sha256=actual_sha256,
        source_path=str(profile_path),
    )


@dataclass(slots=True)
class _SideState:
    initialized: bool = False
    command_started: bool = False
    reset_epoch_ns: int | None = None
    last_measurement_ns: int | None = None
    last_applied_ns: int | None = None
    last_limit_ns: int | None = None
    command_raw: RawVector | None = None
    expected_raw: RawVector | None = None
    budget_raw_ns: list[int] | None = None
    overcurrent_samples: list[int] | None = None
    cached_key: Any = None
    cached_requested: RawVector | None = None
    cached_result: RawVector | None = None


class PhysicalMotionGuard:
    """Stateful per-side guard, initialized only from live measurements."""

    def __init__(
        self,
        profile: PhysicalMotionProfile,
        *,
        current_limit_consecutive_samples: int = 1,
    ) -> None:
        if type(profile) is not PhysicalMotionProfile:
            raise PhysicalMotionGuardError("profile must be PhysicalMotionProfile")
        if (
            type(current_limit_consecutive_samples) is not int
            or current_limit_consecutive_samples < 1
        ):
            raise PhysicalMotionGuardError(
                "current_limit_consecutive_samples must be a positive built-in int"
            )
        self.profile = profile
        self.current_limit_consecutive_samples = (
            current_limit_consecutive_samples
        )
        self._state = {side: _SideState() for side in SIDES}

    def _side_state(self, side: str, now_ns: int) -> _SideState:
        if type(now_ns) is not int or now_ns < 0:
            raise PhysicalMotionGuardError("now_ns must be a non-negative built-in int")
        state = self._state.get(side)
        if state is None:
            raise PhysicalMotionGuardError(f"side must be left or right, got {side!r}")
        return state

    @staticmethod
    def _state_vector(value: Any, path: str) -> StateVector:
        if type(value) not in (tuple, list) or len(value) != len(RAW_SCALES):
            raise PhysicalMotionGuardError(f"{path} must contain six integers")
        parsed = tuple(
            _integer(item, f"{path}[{index}]") for index, item in enumerate(value)
        )
        return parsed  # type: ignore[return-value]

    def observe_measurement(
        self,
        side: str,
        *,
        position_raw: Sequence[int],
        current_raw: Sequence[int],
        motor_state: Sequence[int],
        now_ns: int,
        enforce_tracking: bool = True,
    ) -> None:
        state = self._side_state(side, now_ns)
        if type(enforce_tracking) is not bool:
            raise PhysicalMotionGuardError(
                "enforce_tracking must be a built-in bool"
            )
        if state.reset_epoch_ns is not None and now_ns < state.reset_epoch_ns:
            raise PhysicalMotionGuardStaleMeasurement(
                f"{side} measurement predates the reset epoch"
            )
        if (
            state.last_measurement_ns is not None
            and now_ns < state.last_measurement_ns
        ):
            raise PhysicalMotionGuardError(
                f"{side} measurement monotonic clock moved backwards"
            )
        try:
            position = raw_vector(position_raw, f"{side}.position_raw")
        except ValueError as exc:
            raise PhysicalMotionGuardError(str(exc)) from exc
        current = self._state_vector(current_raw, f"{side}.current_raw")
        motor = self._state_vector(motor_state, f"{side}.motor_state")
        limits = self.profile.limits_for(side)
        if state.overcurrent_samples is None:
            state.overcurrent_samples = [0] * len(RAW_SCALES)
        for index, value in enumerate(position):
            if not limits.raw_min[index] <= value <= limits.raw_max[index]:
                raise PhysicalMotionGuardError(
                    f"{side} position[{index}]={value} is outside profile bounds"
                )
            if abs(current[index]) > limits.max_abs_current_raw[index]:
                state.overcurrent_samples[index] += 1
                if (
                    state.overcurrent_samples[index]
                    >= self.current_limit_consecutive_samples
                ):
                    raise PhysicalMotionGuardError(
                        f"{side} current[{index}]={current[index]} exceeds "
                        f"profile limit {limits.max_abs_current_raw[index]} for "
                        f"{state.overcurrent_samples[index]} consecutive samples"
                    )
            else:
                state.overcurrent_samples[index] = 0
            if motor[index] not in limits.allowed_motor_states[index]:
                raise PhysicalMotionGuardError(
                    f"{side} motor_state[{index}]={motor[index]} is not allowed"
                )
            if (
                enforce_tracking
                and state.expected_raw is not None
                and (
                    state.last_applied_ns is None
                    or now_ns >= state.last_applied_ns
                )
                and abs(value - state.expected_raw[index])
                > limits.max_tracking_error_raw[index]
            ):
                raise PhysicalMotionGuardError(
                    f"{side} tracking error[{index}] exceeds profile limit"
                )
        if not state.initialized:
            state.initialized = True
            state.command_raw = position
            state.budget_raw_ns = [0] * len(RAW_SCALES)
            state.last_limit_ns = now_ns
        elif not state.command_started:
            # Before the first command (including after an explicit reset),
            # keep following the live hand instead of a stale startup sample.
            state.command_raw = position
            state.budget_raw_ns = [0] * len(RAW_SCALES)
            state.last_limit_ns = now_ns
        state.last_measurement_ns = now_ns

    def reset_side(self, side: str, *, now_ns: int) -> None:
        """Require a fresh measurement before this side can move again."""
        self.profile.limits_for(side)
        if type(now_ns) is not int or now_ns < 0:
            raise PhysicalMotionGuardError("now_ns must be a non-negative built-in int")
        state = self._state[side]
        previous = state.reset_epoch_ns
        if previous is not None and now_ns < previous:
            raise PhysicalMotionGuardError(
                f"{side} reset monotonic clock moved backwards"
            )
        if state.last_limit_ns is not None and now_ns < state.last_limit_ns:
            raise PhysicalMotionGuardError(
                f"{side} reset monotonic clock moved backwards"
            )
        # Retain the reset epoch so a delayed pre-cancel sample cannot
        # initialize the next actuation generation.
        self._state[side] = _SideState(reset_epoch_ns=now_ns)

    def note_applied(
        self, side: str, *, applied_raw: Sequence[int], now_ns: int
    ) -> None:
        state = self._side_state(side, now_ns)
        if not state.initialized:
            raise PhysicalMotionGuardError(f"{side} guard has no live measurement")
        if state.last_applied_ns is not None and now_ns < state.last_applied_ns:
            raise PhysicalMotionGuardError(
                f"{side} applied monotonic clock moved backwards"
            )
        try:
            applied = raw_vector(applied_raw, f"{side}.applied_raw")
        except ValueError as exc:
            raise PhysicalMotionGuardError(str(exc)) from exc
        limits = self.profile.limits_for(side)
        for index, value in enumerate(applied):
            if not limits.raw_min[index] <= value <= limits.raw_max[index]:
                raise PhysicalMotionGuardError(
                    f"{side} applied_raw[{index}] is outside profile bounds"
                )
        state.expected_raw = applied
        state.last_applied_ns = now_ns
        # The SDK may clip or otherwise return a value different from the
        # request.  Future slew calculations must start from that acknowledged
        # physical target, never from the pre-SDK request.
        state.command_raw = applied
        state.command_started = True
        state.budget_raw_ns = [0] * len(RAW_SCALES)
        state.last_limit_ns = now_ns
        state.cached_key = None
        state.cached_requested = None
        state.cached_result = None

    def limit_target(
        self,
        side: str,
        requested_raw: Sequence[int],
        *,
        now_ns: int,
        command_key: Any,
    ) -> RawVector:
        state = self._side_state(side, now_ns)
        if not state.initialized or state.command_raw is None:
            raise PhysicalMotionGuardError(f"{side} guard has no live measurement")
        if command_key is None:
            raise PhysicalMotionGuardError("command_key must not be None")
        try:
            requested = raw_vector(requested_raw, f"{side}.requested_raw")
        except ValueError as exc:
            raise PhysicalMotionGuardError(str(exc)) from exc
        if state.cached_key == command_key:
            if state.cached_requested != requested:
                raise PhysicalMotionGuardError(
                    f"{side} command key was reused with a different target"
                )
            assert state.cached_result is not None
            return state.cached_result
        limits = self.profile.limits_for(side)
        bounded = tuple(
            min(max(value, limits.raw_min[index]), limits.raw_max[index])
            for index, value in enumerate(requested)
        )
        previous_ns = state.last_limit_ns
        assert previous_ns is not None
        if now_ns < previous_ns:
            raise PhysicalMotionGuardError(
                f"{side} limit monotonic clock moved backwards"
            )
        elapsed_ns = now_ns - previous_ns
        capped_elapsed_ns = min(elapsed_ns, self.profile.dt_cap_ms * 1_000_000)
        if state.budget_raw_ns is None:
            state.budget_raw_ns = [0] * len(RAW_SCALES)
        result: list[int] = []
        for index, (target, baseline, velocity) in enumerate(
            zip(bounded, state.command_raw, limits.max_velocity_raw_per_s)
        ):
            # Cap elapsed time, not the fractional remainder.  The remainder
            # is always kept below one raw unit, so low rates eventually move
            # while a pause can never bank an unbounded jump.
            budget = state.budget_raw_ns[index] + velocity * capped_elapsed_ns
            allowed_step = budget // _NS_PER_SECOND
            delta = target - baseline
            step = min(max(delta, -allowed_step), allowed_step)
            applied = baseline + step
            result.append(applied)
            if applied == target:
                state.budget_raw_ns[index] = 0
            else:
                state.budget_raw_ns[index] = budget - abs(step) * _NS_PER_SECOND
        limited = tuple(result)  # type: ignore[assignment]
        state.command_raw = limited
        state.command_started = True
        state.last_limit_ns = now_ns
        state.cached_key = command_key
        state.cached_requested = requested
        state.cached_result = limited
        return limited

    def has_live_anchor(self, side: str, *, now_ns: int) -> bool:
        """Whether a post-reset motor measurement can anchor a new target."""

        state = self._side_state(side, now_ns)
        return bool(state.initialized and state.command_raw is not None)


__all__ = [
    "PROFILE_SCHEMA",
    "PROFILE_SCHEMA_V1",
    "PROFILE_SCHEMA_V2",
    "PROFILE_VERSION",
    "PROFILE_VERSION_V1",
    "PROFILE_VERSION_V2",
    "HandMotionLimits",
    "PhysicalMotionGuard",
    "PhysicalMotionGuardError",
    "PhysicalMotionGuardStaleMeasurement",
    "PhysicalMotionProfile",
    "canonical_profile_bytes",
    "load_physical_motion_profile",
    "write_physical_motion_profile",
]
