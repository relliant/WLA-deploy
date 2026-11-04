"""Evidence-first, single-channel commissioning for one physical Revo2 hand.

This module has no body-control dependency.  It starts from a verified live
measurement, moves one channel by at most ten percent of its raw range,
requires an applied acknowledgement and readback, returns to the measured
start, and measures the bounded stop/readback latency.  Importing it has no
hardware side effect.
"""

from __future__ import annotations

import asyncio
from dataclasses import asdict, dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import time
from typing import Any, Awaitable, Callable, Mapping, Protocol, Sequence

from .physical_motion_guard import (
    PhysicalMotionGuard,
    PhysicalMotionProfile,
)
from .safety import MOVE_DURATION_MAX_MS, MOVE_DURATION_MIN_MS
from .sonic_contract import CANONICAL_CHANNEL_ORDER, RAW_SCALES, raw_vector


COMMISSIONING_EVENT_SCHEMA = "revo2.single_hand_commissioning_event.v1"
COMMISSIONING_SUMMARY_SCHEMA = "revo2.single_hand_commissioning_summary.v1"
COMMISSIONING_CONFIG_SCHEMA = "revo2.single_hand_commissioning_config.v1"
MAX_COMMISSION_DELTA_RAW = 100
MAX_COMMISSION_RANGE_FRACTION = 10
_RUN_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{7,127}\Z")
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_COMMIT = re.compile(r"[0-9a-f]{40}\Z")
_EPHEMERAL_TTY = re.compile(r"/dev/tty(?:USB|ACM|XRUSB)\d+\Z")


class SingleHandCommissioningError(RuntimeError):
    """A commissioning invariant failed before approval could be produced."""


class CommissioningHand(Protocol):
    async def read_state(self) -> Any: ...

    async def move(
        self,
        positions: Sequence[int],
        durations_ms: Sequence[int],
        min_ms: int = MOVE_DURATION_MIN_MS,
        max_ms: int = MOVE_DURATION_MAX_MS,
    ) -> Any: ...

    async def stop(self) -> None: ...


def _exact_mapping(value: Any, expected: set[str], path: str) -> dict[str, Any]:
    if type(value) is not dict:
        raise SingleHandCommissioningError(f"{path} must be a JSON object")
    if set(value) != expected:
        raise SingleHandCommissioningError(
            f"{path} fields mismatch: "
            f"missing={sorted(expected - set(value))}, "
            f"unknown={sorted(set(value) - expected)}"
        )
    return value


def _text(value: Any, path: str) -> str:
    if (
        type(value) is not str
        or not value
        or "\x00" in value
        or "\n" in value
        or "\r" in value
    ):
        raise SingleHandCommissioningError(f"{path} must be a non-empty string")
    return value


def _absolute_path(value: Any, path: str) -> str:
    text = _text(value, path)
    target = Path(text)
    if not target.is_absolute() or ".." in target.parts:
        raise SingleHandCommissioningError(
            f"{path} must be absolute without '..'"
        )
    return text


def _lower_hex4(value: Any, path: str) -> str:
    text = _text(value, path).lower()
    if not re.fullmatch(r"[0-9a-f]{4}", text):
        raise SingleHandCommissioningError(
            f"{path} must contain four hexadecimal digits"
        )
    return text


@dataclass(frozen=True, slots=True)
class SingleHandCommissioningRunConfig:
    revo2_root: str
    expected_revo2_commit: str
    port: str
    adapter_serial: str
    adapter_id_path: str
    adapter_vid: str
    adapter_pid: str
    hand_serial: str
    hardware_type: str
    baudrate: int
    slave_id: int
    physical_safety_profile: str
    physical_safety_profile_sha256: str
    motion: SingleHandCommissioningConfig
    evidence_dir: Path


def parse_single_hand_commissioning_run_config(
    value: Any,
) -> SingleHandCommissioningRunConfig:
    document = _exact_mapping(
        value,
        {
            "schema",
            "run_id",
            "code",
            "hand",
            "motion_profile",
            "probe",
            "evidence_dir",
        },
        "commissioning config",
    )
    if document["schema"] != COMMISSIONING_CONFIG_SCHEMA:
        raise SingleHandCommissioningError(
            "commissioning config schema is unsupported"
        )
    code = _exact_mapping(
        document["code"],
        {"revo2_root", "expected_revo2_commit"},
        "commissioning config.code",
    )
    revo2_root = _absolute_path(
        code["revo2_root"], "commissioning config.code.revo2_root"
    )
    expected_commit = _text(
        code["expected_revo2_commit"],
        "commissioning config.code.expected_revo2_commit",
    )
    if not _COMMIT.fullmatch(expected_commit):
        raise SingleHandCommissioningError(
            "commissioning config expected_revo2_commit is invalid"
        )
    hand = _exact_mapping(
        document["hand"],
        {
            "side",
            "port",
            "adapter_serial",
            "adapter_id_path",
            "adapter_vid",
            "adapter_pid",
            "hand_serial",
            "hardware_type",
            "baudrate",
            "slave_id",
        },
        "commissioning config.hand",
    )
    side = hand["side"]
    if side not in ("left", "right"):
        raise SingleHandCommissioningError(
            "commissioning config.hand.side must be left or right"
        )
    port = _absolute_path(hand["port"], "commissioning config.hand.port")
    if not port.startswith("/dev/") or _EPHEMERAL_TTY.fullmatch(port):
        raise SingleHandCommissioningError(
            "commissioning config.hand.port must be a stable /dev symlink"
        )
    adapter_serial = hand["adapter_serial"]
    adapter_id_path = hand["adapter_id_path"]
    if type(adapter_serial) is not str or type(adapter_id_path) is not str:
        raise SingleHandCommissioningError(
            "commissioning adapter serial and ID_PATH must be strings"
        )
    if not adapter_serial and not adapter_id_path:
        raise SingleHandCommissioningError(
            "commissioning config requires a stable adapter serial or ID_PATH"
        )
    hand_serial = _text(
        hand["hand_serial"], "commissioning config.hand.hand_serial"
    )
    hardware_type = _text(
        hand["hardware_type"], "commissioning config.hand.hardware_type"
    )
    if hand_serial.startswith("REPLACE_") or hardware_type.startswith("REPLACE_"):
        raise SingleHandCommissioningError(
            "commissioning hand identity still contains a REPLACE placeholder"
        )
    if type(hand["baudrate"]) is not int or hand["baudrate"] != 460800:
        raise SingleHandCommissioningError(
            "commissioning config.hand.baudrate must be 460800"
        )
    if (
        type(hand["slave_id"]) is not int
        or not 1 <= hand["slave_id"] <= 247
    ):
        raise SingleHandCommissioningError(
            "commissioning config.hand.slave_id is invalid"
        )
    profile = _exact_mapping(
        document["motion_profile"],
        {"path", "sha256"},
        "commissioning config.motion_profile",
    )
    profile_sha256 = _text(
        profile["sha256"], "commissioning config.motion_profile.sha256"
    )
    if not _SHA256.fullmatch(profile_sha256):
        raise SingleHandCommissioningError(
            "commissioning motion profile SHA-256 is invalid"
        )
    probe_value = document["probe"]
    probe_fields = {
            "channel",
            "delta_raw",
            "move_duration_ms",
            "max_read_latency_ms",
            "max_ack_latency_ms",
            "max_settle_ms",
            "max_stop_latency_ms",
            "max_abs_speed_raw",
            "max_abs_current_raw",
            "max_tracking_error_raw",
            "poll_interval_ms",
    }
    if type(probe_value) is dict and "hold_position" in probe_value:
        probe_fields.add("hold_position")
    probe = _exact_mapping(
        probe_value,
        probe_fields,
        "commissioning config.probe",
    )
    motion = SingleHandCommissioningConfig(
        run_id=document["run_id"],
        side=side,
        channel=probe["channel"],
        delta_raw=probe["delta_raw"],
        move_duration_ms=probe["move_duration_ms"],
        max_read_latency_ms=probe["max_read_latency_ms"],
        max_ack_latency_ms=probe["max_ack_latency_ms"],
        max_settle_ms=probe["max_settle_ms"],
        max_stop_latency_ms=probe["max_stop_latency_ms"],
        max_abs_speed_raw=_six_ints(
            probe["max_abs_speed_raw"],
            "commissioning config.probe.max_abs_speed_raw",
        ),
        max_abs_current_raw=_six_ints(
            probe["max_abs_current_raw"],
            "commissioning config.probe.max_abs_current_raw",
        ),
        max_tracking_error_raw=_six_ints(
            probe["max_tracking_error_raw"],
            "commissioning config.probe.max_tracking_error_raw",
        ),
        poll_interval_ms=probe["poll_interval_ms"],
        hold_position=probe.get("hold_position", False),
    )
    return SingleHandCommissioningRunConfig(
        revo2_root=revo2_root,
        expected_revo2_commit=expected_commit,
        port=port,
        adapter_serial=adapter_serial,
        adapter_id_path=adapter_id_path,
        adapter_vid=_lower_hex4(
            hand["adapter_vid"], "commissioning config.hand.adapter_vid"
        ),
        adapter_pid=_lower_hex4(
            hand["adapter_pid"], "commissioning config.hand.adapter_pid"
        ),
        hand_serial=hand_serial,
        hardware_type=hardware_type,
        baudrate=hand["baudrate"],
        slave_id=hand["slave_id"],
        physical_safety_profile=_absolute_path(
            profile["path"], "commissioning config.motion_profile.path"
        ),
        physical_safety_profile_sha256=profile_sha256,
        motion=motion,
        evidence_dir=Path(
            _absolute_path(
                document["evidence_dir"],
                "commissioning config.evidence_dir",
            )
        ),
    )


def read_owner_only_json(
    path: str | os.PathLike[str],
    *,
    label: str,
    maximum_bytes: int = 64 * 1024,
) -> tuple[dict[str, Any], str]:
    target = Path(path)
    if not target.is_absolute() or ".." in target.parts:
        raise SingleHandCommissioningError(
            f"{label} path must be absolute without '..'"
        )
    expected_uid = os.geteuid()
    try:
        parent = target.parent.lstat()
        metadata = target.lstat()
    except OSError as exc:
        raise SingleHandCommissioningError(f"cannot inspect {label}: {exc}") from exc
    if (
        not stat.S_ISDIR(parent.st_mode)
        or parent.st_uid != expected_uid
        or stat.S_IMODE(parent.st_mode) != 0o700
    ):
        raise SingleHandCommissioningError(
            f"{label} parent must be owner-owned mode 0700"
        )
    if (
        stat.S_ISLNK(metadata.st_mode)
        or not stat.S_ISREG(metadata.st_mode)
        or metadata.st_uid != expected_uid
        or stat.S_IMODE(metadata.st_mode) != 0o600
    ):
        raise SingleHandCommissioningError(
            f"{label} must be an owner-owned regular mode-0600 file"
        )
    if metadata.st_size > maximum_bytes:
        raise SingleHandCommissioningError(f"{label} exceeds its size limit")
    flags = (
        os.O_RDONLY
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_NOFOLLOW", 0)
    )
    descriptor = None
    try:
        descriptor = os.open(target, flags)
        opened = os.fstat(descriptor)
        if (
            (opened.st_dev, opened.st_ino)
            != (metadata.st_dev, metadata.st_ino)
            or opened.st_uid != expected_uid
            or stat.S_IMODE(opened.st_mode) != 0o600
        ):
            raise SingleHandCommissioningError(
                f"{label} changed while opening"
            )
        chunks: list[bytes] = []
        remaining = maximum_bytes + 1
        while remaining:
            chunk = os.read(descriptor, min(remaining, 16 * 1024))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        raw = b"".join(chunks)
        after = os.fstat(descriptor)
        if (
            after.st_size != opened.st_size
            or after.st_mtime_ns != opened.st_mtime_ns
            or after.st_ctime_ns != opened.st_ctime_ns
        ):
            raise SingleHandCommissioningError(
                f"{label} changed while reading"
            )
    except OSError as exc:
        raise SingleHandCommissioningError(f"cannot read {label}: {exc}") from exc
    finally:
        if descriptor is not None:
            os.close(descriptor)
    if len(raw) > maximum_bytes:
        raise SingleHandCommissioningError(f"{label} exceeds its size limit")
    try:
        value = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SingleHandCommissioningError(
            f"{label} is not valid JSON: {exc}"
        ) from exc
    if type(value) is not dict:
        raise SingleHandCommissioningError(f"{label} must contain a JSON object")
    return value, hashlib.sha256(raw).hexdigest()


def _six_ints(
    value: Any, name: str, *, minimum: int | None = 0
) -> tuple[int, ...]:
    if type(value) not in (list, tuple) or len(value) != 6:
        raise SingleHandCommissioningError(f"{name} must contain six integers")
    result = tuple(value)
    if any(
        type(item) is not int
        or (minimum is not None and item < minimum)
        for item in result
    ):
        raise SingleHandCommissioningError(
            f"{name} must contain built-in integers"
            + (f" >= {minimum}" if minimum is not None else "")
        )
    return result


@dataclass(frozen=True, slots=True)
class SingleHandCommissioningConfig:
    run_id: str
    side: str
    channel: str
    delta_raw: int
    move_duration_ms: int
    max_read_latency_ms: int
    max_ack_latency_ms: int
    max_settle_ms: int
    max_stop_latency_ms: int
    max_abs_speed_raw: tuple[int, ...]
    max_abs_current_raw: tuple[int, ...]
    max_tracking_error_raw: tuple[int, ...]
    poll_interval_ms: int = 20
    hold_position: bool = False

    def __post_init__(self) -> None:
        if type(self.run_id) is not str or not _RUN_ID.fullmatch(self.run_id):
            raise SingleHandCommissioningError("run_id is not a safe 8..128 character ID")
        if self.side not in ("left", "right"):
            raise SingleHandCommissioningError("side must be left or right")
        if self.channel not in CANONICAL_CHANNEL_ORDER:
            raise SingleHandCommissioningError(
                "channel must use the canonical Revo2 channel name"
            )
        channel_index = tuple(CANONICAL_CHANNEL_ORDER).index(self.channel)
        channel_max_delta = min(
            MAX_COMMISSION_DELTA_RAW,
            RAW_SCALES[channel_index] // MAX_COMMISSION_RANGE_FRACTION,
        )
        if (
            type(self.delta_raw) is not int
            or self.delta_raw == 0
            or abs(self.delta_raw) > channel_max_delta
        ):
            raise SingleHandCommissioningError(
                f"delta_raw must be non-zero with absolute value <= "
                f"{channel_max_delta} for channel {self.channel!r}"
            )
        if (
            type(self.move_duration_ms) is not int
            or not 1_000 <= self.move_duration_ms <= MOVE_DURATION_MAX_MS
        ):
            raise SingleHandCommissioningError(
                "move_duration_ms must be in "
                f"[1000, {MOVE_DURATION_MAX_MS}]"
            )
        for name, value, maximum in (
            ("max_read_latency_ms", self.max_read_latency_ms, 500),
            ("max_ack_latency_ms", self.max_ack_latency_ms, 2_000),
            ("max_settle_ms", self.max_settle_ms, 5_000),
            ("max_stop_latency_ms", self.max_stop_latency_ms, 2_000),
            ("poll_interval_ms", self.poll_interval_ms, 100),
        ):
            if type(value) is not int or not 1 <= value <= maximum:
                raise SingleHandCommissioningError(
                    f"{name} must be an int in [1, {maximum}]"
                )
        for name in (
            "max_abs_speed_raw",
            "max_abs_current_raw",
            "max_tracking_error_raw",
        ):
            object.__setattr__(
                self,
                name,
                _six_ints(getattr(self, name), name),
            )
        if type(self.hold_position) is not bool:
            raise SingleHandCommissioningError(
                "hold_position must be a built-in bool"
            )


def _canonical_json_bytes(value: Mapping[str, Any]) -> bytes:
    try:
        return (
            json.dumps(
                dict(value),
                allow_nan=False,
                ensure_ascii=True,
                sort_keys=True,
                separators=(",", ":"),
            )
            + "\n"
        ).encode("ascii")
    except (TypeError, ValueError, UnicodeEncodeError) as exc:
        raise SingleHandCommissioningError(
            f"commissioning evidence is not canonical JSON: {exc}"
        ) from exc


class CommissioningEvidenceWriter:
    """Durable no-clobber event log plus one terminal summary."""

    def __init__(
        self,
        output_dir: str | os.PathLike[str],
        *,
        run_id: str,
        wall_time_ns: Callable[[], int] = time.time_ns,
        monotonic_ns: Callable[[], int] = time.monotonic_ns,
    ) -> None:
        path = Path(output_dir)
        if not path.is_absolute() or ".." in path.parts:
            raise SingleHandCommissioningError(
                "evidence output directory must be absolute without '..'"
            )
        try:
            os.mkdir(path, 0o700)
        except OSError as exc:
            raise SingleHandCommissioningError(
                f"cannot exclusively create evidence directory: {exc}"
            ) from exc
        descriptor = None
        try:
            created_metadata = path.lstat()
            descriptor = os.open(
                path,
                os.O_RDONLY
                | getattr(os, "O_DIRECTORY", 0)
                | getattr(os, "O_CLOEXEC", 0)
                | getattr(os, "O_NOFOLLOW", 0),
            )
            opened_metadata = os.fstat(descriptor)
            if (opened_metadata.st_dev, opened_metadata.st_ino) != (
                created_metadata.st_dev,
                created_metadata.st_ino,
            ):
                raise SingleHandCommissioningError(
                    "evidence directory changed while it was opened"
                )
            os.fchmod(descriptor, 0o700)
            metadata = os.fstat(descriptor)
        except OSError as exc:
            raise SingleHandCommissioningError(
                f"cannot securely bind evidence directory: {exc}"
            ) from exc
        finally:
            if descriptor is not None:
                os.close(descriptor)
        if not stat.S_ISDIR(metadata.st_mode) or stat.S_IMODE(metadata.st_mode) != 0o700:
            raise SingleHandCommissioningError(
                "evidence directory must remain mode 0700"
            )
        self.output_dir = path
        self.events_path = path / "events.jsonl"
        self.summary_path = path / "summary.json"
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_CLOEXEC", 0)
        flags |= getattr(os, "O_NOFOLLOW", 0)
        descriptor = os.open(self.events_path, flags, 0o600)
        os.fchmod(descriptor, 0o600)
        self._events = os.fdopen(descriptor, "wb", buffering=0)
        self._run_id = run_id
        self._wall_time_ns = wall_time_ns
        self._monotonic_ns = monotonic_ns
        self._sequence = 0
        self._finalized = False
        self._sync_directory()

    def _sync_directory(self) -> None:
        descriptor = os.open(
            self.output_dir, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
        )
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)

    def append(self, event: str, payload: Mapping[str, Any]) -> None:
        if self._finalized:
            raise SingleHandCommissioningError("evidence writer is finalized")
        if type(event) is not str or not event:
            raise SingleHandCommissioningError("evidence event must be non-empty")
        row = {
            "schema": COMMISSIONING_EVENT_SCHEMA,
            "run_id": self._run_id,
            "sequence": self._sequence,
            "event": event,
            "wall_time_ns": self._wall_time_ns(),
            "monotonic_ns": self._monotonic_ns(),
            "payload": dict(payload),
        }
        self._events.write(_canonical_json_bytes(row))
        os.fdatasync(self._events.fileno())
        self._sequence += 1

    def finalize(self, summary: Mapping[str, Any]) -> dict[str, Any]:
        if self._finalized:
            raise SingleHandCommissioningError("evidence writer is already finalized")
        self._events.close()
        events_raw = self.events_path.read_bytes()
        payload = {
            "schema": COMMISSIONING_SUMMARY_SCHEMA,
            "run_id": self._run_id,
            "event_count": self._sequence,
            "events_path": str(self.events_path),
            "events_sha256": hashlib.sha256(events_raw).hexdigest(),
            **dict(summary),
        }
        raw = _canonical_json_bytes(payload)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_CLOEXEC", 0)
        flags |= getattr(os, "O_NOFOLLOW", 0)
        descriptor = os.open(self.summary_path, flags, 0o600)
        try:
            os.fchmod(descriptor, 0o600)
            view = memoryview(raw)
            while view:
                written = os.write(descriptor, view)
                if written <= 0:
                    raise OSError("short summary write")
                view = view[written:]
            os.fdatasync(descriptor)
        finally:
            os.close(descriptor)
        self._sync_directory()
        self._finalized = True
        return payload

    def close_unfinalized(self) -> None:
        if not self._events.closed:
            self._events.close()


EventCallback = Callable[[str, Mapping[str, Any]], None]
ConfirmCallback = Callable[[Mapping[str, Any]], None]
Sleep = Callable[[float], Awaitable[None]]


def _state_snapshot(state: Any) -> dict[str, tuple[int, ...]]:
    try:
        return {
            "position_raw": raw_vector(tuple(state.positions), "position_raw"),
            "speed_raw": _six_ints(
                tuple(state.speeds), "speed_raw", minimum=None
            ),
            "current_raw": _six_ints(
                tuple(state.currents), "current_raw", minimum=None
            ),
            "motor_state": _six_ints(
                tuple(state.states), "motor_state", minimum=None
            ),
        }
    except (AttributeError, TypeError, ValueError) as exc:
        raise SingleHandCommissioningError(
            f"hand state is missing fixed six-channel data: {exc}"
        ) from exc


async def run_single_hand_commissioning(
    hand: CommissioningHand,
    *,
    config: SingleHandCommissioningConfig,
    profile: PhysicalMotionProfile,
    device_identity: Mapping[str, Any],
    adapter_identity: Mapping[str, Any],
    confirm: ConfirmCallback,
    event: EventCallback,
    clock_ns: Callable[[], int] = time.monotonic_ns,
    sleep: Sleep = asyncio.sleep,
) -> dict[str, Any]:
    """Run one outbound-and-return step after an exact interactive confirmation."""

    if type(profile) is not PhysicalMotionProfile:
        raise SingleHandCommissioningError("profile must be PhysicalMotionProfile")
    if not device_identity or not adapter_identity:
        raise SingleHandCommissioningError(
            "verified device and adapter identities are required"
        )
    limits = profile.limits_for(config.side)
    for index in range(6):
        if config.max_abs_current_raw[index] > limits.max_abs_current_raw[index]:
            raise SingleHandCommissioningError(
                "commissioning current threshold exceeds the safety profile"
            )
        if (
            config.max_tracking_error_raw[index]
            > limits.max_tracking_error_raw[index]
        ):
            raise SingleHandCommissioningError(
                "commissioning tracking threshold exceeds the safety profile"
            )
    guard = PhysicalMotionGuard(profile)
    channel_index = tuple(CANONICAL_CHANNEL_ORDER).index(config.channel)
    read_timeout_s = config.max_read_latency_ms / 1_000.0
    command_baseline: tuple[int, ...] | None = None
    motion_may_be_active = False

    async def read_state(
        stage: str,
        *,
        enforce_tracking: bool = True,
    ) -> tuple[dict[str, tuple[int, ...]], int]:
        started = clock_ns()
        try:
            raw_state = await asyncio.wait_for(
                hand.read_state(), timeout=read_timeout_s
            )
        except asyncio.TimeoutError as exc:
            raise SingleHandCommissioningError(
                f"{stage} measurement read timed out"
            ) from exc
        finished = clock_ns()
        latency_ns = finished - started
        if latency_ns < 0 or latency_ns > config.max_read_latency_ms * 1_000_000:
            raise SingleHandCommissioningError(
                f"{stage} measurement latency exceeded threshold"
            )
        snapshot = _state_snapshot(raw_state)
        for index, (speed, current) in enumerate(
            zip(snapshot["speed_raw"], snapshot["current_raw"])
        ):
            if abs(speed) > config.max_abs_speed_raw[index]:
                raise SingleHandCommissioningError(
                    f"{stage} speed[{index}] exceeds threshold"
                )
            if abs(current) > config.max_abs_current_raw[index]:
                raise SingleHandCommissioningError(
                    f"{stage} current[{index}] exceeds threshold"
                )
        guard.observe_measurement(
            config.side,
            position_raw=snapshot["position_raw"],
            current_raw=snapshot["current_raw"],
            motor_state=snapshot["motor_state"],
            now_ns=finished,
            enforce_tracking=enforce_tracking,
        )
        event(
            "measurement",
            {
                "stage": stage,
                "read_latency_ns": latency_ns,
                **{key: list(value) for key, value in snapshot.items()},
            },
        )
        return snapshot, finished

    async def wait_motion_budget(stage: str) -> None:
        deadline = clock_ns() + profile.dt_cap_ms * 1_000_000
        while clock_ns() < deadline:
            await sleep(config.poll_interval_ms / 1_000.0)
            await read_state(f"{stage}_budget")

    async def move_and_confirm(
        stage: str,
        requested: tuple[int, ...],
    ) -> tuple[int, ...]:
        nonlocal command_baseline, motion_may_be_active
        if command_baseline is None:
            raise SingleHandCommissioningError("motion baseline is unavailable")
        baseline = command_baseline
        delta = abs(requested[channel_index] - baseline[channel_index])
        permitted = (
            limits.max_velocity_raw_per_s[channel_index]
            * config.move_duration_ms
            // 1_000
        )
        if delta > permitted:
            raise SingleHandCommissioningError(
                f"{stage} step exceeds the profile velocity over move duration"
            )
        limited = requested
        changed = [
            index
            for index, (before, after) in enumerate(
                zip(baseline, limited)
            )
            if before != after
        ]
        if any(index != channel_index for index in changed):
            raise SingleHandCommissioningError(
                f"{stage} target changed an unrelated channel"
            )
        if limited[channel_index] == baseline[channel_index]:
            raise SingleHandCommissioningError(
                f"{stage} has no permitted movement under the safety profile"
            )
        event(
            "move_requested",
            {
                "stage": stage,
                "requested_raw": list(requested),
                "guarded_raw": list(limited),
            },
        )
        started = clock_ns()
        # The transport may accept motion even if its acknowledgement is lost.
        motion_may_be_active = True
        try:
            applied_value = await asyncio.wait_for(
                hand.move(
                    limited,
                    (config.move_duration_ms,) * 6,
                    min_ms=MOVE_DURATION_MIN_MS,
                    max_ms=MOVE_DURATION_MAX_MS,
                ),
                timeout=config.max_ack_latency_ms / 1_000.0,
            )
        except asyncio.TimeoutError as exc:
            raise SingleHandCommissioningError(
                f"{stage} Applied ACK timed out"
            ) from exc
        acknowledged = clock_ns()
        ack_latency_ns = acknowledged - started
        if (
            ack_latency_ns < 0
            or ack_latency_ns > config.max_ack_latency_ms * 1_000_000
        ):
            raise SingleHandCommissioningError(
                f"{stage} Applied ACK latency exceeded threshold"
            )
        applied = raw_vector(applied_value, f"{stage}.applied_raw")
        if applied != limited:
            raise SingleHandCommissioningError(
                f"{stage} Applied ACK differs from the guarded target"
            )
        guard.note_applied(
            config.side,
            applied_raw=applied,
            now_ns=acknowledged,
        )
        command_baseline = applied
        event(
            "applied_ack",
            {
                "stage": stage,
                "ack_latency_ns": ack_latency_ns,
                "applied_raw": list(applied),
            },
        )
        settle_deadline = acknowledged + config.max_settle_ms * 1_000_000
        while True:
            snapshot, measured_ns = await read_state(
                f"{stage}_readback",
                enforce_tracking=False,
            )
            tracking = tuple(
                abs(actual - target)
                for actual, target in zip(snapshot["position_raw"], applied)
            )
            if all(
                error <= config.max_tracking_error_raw[index]
                for index, error in enumerate(tracking)
            ):
                event(
                    "readback_accepted",
                    {
                        "stage": stage,
                        "tracking_error_raw": list(tracking),
                        "measurement_monotonic_ns": measured_ns,
                    },
                )
                return applied
            if measured_ns >= settle_deadline:
                raise SingleHandCommissioningError(
                    f"{stage} readback did not settle within threshold"
                )
            await sleep(config.poll_interval_ms / 1_000.0)

    async def run_motion_sequence() -> dict[str, Any]:
        nonlocal command_baseline, motion_may_be_active

        initial, initial_ns = await read_state("initial")
        start_raw = initial["position_raw"]
        command_baseline = start_raw
        requested_out = list(start_raw)
        requested_out[channel_index] += config.delta_raw
        if not (
            limits.raw_min[channel_index]
            <= requested_out[channel_index]
            <= limits.raw_max[channel_index]
        ):
            raise SingleHandCommissioningError(
                "requested tiny step falls outside the approved profile bounds"
            )
        event(
            "ready_for_confirmation",
            {
                "side": config.side,
                "channel": config.channel,
                "delta_raw": config.delta_raw,
                "start_raw": list(start_raw),
                "profile_id": profile.profile_id,
                "device_identity": dict(device_identity),
                "adapter_identity": dict(adapter_identity),
            },
        )
        confirm(
            {
                "run_id": config.run_id,
                "side": config.side,
                "channel": config.channel,
                "delta_raw": config.delta_raw,
                "hold_position": config.hold_position,
            }
        )
        event("operator_confirmed", {"initial_measurement_monotonic_ns": initial_ns})

        await wait_motion_budget("outbound")
        outbound = await move_and_confirm(
            "outbound",
            tuple(requested_out),
        )
        final_target = outbound
        if config.hold_position:
            event("hold_requested", {"target_raw": list(outbound)})
        else:
            await wait_motion_budget("return")
            final_target = await move_and_confirm(
                "return",
                start_raw,
            )

        stop_started = clock_ns()
        try:
            await asyncio.wait_for(
                hand.stop(), timeout=config.max_stop_latency_ms / 1_000.0
            )
        except asyncio.TimeoutError as exc:
            raise SingleHandCommissioningError("stop command timed out") from exc
        stop_deadline = stop_started + config.max_stop_latency_ms * 1_000_000
        while True:
            snapshot, measured_ns = await read_state("stop_readback")
            speed_safe = all(speed == 0 for speed in snapshot["speed_raw"])
            final_tracking = tuple(
                abs(actual - expected)
                for actual, expected in zip(
                    snapshot["position_raw"],
                    final_target,
                )
            )
            final_target_reached = all(
                error <= config.max_tracking_error_raw[index]
                for index, error in enumerate(final_tracking)
            )
            if speed_safe and final_target_reached:
                stop_latency_ns = measured_ns - stop_started
                event(
                    (
                        "hold_position_verified"
                        if config.hold_position
                        else "stop_verified"
                    ),
                    {
                        "stop_latency_ns": stop_latency_ns,
                        "final_target_raw": list(final_target),
                        "final_position_raw": list(snapshot["position_raw"]),
                        "final_speed_raw": list(snapshot["speed_raw"]),
                        "final_tracking_error_raw": list(final_tracking),
                    },
                )
                motion_may_be_active = False
                return {
                    "passed": not config.hold_position,
                    "hold_completed": config.hold_position,
                    "returned_to_start": not config.hold_position,
                    "side": config.side,
                    "channel": config.channel,
                    "delta_raw": config.delta_raw,
                    "start_raw": list(start_raw),
                    "final_target_raw": list(final_target),
                    "final_raw": list(snapshot["position_raw"]),
                    "stop_latency_ns": stop_latency_ns,
                    "profile": {
                        "profile_id": profile.profile_id,
                        "path": profile.source_path,
                        "sha256": profile.sha256,
                    },
                    "device_identity": dict(device_identity),
                    "adapter_identity": dict(adapter_identity),
                    "thresholds": asdict(config),
                }
            if measured_ns >= stop_deadline:
                raise SingleHandCommissioningError(
                    "physical stop readback exceeded the latency threshold"
                )
            await sleep(config.poll_interval_ms / 1_000.0)

    try:
        return await run_motion_sequence()
    except BaseException:
        if motion_may_be_active:
            stop_started = clock_ns()
            try:
                await asyncio.wait_for(
                    hand.stop(),
                    timeout=config.max_stop_latency_ms / 1_000.0,
                )
                payload: dict[str, Any] = {
                    "ok": True,
                    "latency_ns": clock_ns() - stop_started,
                }
            except BaseException as stop_exc:
                payload = {
                    "ok": False,
                    "error": f"{type(stop_exc).__name__}: {stop_exc}",
                }
            try:
                event("defensive_stop_requested", payload)
            except BaseException:
                pass
        raise


__all__ = [
    "COMMISSIONING_EVENT_SCHEMA",
    "COMMISSIONING_CONFIG_SCHEMA",
    "COMMISSIONING_SUMMARY_SCHEMA",
    "CommissioningEvidenceWriter",
    "MAX_COMMISSION_DELTA_RAW",
    "MAX_COMMISSION_RANGE_FRACTION",
    "SingleHandCommissioningConfig",
    "SingleHandCommissioningError",
    "SingleHandCommissioningRunConfig",
    "parse_single_hand_commissioning_run_config",
    "read_owner_only_json",
    "run_single_hand_commissioning",
]
