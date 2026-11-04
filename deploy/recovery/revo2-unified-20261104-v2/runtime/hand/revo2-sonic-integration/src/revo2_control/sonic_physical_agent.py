"""Fail-closed G1 parent runtime for a pinned physical Revo2 topology.

Importing this module never opens a tty, starts a process, binds a socket, or
creates a file.  The command line defaults to a read-only preflight.  Serial
workers and tactile persistence are started only after ``--permit-actuation``.

The parent control loop never performs tactile disk I/O.  A dedicated spawn
process crosses the WAL ``fdatasync`` boundary and only then publishes the
same packet.  A wedged disk therefore cannot prevent command leases from
being revoked by the parent watchdog.
"""

from __future__ import annotations

import argparse
import base64
from collections import OrderedDict
import csv
from dataclasses import dataclass
import hashlib
import importlib.metadata
import io
import json
import multiprocessing
from multiprocessing.context import BaseContext
import os
from pathlib import Path
import platform
import queue
import re
import select
import stat
import subprocess
import sys
import time
from typing import Any, Callable, Mapping, Protocol, Sequence

from . import sonic_contract as _sonic_contract_module
from .sdk_diagnostics import start_diagnostic_writer
from .safety import MOVE_DURATION_MAX_MS, MOVE_DURATION_MIN_MS
from .physical_hand_worker import (
    Applied,
    CancelRequest,
    Cancelled,
    CloseRequest,
    Fault,
    HandEndpointConfig,
    Measurement,
    MoveDropped,
    MoveRequest,
    Ready,
    SpawnedHandWorker,
    TactileSample,
    TransportStatus,
    spawn_hand_worker,
)
from .sonic_agent_state import (
    DualHandAgentState,
    DualHandAgentStateError,
    MotorMeasurement,
)
from .sonic_contract import (
    CANONICAL_SIDE_ORDER,
    COMMAND_SCHEMA,
    COMMAND_SCHEMA_V3,
    ContractError,
    canonical_actuated_sides,
    normalized_to_raw,
    raw_to_normalized,
    validate_tactile,
)
from .sonic_hand_identity import (
    AdapterExpectation,
    TtyIdentity,
    probe_tty_identity,
    verify_distinct_adapters,
)
from .tactile_packets import TactilePacketFactory
from .tactile_wal import TactileWalWriter

VERSION_SCHEMA = "revo2.physical_agent_version.v2"
UNIFIED_EXECUTOR_VERSION = 1
PREFLIGHT_SCHEMA = "revo2.physical_agent_preflight.v1"
PREFLIGHT_SCHEMA_V2 = "revo2.physical_agent_preflight.v2"
PREFLIGHT_SCHEMA_V3 = "revo2.physical_agent_preflight.v3"
READY_SCHEMA = "revo2.physical_agent_ready.v1"
READY_SCHEMA_V2 = "revo2.physical_agent_ready.v2"
READY_SCHEMA_V3 = "revo2.physical_agent_ready.v3"
COMMAND_LEASE_MS = 200
BODY_CONTROL_LEASE_MS = 200
BODY_CONTROL_SOURCE = "sonic_deploy"
WORKER_BUSY_NO_PROGRESS_TIMEOUT_NS = 500_000_000
WORKER_RECOVERING_NO_PROGRESS_TIMEOUT_NS = 5_000_000_000
WORKER_RESTART_RETRY_NS = 500_000_000
PRODUCTION_COMMAND_SOURCE = "glove"
TACTILE_KIND_BY_HARDWARE = {
    "Revo2Basic": "none",
    "Revo2Touch": "touch",
    "Revo2TouchPressure": "pressure",
    "Revo2TouchArrayPressure": "array",
}
_RUN_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{7,127}\Z")
_SAFE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,255}\Z")


class PhysicalAgentError(RuntimeError):
    """Base error for preflight, runtime, transport, or persistence."""


class PhysicalAgentPreflightError(PhysicalAgentError):
    """Read-only production preflight could not prove a required invariant."""


class PhysicalAgentFatal(PhysicalAgentError):
    """The active session was cancelled and must be restarted."""


class PhysicalAgentVersionError(PhysicalAgentError):
    """Installed release provenance is missing or unverifiable."""


def _nonempty(value: Any, name: str) -> str:
    if type(value) is not str or not value:
        raise ValueError(f"{name} must be a non-empty str")
    return value


def _positive_int(value: Any, name: str) -> int:
    if type(value) is not int or value < 1:
        raise ValueError(f"{name} must be a positive built-in int")
    return value


def resolve_tactile_kind(hardware_type: str, requested: str) -> str:
    """Resolve an explicit sensor family; ``auto`` accepts exact known enums."""
    _nonempty(hardware_type, "hardware_type")
    if requested not in ("auto", "none", "touch", "pressure", "array"):
        raise PhysicalAgentPreflightError(f"invalid tactile kind {requested!r}")
    if requested != "auto":
        return requested
    try:
        return TACTILE_KIND_BY_HARDWARE[hardware_type]
    except KeyError as exc:
        raise PhysicalAgentPreflightError(
            "auto tactile routing refuses unknown hardware type "
            f"{hardware_type!r}; choose an explicit tactile kind"
        ) from exc


@dataclass(frozen=True, slots=True)
class HandPreflightConfig:
    side: str
    port: str
    adapter_serial: str
    adapter_id_path: str
    adapter_vid: str
    adapter_pid: str
    hand_serial: str
    hardware_type: str
    tactile_kind: str
    baudrate: int = 460800
    slave_id: int = 127
    move_durations_ms: tuple[int, ...] = (200, 200, 200, 200, 200, 200)
    move_duration_min_ms: int = MOVE_DURATION_MIN_MS

    def __post_init__(self) -> None:
        if self.side not in ("left", "right"):
            raise ValueError("hand side must be left or right")
        if not self.port.startswith("/dev/") or re.fullmatch(
            r"/dev/tty(?:USB|ACM|XRUSB)\d+", self.port
        ):
            raise ValueError(
                "hand tty must be a stable absolute /dev path, not an enumerated tty"
            )
        if not (self.adapter_serial or self.adapter_id_path):
            raise ValueError(f"{self.side} adapter requires serial or ID_PATH identity")
        for name in (
            "adapter_serial",
            "adapter_id_path",
            "adapter_vid",
            "adapter_pid",
            "hand_serial",
            "hardware_type",
            "tactile_kind",
        ):
            if type(getattr(self, name)) is not str:
                raise ValueError(f"{name} must be str")
        _nonempty(self.hand_serial, f"{self.side}.hand_serial")
        _nonempty(self.hardware_type, f"{self.side}.hardware_type")
        if not re.fullmatch(r"[0-9A-Fa-f]{4}", self.adapter_vid) or not re.fullmatch(
            r"[0-9A-Fa-f]{4}", self.adapter_pid
        ):
            raise ValueError("adapter VID/PID must be four hex digits")
        _positive_int(self.baudrate, f"{self.side}.baudrate")
        _positive_int(self.slave_id, f"{self.side}.slave_id")
        if self.slave_id > 247:
            raise ValueError("slave_id must be <= 247")
        if (
            type(self.move_duration_min_ms) is not int
            or not 1 <= self.move_duration_min_ms <= MOVE_DURATION_MAX_MS
        ):
            raise ValueError(
                "move_duration_min_ms must be a built-in int in "
                f"[1, {MOVE_DURATION_MAX_MS}]"
            )
        if (
            type(self.move_durations_ms) not in (tuple, list)
            or len(self.move_durations_ms) != 6
            or any(
                type(value) is not int
                or not self.move_duration_min_ms <= value <= MOVE_DURATION_MAX_MS
                for value in self.move_durations_ms
            )
        ):
            raise ValueError(
                "move_durations_ms must contain six built-in ints in "
                f"[{self.move_duration_min_ms}, {MOVE_DURATION_MAX_MS}]"
            )
        object.__setattr__(self, "move_durations_ms", tuple(self.move_durations_ms))

    def adapter_expectation(self) -> AdapterExpectation:
        return AdapterExpectation(
            side=self.side,
            port=self.port,
            expected_serial=self.adapter_serial,
            expected_id_path=self.adapter_id_path,
            expected_vid=self.adapter_vid,
            expected_pid=self.adapter_pid,
        )

    def worker_config(self, identity: TtyIdentity) -> HandEndpointConfig:
        return HandEndpointConfig(
            side=self.side,
            port=identity.real_port,
            expected_hand_serial=self.hand_serial,
            expected_hardware_type=self.hardware_type,
            baudrate=self.baudrate,
            slave_id=self.slave_id,
            move_durations_ms=self.move_durations_ms,
            move_duration_min_ms=self.move_duration_min_ms,
            tactile_kind=resolve_tactile_kind(self.hardware_type, self.tactile_kind),
        )


@dataclass(frozen=True, slots=True)
class PhysicalAgentConfig:
    run_id: str
    left: HandPreflightConfig | None
    right: HandPreflightConfig | None
    measurement_max_age_ms: int = 100
    ready_timeout_ms: int = 5_000
    feedback_interval_ms: int = 20
    loop_interval_ms: int = 2
    shutdown_timeout_ms: int = 1_000
    actuated_sides: Sequence[str] = CANONICAL_SIDE_ORDER
    command_schema: str = COMMAND_SCHEMA

    def __post_init__(self) -> None:
        run_id = _nonempty(self.run_id, "run_id")
        if not _RUN_ID.fullmatch(run_id):
            raise ValueError("run_id does not match the physical launcher contract")
        try:
            active = canonical_actuated_sides(
                self.actuated_sides, "actuated_sides"
            )
        except ContractError as exc:
            raise ValueError(str(exc)) from exc
        object.__setattr__(self, "actuated_sides", active)
        if self.command_schema not in (COMMAND_SCHEMA, COMMAND_SCHEMA_V3):
            raise ValueError("command_schema must be revo2.command.v2 or v3")
        if self.command_schema == COMMAND_SCHEMA and active != CANONICAL_SIDE_ORDER:
            raise ValueError("revo2.command.v2 requires both actuated sides")
        for side in CANONICAL_SIDE_ORDER:
            hand = getattr(self, side)
            if side in active:
                if not isinstance(hand, HandPreflightConfig) or hand.side != side:
                    raise ValueError(f"active {side} hand must be configured")
            elif hand is not None:
                raise ValueError(f"inactive {side} hand must not be configured")
        for name in (
            "measurement_max_age_ms",
            "ready_timeout_ms",
            "feedback_interval_ms",
            "loop_interval_ms",
            "shutdown_timeout_ms",
        ):
            _positive_int(getattr(self, name), name)
    def hand(self, side: str) -> HandPreflightConfig:
        if side not in self.actuated_sides:
            raise ValueError(f"side {side!r} is not actuated")
        hand = self.left if side == "left" else self.right
        assert hand is not None
        return hand


def scan_tty_owners(
    identities: Sequence[TtyIdentity], *, proc_root: str | os.PathLike[str] = "/proc"
) -> dict[str, tuple[int, ...]]:
    """Read ``/proc/*/fd`` and report processes that already hold either tty.

    This function never signals or otherwise modifies a process.  Individual
    inaccessible PID directories are skipped because ``hidepid`` is common;
    failure to enumerate the proc root itself fails preflight.
    """
    root = Path(proc_root)
    try:
        pids = tuple(path for path in root.iterdir() if path.name.isdigit())
    except OSError as exc:
        raise PhysicalAgentPreflightError(
            f"cannot enumerate {root} for tty ownership: {exc}"
        ) from exc
    wanted = {identity.device_number: identity.side for identity in identities}
    owners: dict[str, set[int]] = {identity.side: set() for identity in identities}
    own_pid = os.getpid()
    for pid_path in pids:
        pid = int(pid_path.name)
        if pid == own_pid:
            continue
        try:
            descriptors = tuple((pid_path / "fd").iterdir())
        except OSError:
            continue
        for descriptor in descriptors:
            try:
                metadata = descriptor.stat()
            except OSError:
                continue
            if stat.S_ISCHR(metadata.st_mode) and metadata.st_rdev in wanted:
                owners[wanted[metadata.st_rdev]].add(pid)
    return {side: tuple(sorted(values)) for side, values in owners.items()}


@dataclass(frozen=True, slots=True)
class PreflightResult:
    config: PhysicalAgentConfig
    left_identity: TtyIdentity | None
    right_identity: TtyIdentity | None
    tactile_kinds: Mapping[str, str]
    remote_run_dir: str = ""
    feedback_port_free: bool = False
    tactile_port_free: bool = False

    def identity(self, side: str) -> TtyIdentity:
        if side not in self.config.actuated_sides:
            raise PhysicalAgentPreflightError(f"{side} is not an actuated side")
        identity = self.left_identity if side == "left" else self.right_identity
        if identity is None:
            raise PhysicalAgentPreflightError(
                f"preflight omitted the active {side} adapter identity"
            )
        return identity

    def as_packet(self, *, permit_actuation: bool) -> dict[str, Any]:
        if permit_actuation:
            raise PhysicalAgentPreflightError(
                "launcher preflight packet is read-only and cannot permit actuation"
            )

        def side_packet(identity: TtyIdentity) -> dict[str, Any]:
            return {
                "configured_port": identity.configured_port,
                "real_port": identity.real_port,
                "device_number": identity.device_number,
                "adapter_serial": identity.serial,
                "adapter_id_path": identity.id_path,
                "vid": identity.vid,
                "pid": identity.pid,
                "occupied_by": [],
                "identity_valid": True,
            }

        common = {
            "run_id": self.config.run_id,
            "healthy": True,
            "agent_cli_ready": True,
            "feedback_port_free": self.feedback_port_free,
            "tactile_port_free": self.tactile_port_free,
            "remote_run_dir": self.remote_run_dir,
            "run_dir_available": True,
            "paths_created": False,
            "serial_ports_opened": False,
            "network_sockets_opened": False,
            "hand_identity_deferred": True,
            "faults": [],
        }
        if self.config.command_schema == COMMAND_SCHEMA_V3:
            packet = {
                "schema": PREFLIGHT_SCHEMA_V3,
                **common,
                "actuated_sides": list(self.config.actuated_sides),
                "hands": {
                    side: side_packet(self.identity(side))
                    for side in self.config.actuated_sides
                },
            }
        else:
            packet = {
                "schema": PREFLIGHT_SCHEMA,
                **common,
                "left": side_packet(self.identity("left")),
                "right": side_packet(self.identity("right")),
            }
        return packet


@dataclass(frozen=True, slots=True)
class PreflightEnvironment:
    run_dir: str
    tactile_wal_dir: str
    feedback_bind_endpoint: str
    tactile_pub_bind: str

    def __post_init__(self) -> None:
        for name in (
            "run_dir",
            "tactile_wal_dir",
            "feedback_bind_endpoint",
            "tactile_pub_bind",
        ):
            _nonempty(getattr(self, name), name)
        for name in ("run_dir", "tactile_wal_dir"):
            if not Path(getattr(self, name)).is_absolute():
                raise ValueError(f"{name} must be absolute")
        if Path(self.tactile_wal_dir) != Path(self.run_dir) / "tactile":
            raise ValueError("tactile_wal_dir must be RUN_DIR/tactile")


def _endpoint_port(endpoint: str) -> int:
    match = re.fullmatch(
        r"tcp://(?:\*|[^:/]+|\[[0-9A-Fa-f:]+\]):([0-9]{1,5})", endpoint
    )
    if match is None:
        raise PhysicalAgentPreflightError(
            f"only explicit tcp endpoints are supported: {endpoint!r}"
        )
    port = int(match.group(1))
    if not 1 <= port <= 65535:
        raise PhysicalAgentPreflightError(f"invalid TCP port in {endpoint!r}")
    return port


def _listening_tcp_ports(proc_root: str | os.PathLike[str] = "/proc") -> set[int]:
    ports: set[int] = set()
    for name in ("tcp", "tcp6"):
        path = Path(proc_root) / "net" / name
        try:
            lines = path.read_text(encoding="ascii").splitlines()[1:]
        except OSError as exc:
            raise PhysicalAgentPreflightError(
                f"cannot inspect listening TCP ports via {path}: {exc}"
            ) from exc
        for line in lines:
            fields = line.split()
            if len(fields) < 4 or fields[3] != "0A":
                continue
            try:
                ports.add(int(fields[1].rsplit(":", 1)[1], 16))
            except (IndexError, ValueError) as exc:
                raise PhysicalAgentPreflightError(
                    f"malformed kernel TCP table row in {path}"
                ) from exc
    return ports


def _verify_future_run_paths(environment: PreflightEnvironment) -> None:
    run_dir = Path(environment.run_dir)
    tactile_dir = Path(environment.tactile_wal_dir)
    if run_dir.exists() or tactile_dir.exists():
        raise PhysicalAgentPreflightError(
            "run/tactile path already exists; exclusive execution creation required"
        )
    parent = run_dir.parent
    if not parent.is_dir() or not os.access(parent, os.W_OK | os.X_OK):
        raise PhysicalAgentPreflightError(
            f"run directory parent is not writable/searchable: {parent}"
        )


def run_preflight(
    config: PhysicalAgentConfig,
    *,
    environment: PreflightEnvironment | None = None,
    tty_probe: Callable[..., TtyIdentity] = probe_tty_identity,
    owner_scan: (
        Callable[[Sequence[TtyIdentity]], Mapping[str, Sequence[int]]] | None
    ) = None,
    listening_ports: Callable[[], set[int]] = _listening_tcp_ports,
) -> PreflightResult:
    """Perform the complete read-only adapter preflight without serial I/O."""
    identities = {
        side: tty_probe(
            config.hand(side).adapter_expectation(),
            require_stable_identity=True,
        )
        for side in config.actuated_sides
    }
    if config.actuated_sides == CANONICAL_SIDE_ORDER:
        identities["left"], identities["right"] = verify_distinct_adapters(
            identities["left"], identities["right"]
        )
    scanner = owner_scan or scan_tty_owners
    owners = scanner(tuple(identities[side] for side in config.actuated_sides))
    busy = {
        side: tuple(int(pid) for pid in owners.get(side, ()))
        for side in config.actuated_sides
        if owners.get(side)
    }
    if busy:
        detail = ", ".join(
            f"{side} held by pid(s) {','.join(map(str, pids))}"
            for side, pids in busy.items()
        )
        raise PhysicalAgentPreflightError(
            f"configured tty is already open; refusing to kill owners: {detail}"
        )
    kinds = {
        side: resolve_tactile_kind(
            config.hand(side).hardware_type,
            config.hand(side).tactile_kind,
        )
        for side in config.actuated_sides
    }
    if environment is None:
        return PreflightResult(
            config,
            identities.get("left"),
            identities.get("right"),
            kinds,
        )
    _verify_future_run_paths(environment)
    ports = listening_ports()
    feedback_port = _endpoint_port(environment.feedback_bind_endpoint)
    tactile_port = _endpoint_port(environment.tactile_pub_bind)
    if feedback_port == tactile_port:
        raise PhysicalAgentPreflightError(
            "feedback and tactile publishers must use different TCP ports"
        )
    busy = sorted({feedback_port, tactile_port} & ports)
    if busy:
        raise PhysicalAgentPreflightError(
            f"required bind TCP port(s) already listening: {busy}"
        )
    return PreflightResult(
        config,
        identities.get("left"),
        identities.get("right"),
        kinds,
        remote_run_dir=environment.run_dir,
        feedback_port_free=True,
        tactile_port_free=True,
    )


# ---------------------------------------------------------------------------
# Tactile WAL/PUB process


@dataclass(frozen=True, slots=True)
class TactilePersistenceConfig:
    run_id: str
    agent_boot_id: str
    wal_directory: str
    pub_bind: str
    queue_size: int = 128

    def __post_init__(self) -> None:
        for name in ("run_id", "agent_boot_id", "wal_directory", "pub_bind"):
            _nonempty(getattr(self, name), name)
        if not _SAFE_ID.fullmatch(self.run_id):
            raise ValueError("run_id contains unsafe characters")
        _positive_int(self.queue_size, "queue_size")
        directory = Path(self.wal_directory)
        if not directory.is_absolute():
            raise ValueError("tactile WAL directory must be absolute")

    @property
    def wal_path(self) -> Path:
        safe_boot = re.sub(r"[^A-Za-z0-9_.-]", "_", self.agent_boot_id)
        return Path(self.wal_directory) / f"{self.run_id}-{safe_boot}.tactile.wal"


@dataclass(frozen=True, slots=True)
class PersistPacket:
    packet: dict[str, Any]

    def __post_init__(self) -> None:
        if type(self.packet) is not dict:
            raise ValueError("persistence packet must be a built-in dict")


@dataclass(frozen=True, slots=True)
class ClosePersistence:
    reason: str

    def __post_init__(self) -> None:
        _nonempty(self.reason, "persistence close reason")


@dataclass(frozen=True, slots=True)
class PersistenceReady:
    wal_path: str


@dataclass(frozen=True, slots=True)
class PersistenceCommitted:
    wal_sequence: int
    side: str
    modality: str
    sample_seq: int


@dataclass(frozen=True, slots=True)
class PersistenceFault:
    code: str
    detail: str

    def __post_init__(self) -> None:
        _nonempty(self.code, "persistence fault code")
        _nonempty(self.detail, "persistence fault detail")


PersistenceEvent = PersistenceReady | PersistenceCommitted | PersistenceFault


def tactile_persistence_process_main(
    config: TactilePersistenceConfig,
    packet_queue: Any,
    control_queue: Any,
    result_queue: Any,
) -> None:
    """Own the tactile WAL and PUB socket; append always precedes publish."""
    writer = None
    context = None
    publisher = None
    clean_close = False
    try:
        directory = Path(config.wal_directory)
        if not directory.exists() or not directory.is_dir():
            raise PhysicalAgentError(
                f"tactile WAL directory does not exist: {directory}"
            )
        if directory.is_symlink():
            raise PhysicalAgentError("tactile WAL directory must not be a symlink")

        # Runtime dependencies are deliberately imported only in the permitted
        # child process.  Import/preflight remains free of binds and writes.
        import msgpack
        import zmq

        writer = TactileWalWriter(config.wal_path)
        context = zmq.Context()
        publisher = context.socket(zmq.PUB)
        publisher.setsockopt(zmq.LINGER, 0)
        publisher.setsockopt(zmq.SNDHWM, config.queue_size)
        publisher.bind(config.pub_bind)
        result_queue.put(PersistenceReady(str(config.wal_path)))

        closing = False
        while True:
            if not closing:
                try:
                    control = control_queue.get_nowait()
                except queue.Empty:
                    control = None
                if control is not None:
                    if not isinstance(control, ClosePersistence):
                        raise PhysicalAgentError(
                            "persistence control queue contained an invalid request"
                        )
                    closing = True
            try:
                request = packet_queue.get(timeout=0.02)
            except queue.Empty:
                if closing:
                    clean_close = True
                    break
                continue
            if not isinstance(request, PersistPacket):
                raise PhysicalAgentError(
                    "persistence packet queue contained an invalid request"
                )
            packet = request.packet
            checked = validate_tactile(packet)
            position = writer.append(packet)
            # This line is intentionally after append's fdatasync return.
            publisher.send(msgpack.packb(packet, use_bin_type=True), flags=zmq.NOBLOCK)
            result_queue.put(
                PersistenceCommitted(
                    wal_sequence=position.sequence,
                    side=checked.side,
                    modality=checked.modality,
                    sample_seq=checked.sample_seq,
                )
            )
    except BaseException as exc:
        try:
            result_queue.put(
                PersistenceFault(
                    code="tactile_persistence_failed",
                    detail=f"{type(exc).__name__}: {exc}",
                )
            )
        except BaseException:
            pass
    finally:
        if writer is not None:
            try:
                if clean_close:
                    writer.seal()
                writer.close()
            except BaseException as exc:
                try:
                    result_queue.put(
                        PersistenceFault(
                            code="tactile_wal_close_failed",
                            detail=f"{type(exc).__name__}: {exc}",
                        )
                    )
                except BaseException:
                    pass
        if publisher is not None:
            try:
                publisher.close(linger=0)
            except BaseException:
                pass
        if context is not None:
            try:
                context.term()
            except BaseException:
                pass


@dataclass(slots=True)
class SpawnedTactilePersistence:
    config: TactilePersistenceConfig
    process: Any
    packet_queue: Any
    control_queue: Any
    result_queue: Any

    def submit(self, packet: dict[str, Any]) -> None:
        try:
            self.packet_queue.put_nowait(PersistPacket(packet))
        except queue.Full as exc:
            raise PhysicalAgentFatal("tactile persistence queue is full") from exc

    def request_close(self, reason: str) -> None:
        self.control_queue.put_nowait(ClosePersistence(reason))


class _UnavailableProcess:
    """Process-shaped no-op used when tactile startup cannot spawn."""

    @staticmethod
    def is_alive() -> bool:
        return False

    @staticmethod
    def join(_timeout: float) -> None:
        return None

    @staticmethod
    def terminate() -> None:
        return None


class UnavailableTactilePersistence:
    """Sink-shaped local fallback that never performs persistence I/O."""

    def __init__(self, config: TactilePersistenceConfig) -> None:
        self.config = config
        self.process = _UnavailableProcess()
        self.result_queue: queue.Queue[Any] = queue.Queue()

    @staticmethod
    def submit(_packet: dict[str, Any]) -> None:
        raise PhysicalAgentError("tactile persistence is unavailable")

    @staticmethod
    def request_close(_reason: str) -> None:
        return None


def spawn_tactile_persistence(
    config: TactilePersistenceConfig,
    *,
    context: BaseContext | None = None,
) -> SpawnedTactilePersistence:
    ctx = context or multiprocessing.get_context("spawn")
    if ctx.get_start_method() != "spawn":
        raise ValueError("tactile persistence requires multiprocessing spawn")
    packet_queue = ctx.Queue(maxsize=config.queue_size)
    control_queue = ctx.Queue()
    result_queue = ctx.Queue()
    process = ctx.Process(
        target=tactile_persistence_process_main,
        args=(config, packet_queue, control_queue, result_queue),
        name="revo2-tactile-persistence",
        daemon=False,
    )
    process.start()
    return SpawnedTactilePersistence(
        config=config,
        process=process,
        packet_queue=packet_queue,
        control_queue=control_queue,
        result_queue=result_queue,
    )


# ---------------------------------------------------------------------------
# ZMQ transport


class ParentTransport(Protocol):
    def drain_commands(self) -> Sequence[Mapping[str, Any]]: ...

    def send_feedback(self, packet: Mapping[str, Any]) -> None: ...

    def close(self) -> None: ...


class OwnerShutdownRequested(Exception):
    """The owning launcher explicitly requested orderly shutdown."""


class StdinOwnerChannel:
    """Non-blocking lifetime lease tied to the launcher's SSH stdin pipe."""

    def __init__(self, stream: Any = sys.stdin) -> None:
        try:
            self.fd = int(stream.fileno())
        except (AttributeError, OSError, TypeError, ValueError) as exc:
            raise PhysicalAgentError(
                "--owner-stdin requires a real inherited file descriptor"
            ) from exc
        if self.fd < 0:
            raise PhysicalAgentError("owner stdin file descriptor is invalid")
        self.eof = False
        self.pending = b""

    def alive(self) -> bool:
        if self.eof:
            return False
        try:
            readable, _, _ = select.select((self.fd,), (), (), 0.0)
        except (OSError, ValueError) as exc:
            raise PhysicalAgentFatal(
                f"owner stdin poll failed: {type(exc).__name__}: {exc}"
            ) from exc
        if not readable:
            return True
        try:
            payload = os.read(self.fd, 4096)
        except BlockingIOError:
            return True
        except OSError as exc:
            raise PhysicalAgentFatal(
                f"owner stdin read failed: {type(exc).__name__}: {exc}"
            ) from exc
        if payload == b"":
            self.eof = True
            return False
        self.pending += payload
        while b"\n" in self.pending:
            line, self.pending = self.pending.split(b"\n", 1)
            if line == b"shutdown":
                raise OwnerShutdownRequested()
        self.pending = self.pending[-64:]
        return True


class ZmqPhysicalAgentTransport:
    """Latest command/body receivers plus feedback publisher."""

    def __init__(
        self,
        *,
        command_endpoint: str,
        feedback_bind: str,
    ) -> None:
        for name, value in (
            ("command_endpoint", command_endpoint),
            ("feedback_bind", feedback_bind),
        ):
            _nonempty(value, name)
        try:
            import msgpack
            import zmq
        except ImportError as exc:
            raise PhysicalAgentError(
                "physical runtime requires msgpack and pyzmq"
            ) from exc
        self.msgpack = msgpack
        self.zmq = zmq
        self.context = zmq.Context()
        self.command = self.context.socket(zmq.SUB)
        self.command.setsockopt(zmq.LINGER, 0)
        self.command.setsockopt(zmq.SUBSCRIBE, b"")
        self.command.setsockopt(zmq.RCVHWM, 32)
        self.command.connect(command_endpoint)
        self.feedback = self.context.socket(zmq.PUB)
        self.feedback.setsockopt(zmq.LINGER, 0)
        self.feedback.setsockopt(zmq.SNDHWM, 8)
        self.feedback.bind(feedback_bind)
        self._closed = False

    def _recv_single(self, socket: Any) -> bytes:
        payload = socket.recv(flags=self.zmq.NOBLOCK)
        if socket.getsockopt(self.zmq.RCVMORE):
            while socket.getsockopt(self.zmq.RCVMORE):
                socket.recv()
            raise PhysicalAgentError("multipart ZMQ messages are forbidden")
        if type(payload) is not bytes:
            raise PhysicalAgentError("ZMQ payload must be bytes")
        return payload

    def _decode(self, payload: bytes, path: str) -> Mapping[str, Any]:
        try:
            value = self.msgpack.unpackb(payload, raw=False, strict_map_key=True)
        except Exception as exc:
            raise PhysicalAgentError(
                f"{path} msgpack decode failed: {type(exc).__name__}: {exc}"
            ) from exc
        if type(value) is not dict:
            raise PhysicalAgentError(f"{path} payload must decode to a map")
        return value

    def drain_commands(self) -> Sequence[Mapping[str, Any]]:
        commands = []
        for _ in range(256):
            try:
                payload = self._recv_single(self.command)
            except self.zmq.Again:
                return tuple(commands)
            except Exception:
                return tuple(commands)
            try:
                commands.append(self._decode(payload, "command"))
            except PhysicalAgentError:
                continue
        return tuple(commands)

    def send_feedback(self, packet: Mapping[str, Any]) -> None:
        try:
            payload = self.msgpack.packb(dict(packet), use_bin_type=True)
            self.feedback.send(payload, flags=self.zmq.NOBLOCK)
        except Exception:
            # Feedback is observability/acknowledgement. Motor command leases
            # and worker ownership remain local and must not be torn down by a
            # transient PUB/HWM error.
            return

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        for socket in (self.command, self.feedback):
            try:
                socket.close(linger=0)
            except BaseException:
                pass
        try:
            self.context.term()
        except BaseException:
            pass


# ---------------------------------------------------------------------------
# Parent watchdog and state orchestration


class PhysicalAgentRuntime:
    """Hardware-independent parent loop over injected workers/transport/sink."""

    _MAX_EVENTS_PER_QUEUE_PER_STEP = 256
    # Matches the canonical state machine's pending-history safety bound.  At
    # 50 Hz with a 200 ms lease this retains far more than the one SDK call +
    # one latest queued request that can still produce a valid Applied event.
    _MAX_INFLIGHT_HISTORY_PER_SIDE = 256

    def __init__(
        self,
        config: PhysicalAgentConfig,
        *,
        workers: Mapping[str, SpawnedHandWorker],
        tactile_sink: Any,
        transport: ParentTransport,
        calibration_id: str = "none",
        clock_ns: Callable[[], int] = time.monotonic_ns,
        sleep: Callable[[float], None] = time.sleep,
        state: DualHandAgentState | None = None,
        ready_callback: Callable[[Mapping[str, Any]], None] | None = None,
        owner_alive: Callable[[], bool] | None = None,
        tactile_initial_fault: str = "",
        worker_factory: (
            Callable[[HandEndpointConfig], SpawnedHandWorker] | None
        ) = None,
    ) -> None:
        if set(workers) != set(config.actuated_sides):
            raise ValueError("workers must contain exactly the actuated sides")
        self.config = config
        self.workers = dict(workers)
        for side in config.actuated_sides:
            if self.workers[side].config.side != side:
                raise ValueError(f"{side} worker has the wrong side config")
        self.tactile_sink = tactile_sink
        self.transport = transport
        self.worker_factory = worker_factory or spawn_hand_worker
        self.clock_ns = clock_ns
        self.sleep = sleep
        self.state = state or DualHandAgentState(
            require_ready=True,
            actuation_permitted=True,
            measurement_max_age_ms=config.measurement_max_age_ms,
            expected_command_lease_ms=COMMAND_LEASE_MS,
            actuated_sides=config.actuated_sides,
            command_schema=config.command_schema,
        )
        if tuple(self.state.actuated_sides) != tuple(config.actuated_sides):
            raise ValueError("state and runtime actuated sides differ")
        if self.state.command_schema != config.command_schema:
            raise ValueError("state and runtime command schemas differ")
        if not self.state.require_ready:
            raise ValueError("physical state must require hardware readiness")
        self.tactile_factory = TactilePacketFactory(
            agent_boot_id=self.state.agent_boot_id,
            calibration_id=calibration_id,
        )
        self.tactile_wal_path = ""
        self.started_ns = self._now()
        self.next_feedback_ns = self.started_ns
        self.worker_ready = {side: False for side in config.actuated_sides}
        self.transport_state = {
            side: "ready" for side in config.actuated_sides
        }
        self.transport_operation = {side: "connect" for side in config.actuated_sides}
        self.transport_progress_ns = {
            side: self.started_ns for side in config.actuated_sides
        }
        self.worker_restart_not_before_ns = {
            side: 0 for side in config.actuated_sides
        }
        self.worker_replacement_count = {
            side: 0 for side in config.actuated_sides
        }
        self.recovery_epoch_ns: dict[str, int | None] = {
            side: None for side in config.actuated_sides
        }
        self.recovery_ready_pending = {
            side: False for side in config.actuated_sides
        }
        self.sink_ready = False
        self.tactile_runtime_available = True
        self.tactile_fault_reason = ""
        self.tactile_acquisition_health = {
            side: "pending" for side in config.actuated_sides
        }
        self.tactile_acquisition_fault_reason = {
            side: "" for side in config.actuated_sides
        }
        self.next_persistence_sequence = 0
        self.last_cancel_generation = self.state.cancel_generation
        self.pending_cancel: dict[str, tuple[CancelRequest, int, Any] | None] = {
            side: None for side in config.actuated_sides
        }
        self.last_move_key: dict[str, tuple[Any, ...] | None] = {
            side: None for side in config.actuated_sides
        }
        self.inflight: dict[str, OrderedDict[tuple[str, int], tuple[Any, ...]]] = {
            side: OrderedDict() for side in config.actuated_sides
        }
        self.fatal_reason = ""
        self.closed = False
        self.ready_callback = ready_callback
        self.ready_emitted = False
        self.owner_alive = owner_alive or (lambda: True)
        if type(tactile_initial_fault) is not str:
            raise ValueError("tactile_initial_fault must be str")
        if tactile_initial_fault:
            self._disable_tactile(tactile_initial_fault)

    def _now(self) -> int:
        value = self.clock_ns()
        if type(value) is not int or value < 0:
            raise PhysicalAgentFatal("clock returned an invalid monotonic value")
        return value

    @staticmethod
    def _status_best_effort(packet: Mapping[str, Any]) -> None:
        """Emit one observable stdout record without becoming a control dependency."""
        try:
            _json_line(packet, stream=sys.stdout)
        except Exception:
            pass

    @staticmethod
    def _process_alive(owner: Any) -> bool | None:
        """Return confirmed liveness; inspection failure remains unknown."""

        process = owner.process
        try:
            return bool(process.is_alive())
        except BaseException:
            return None

    @staticmethod
    def _get_events(target_queue: Any, limit: int) -> list[Any]:
        """Drain available events without making queue inspection authoritative."""

        events = []
        for _ in range(limit):
            try:
                events.append(target_queue.get_nowait())
            except queue.Empty:
                return events
            except BaseException:
                # Worker liveness and fresh motor measurements provide the
                # positive evidence. A transient queue observer error merely
                # withholds new motion until those signals become available.
                return events
        return events

    def _worker_expectation(self, side: str) -> HandPreflightConfig:
        return self.config.hand(side)

    def _side_state(self, side: str) -> Any:
        return self.state.left if side == "left" else self.state.right

    def _mark_ready_if_complete(self, side: str, now_ns: int) -> None:
        hand = self._side_state(side)
        measurement = hand.measurement
        if not self.worker_ready[side] or measurement is None:
            return
        recovery_epoch_ns = self.recovery_epoch_ns[side]
        if (
            recovery_epoch_ns is not None
            and measurement.measured_agent_monotonic_ns < recovery_epoch_ns
        ):
            # A replacement worker must prove its own measurement.  Do not let
            # the previous process's still-fresh snapshot satisfy READY.
            return
        age_ns = now_ns - measurement.measured_agent_monotonic_ns
        if age_ns < 0 or age_ns >= self.config.measurement_max_age_ms * 1_000_000:
            self._abort(f"{side}_startup_measurement_stale", now_ns)
        self.state.set_side_ready(side, True)

    def _handle_ready(self, source_side: str, event: Ready, now_ns: int) -> None:
        if event.side != source_side:
            self._abort("worker_ready_side_mismatch", now_ns)
        if self.worker_ready[source_side]:
            self._abort(f"duplicate_{source_side}_ready", now_ns)
        identity = dict(event.device_identity)
        expected = self._worker_expectation(source_side)
        if identity.get("serial_number") != expected.hand_serial:
            self._abort(f"{source_side}_ready_serial_mismatch", now_ns)
        if identity.get("hardware_type") != expected.hardware_type:
            self._abort(f"{source_side}_ready_hardware_mismatch", now_ns)
        self.worker_ready[source_side] = True
        self._mark_ready_if_complete(source_side, now_ns)

    def _handle_measurement(
        self, source_side: str, event: Measurement, now_ns: int
    ) -> None:
        if event.side != source_side:
            self._abort("worker_measurement_side_mismatch", now_ns)
        age_ns = now_ns - event.measured_monotonic_ns
        if age_ns < 0:
            self._abort(f"{source_side}_measurement_event_from_future", now_ns)
        if age_ns >= self.config.measurement_max_age_ms * 1_000_000:
            # Queue delivery can briefly lag after a bounded serial retry.
            # Drop one unusable event; sustained feedback loss is still caught
            # by _check_measurements while actuation is enabled.
            return
        measurement = MotorMeasurement.build(
            position_raw=event.position_raw,
            speed_raw=event.speed_raw,
            current_raw=event.current_raw,
            motor_state=event.motor_state,
            measured_agent_monotonic_ns=event.measured_monotonic_ns,
        )
        self.state.set_measurement(source_side, measurement)
        if self.recovery_ready_pending[source_side]:
            epoch_ns = self.recovery_epoch_ns[source_side]
            if epoch_ns is not None and event.measured_monotonic_ns >= epoch_ns:
                self.transport_state[source_side] = "ready"
                self.recovery_epoch_ns[source_side] = None
                self.recovery_ready_pending[source_side] = False
                self.state.set_transport_state(source_side, "ready")
        self._mark_ready_if_complete(source_side, now_ns)

    def _handle_applied(self, source_side: str, event: Applied, now_ns: int) -> None:
        if event.side != source_side:
            self._abort("worker_applied_side_mismatch", now_ns)
        key = (event.session_id, event.seq)
        expected = self.inflight[source_side].get(key)
        if (
            expected is None
            and event.generation <= self.last_cancel_generation
        ):
            # A shutdown can retire the in-flight ledger after the SDK accepted
            # a write but before its worker ACK reaches this process.
            return
        actual = (
            event.generation,
            event.control_frame_index,
            event.deadline_ns,
            event.requested_raw,
        )
        if expected is None or actual != expected:
            self._abort(f"{source_side}_applied_correlation_mismatch", now_ns)
        if event.applied_monotonic_ns > now_ns:
            self._abort(f"{source_side}_applied_timestamp_in_future", now_ns)
        # Preserve the actual SDK acknowledgement before handling a late ACK.
        # ``applied_monotonic_ns`` is sampled only after ``await hand.move()``
        # returns, so it proves when the SDK acknowledgement became visible,
        # not when the device accepted the write.
        self.state.mark_applied(
            source_side,
            event.seq,
            raw_to_normalized(event.applied_raw),
            event.applied_monotonic_ns,
        )
        self.inflight[source_side].pop(key, None)
        if event.applied_monotonic_ns >= event.deadline_ns:
            reason = f"{source_side}_applied_after_deadline"
            self.state.note_transport_reject(reason)
            # A late return only describes SDK latency.  The write did happen;
            # keep the active session and the other side untouched.

    def _handle_cancelled(
        self, source_side: str, event: Cancelled, now_ns: int
    ) -> None:
        if event.side != source_side:
            self._abort("worker_cancelled_side_mismatch", now_ns)
        pending = self.pending_cancel[source_side]
        if pending is None:
            return
        request, submitted_ns, owner = pending
        if owner is not self.workers[source_side]:
            return
        actual = (
            event.generation, event.session_id, event.seq,
            event.control_frame_index, event.deadline_ns,
        )
        expected = (
            request.generation, request.session_id, request.seq,
            request.control_frame_index, request.deadline_ns,
        )
        if (
            actual != expected
            or event.cancelled_monotonic_ns < submitted_ns
            or event.cancelled_monotonic_ns > now_ns
        ):
            return
        self.pending_cancel[source_side] = None
        self._side_state(source_side).cancel_pending = False

    def _handle_move_dropped(
        self, source_side: str, event: MoveDropped, now_ns: int
    ) -> None:
        """Retire one never-written request without faulting motor control."""
        if event.side != source_side:
            self._abort("worker_dropped_move_side_mismatch", now_ns)
        key = (event.session_id, event.seq)
        expected = self.inflight[source_side].get(key)
        if (
            expected is None
            and event.generation <= self.last_cancel_generation
        ):
            return
        actual = (
            event.generation,
            event.control_frame_index,
            event.deadline_ns,
            event.requested_raw,
        )
        if expected is None or actual != expected:
            self._abort(f"{source_side}_dropped_move_correlation_mismatch", now_ns)
        if event.dropped_monotonic_ns > now_ns:
            self._abort(f"{source_side}_dropped_move_timestamp_in_future", now_ns)
        if event.reason != "deadline_expired":
            self._abort(f"{source_side}_dropped_move_reason_invalid", now_ns)

        self.inflight[source_side].pop(key, None)
        move_key = (
            event.generation,
            event.session_id,
            event.seq,
            event.control_frame_index,
            event.deadline_ns,
            event.requested_raw,
        )
        if self.last_move_key[source_side] == move_key:
            self.last_move_key[source_side] = None

    def _expected_modalities(self, side: str) -> tuple[str, ...]:
        kind = self.workers[side].config.tactile_kind
        return {
            "none": (),
            "touch": ("touch",),
            "pressure": ("pressure_summary", "pressure_detail"),
            "array": ("array_pressure",),
        }[kind]

    def _tactile_packet(self, event: TactileSample, now_ns: int) -> dict[str, Any]:
        if event.modality not in self._expected_modalities(event.side):
            raise ContractError(
                f"unexpected {event.side} tactile modality {event.modality!r}"
            )
        if (
            event.hardware_type
            != self.workers[event.side].config.expected_hardware_type
        ):
            raise ContractError("tactile hardware type differs from verified hand")
        if event.sample_monotonic_ns > now_ns:
            raise ContractError("tactile sample timestamp is in the future")
        common = {
            "side": event.side,
            "hardware_type": event.hardware_type,
            "sample_ns": event.sample_monotonic_ns,
            "publish_ns": now_ns,
        }
        if not event.valid:
            return self.tactile_factory.unavailable(
                **common,
                modality=event.modality,
                present=True,
                error=event.error,
            )
        if event.modality == "touch":
            names = ("normal", "tangential", "direction", "proximity", "status")
            raw = {
                name: list(event.values[index * 5 : (index + 1) * 5])
                for index, name in enumerate(names)
            }
            return self.tactile_factory.touch(**common, raw=raw)
        if event.modality in ("pressure_summary", "pressure_detail"):
            return self.tactile_factory.pressure(
                **common,
                modality=event.modality,
                values=event.values,
                data_type=event.data_type,
            )
        if event.modality == "array_pressure":
            return self.tactile_factory.array_pressure(
                **common,
                values_u16=event.values,
                sensor_status=event.sensor_status,
                warmup_complete=event.warmup_complete,
            )
        raise ContractError("unsupported tactile modality")

    def _handle_tactile(
        self, source_side: str, event: TactileSample, now_ns: int
    ) -> None:
        if event.side != source_side:
            self._disable_tactile("worker_tactile_side_mismatch")
            return
        if not self.tactile_runtime_available:
            return
        try:
            packet = self._tactile_packet(event, now_ns)
            validate_tactile(packet)
            # Actual implementation is a non-blocking bounded queue.  The
            # sink process performs fdatasync and PUB in that order.
            self.tactile_sink.submit(packet)
            health = "ready" if packet["valid"] else "degraded"
            reason = packet["error"]
            if (
                self.tactile_acquisition_health[source_side] != health
                or self.tactile_acquisition_fault_reason[source_side] != reason
            ):
                self.tactile_acquisition_health[source_side] = health
                self.tactile_acquisition_fault_reason[source_side] = reason
                self._status_best_effort(
                    {
                        "schema": "revo2.physical_agent_status.v1",
                        "domain": "tactile",
                        "state": health,
                        "side": source_side,
                        "reason": reason,
                        "motor_control_continues": True,
                    }
                )
        except Exception as exc:
            self._disable_tactile(
                f"tactile_enqueue_failed:{type(exc).__name__}:{exc}"
            )

    def _disable_tactile(self, reason: str) -> None:
        """Isolate tactile persistence without changing motor control state."""
        if type(reason) is not str or not reason:
            reason = "tactile_unavailable"
        if not self.tactile_runtime_available:
            return
        self.tactile_runtime_available = False
        self.tactile_fault_reason = reason
        self._status_best_effort(
            {
                "schema": "revo2.physical_agent_status.v1",
                "domain": "tactile",
                "state": "unavailable",
                "reason": reason,
                "motor_control_continues": True,
            }
        )

    def _handle_transport_status(
        self,
        source_side: str,
        event: TransportStatus,
        now_ns: int,
    ) -> None:
        if event.side != source_side:
            self._abort("worker_transport_side_mismatch", now_ns)
        if event.status_monotonic_ns > now_ns:
            self._abort("worker_transport_timestamp_in_future", now_ns)
        self.transport_operation[source_side] = event.operation
        detail = event.operation
        if event.detail:
            detail += f":{event.detail}"

        if event.state == "busy":
            # A reconnect owns the side until fresh feedback is proved.  A
            # nested SDK call must not accidentally downgrade that state.
            if self.transport_state[source_side] != "recovering":
                self.transport_state[source_side] = "busy"
                self.state.set_transport_state(
                    source_side,
                    "busy",
                    reason=detail,
                )
            return

        if event.state == "recovering":
            self.transport_state[source_side] = "recovering"
            self.recovery_epoch_ns[source_side] = event.status_monotonic_ns
            self.recovery_ready_pending[source_side] = False
            self.state.set_transport_state(
                source_side,
                "recovering",
                reason=detail,
            )
            # Anything acknowledged before this status belongs to the suspect
            # connection. Keep accepting the latest glove target in state and
            # resume only after post-reconnect motor feedback.
            self.inflight[source_side].clear()
            self.last_move_key[source_side] = None
            return

        assert event.state == "ready"
        epoch_ns = self.recovery_epoch_ns[source_side]
        if self.transport_state[source_side] == "recovering" and epoch_ns is not None:
            side_state = (
                self.state.left if source_side == "left" else self.state.right
            )
            measurement = side_state.measurement
            if (
                measurement is None
                or measurement.measured_agent_monotonic_ns < epoch_ns
                or now_ns - measurement.measured_agent_monotonic_ns
                >= self.config.measurement_max_age_ms * 1_000_000
            ):
                # READY and measurements share one FIFO, but retain a safe
                # fallback if a custom queue implementation reorders them.
                self.recovery_ready_pending[source_side] = True
                return
        self.transport_state[source_side] = "ready"
        self.recovery_epoch_ns[source_side] = None
        self.recovery_ready_pending[source_side] = False
        self.state.set_transport_state(source_side, "ready")

    def _handle_worker_event(self, source_side: str, event: Any, now_ns: int) -> None:
        if isinstance(event, Ready):
            self._handle_ready(source_side, event, now_ns)
        elif isinstance(event, Measurement):
            self._handle_measurement(source_side, event, now_ns)
        elif isinstance(event, Applied):
            self._handle_applied(source_side, event, now_ns)
        elif isinstance(event, Cancelled):
            self._handle_cancelled(source_side, event, now_ns)
        elif isinstance(event, MoveDropped):
            self._handle_move_dropped(source_side, event, now_ns)
        elif isinstance(event, TactileSample):
            self._handle_tactile(source_side, event, now_ns)
        elif isinstance(event, TransportStatus):
            self._handle_transport_status(source_side, event, now_ns)
        elif isinstance(event, Fault):
            if event.side != source_side:
                self._abort("worker_fault_side_mismatch", now_ns)
            self.state.note_side_fault(source_side, f"{event.code}:{event.detail}")
            self._abort(
                f"{source_side}_worker_fault:{event.code}:{event.detail}",
                now_ns,
            )
        else:
            self._abort(
                f"invalid_{source_side}_worker_event:{type(event).__name__}",
                now_ns,
            )

        if self.transport_state[source_side] in ("busy", "recovering"):
            # Any validated event from this exact worker proves forward
            # progress. A blocked SDK call emits no events and therefore
            # cannot refresh this watchdog.
            self.transport_progress_ns[source_side] = now_ns

    @staticmethod
    def _terminate_owned_worker(
        worker: Any,
        *,
        known_alive: bool,
        timeout_s: float,
    ) -> bool:
        """Stop only the already-owned process object; never discover by PID."""

        process = worker.process
        if known_alive:
            try:
                process.terminate()
            except BaseException:
                return False
        try:
            process.join(timeout_s)
        except BaseException:
            if not known_alive:
                return True
        if not known_alive:
            return True
        try:
            alive = bool(process.is_alive())
        except BaseException:
            alive = True
        if not alive:
            return True
        # A native SDK call may delay or ignore SIGTERM. Escalate only through
        # this exact Process object; never search for or infer a PID.
        kill = getattr(process, "kill", None)
        if not callable(kill):
            return False
        try:
            kill()
            process.join(timeout_s)
            return bool(process.is_alive()) is False
        except BaseException:
            return False

    def _replace_worker(
        self,
        side: str,
        *,
        reason: str,
        now_ns: int,
        known_alive: bool,
    ) -> None:
        """Isolate one unusable serial owner and spawn its exact replacement."""

        old_worker = self.workers[side]
        pending_cancel = self.pending_cancel[side]
        endpoint_config = old_worker.config
        self.inflight[side].clear()
        self.last_move_key[side] = None
        self.worker_ready[side] = False
        side_state = self._side_state(side)
        if side_state.ready:
            self.state.set_side_ready(side, False)
            # Readiness bookkeeping increments the state cancel generation.
            # A local worker replacement must not turn that into a bilateral
            # cancel or body disarm.
            self.last_cancel_generation = self.state.cancel_generation
        self.transport_state[side] = "recovering"
        self.transport_operation[side] = "connect"
        self.transport_progress_ns[side] = now_ns
        self.recovery_epoch_ns[side] = now_ns
        self.recovery_ready_pending[side] = True
        self.state.set_transport_state(side, "recovering", reason=reason)
        if not self.ready_emitted:
            # A replacement during initial bring-up gets its own bounded READY
            # interval rather than inheriting the dead child's deadline.
            self.started_ns = now_ns

        timeout_s = min(self.config.shutdown_timeout_ms / 1000.0, 0.1)
        if not self._terminate_owned_worker(
            old_worker,
            known_alive=known_alive,
            timeout_s=timeout_s,
        ):
            self.worker_restart_not_before_ns[side] = (
                now_ns + WORKER_RESTART_RETRY_NS
            )
            self.state.note_transport_reject(
                f"{side}_worker_termination_unconfirmed"
            )
            return

        try:
            replacement = self.worker_factory(endpoint_config)
        except BaseException as exc:
            self.worker_restart_not_before_ns[side] = (
                now_ns + WORKER_RESTART_RETRY_NS
            )
            failure = (
                f"{side}_worker_restart_failed:"
                f"{type(exc).__name__}:{exc}"
            )
            self.state.note_transport_reject(failure)
            self._status_best_effort(
                {
                    "schema": "revo2.physical_agent_status.v1",
                    "domain": "motor_transport",
                    "state": "worker_restart_failed",
                    "side": side,
                    "reason": failure,
                    "motor_control_continues": True,
                }
            )
            return
        if replacement.config != endpoint_config:
            self._terminate_owned_worker(
                replacement,
                known_alive=True,
                timeout_s=timeout_s,
            )
            self._abort(f"{side}_replacement_worker_config_mismatch", now_ns)

        self.workers[side] = replacement
        if pending_cancel is not None:
            # The old queue belongs to the retired owner. Reissue only this
            # side's actual cancellation and require its new execution time.
            self._submit_side_cancel(side, pending_cancel[0], now_ns)
        self.worker_replacement_count[side] += 1
        self.worker_restart_not_before_ns[side] = 0
        self._status_best_effort(
            {
                "schema": "revo2.physical_agent_status.v1",
                "domain": "motor_transport",
                "state": "worker_restarted",
                "side": side,
                "reason": reason,
                "replacement_count": self.worker_replacement_count[side],
                "motor_control_continues": True,
            }
        )

    def _check_worker_watchdogs(self, now_ns: int) -> None:
        for side in self.config.actuated_sides:
            if now_ns < self.worker_restart_not_before_ns[side]:
                continue
            alive = self._process_alive(self.workers[side])
            if alive is False:
                self._replace_worker(
                    side,
                    reason=f"{side}_worker_died",
                    now_ns=now_ns,
                    known_alive=False,
                )
                continue
            if alive is not True:
                # Observer failure is unknown, not evidence that this process
                # is dead or safe to replace.
                continue
            state = self.transport_state[side]
            timeout_ns = {
                "busy": WORKER_BUSY_NO_PROGRESS_TIMEOUT_NS,
                "recovering": WORKER_RECOVERING_NO_PROGRESS_TIMEOUT_NS,
            }.get(state)
            # A new serial handshake uses the same bounded READY allowance as
            # startup. The ordinary 5 s recovery watchdog can kill modbus_open
            # alone (measured 5.07 s), causing an endless replacement loop.
            if (state in ("busy", "recovering")
                    and self.transport_operation[side] in ("connect", "startup_setup")):
                timeout_ns = self.config.ready_timeout_ms * 1_000_000
            if timeout_ns is None:
                continue
            progress_ns = self.transport_progress_ns[side]
            if now_ns >= progress_ns and now_ns - progress_ns > timeout_ns:
                self._replace_worker(
                    side,
                    reason=f"{side}_worker_{state}_no_progress",
                    now_ns=now_ns,
                    known_alive=True,
                )

    def _handle_persistence_event(self, event: Any, now_ns: int) -> None:
        if not self.tactile_runtime_available:
            return
        if isinstance(event, PersistenceReady):
            if self.sink_ready:
                self._disable_tactile("duplicate_persistence_ready")
                return
            try:
                path = Path(event.wal_path)
                if (
                    not path.is_absolute()
                    or ".." in path.parts
                    or path.suffixes[-2:] != [".tactile", ".wal"]
                ):
                    raise ValueError("invalid_persistence_wal_path")
                expected_path = getattr(
                    getattr(self.tactile_sink, "config", None),
                    "wal_path",
                    None,
                )
                if expected_path is not None and path != expected_path:
                    raise ValueError("persistence_wal_path_mismatch")
            except Exception as exc:
                reason = str(exc) or f"invalid_persistence_ready:{type(exc).__name__}"
                self._disable_tactile(reason)
                return
            self.tactile_wal_path = str(path)
            self.sink_ready = True
        elif isinstance(event, PersistenceCommitted):
            if not self.sink_ready:
                self._disable_tactile("persistence_commit_before_ready")
                return
            if event.wal_sequence != self.next_persistence_sequence:
                self._disable_tactile("persistence_sequence_mismatch")
                return
            self.next_persistence_sequence += 1
        elif isinstance(event, PersistenceFault):
            self._disable_tactile(
                f"persistence_fault:{event.code}:{event.detail}"
            )
        else:
            self._disable_tactile(
                f"invalid_persistence_event:{type(event).__name__}"
            )

    def _submit_side_cancel(
        self, side: str, request: CancelRequest, now_ns: int
    ) -> None:
        self.pending_cancel[side] = (request, now_ns, self.workers[side])
        self._side_state(side).cancel_pending = True
        self.workers[side].submit_control(request)

    def _submit_cancel(self, reason: str, now_ns: int) -> None:
        generation = self.state.cancel_generation
        seq = self.state.guard.last_seq
        if type(seq) is not int or seq < 0:
            seq = 0
        session_id = self.state.session_id or "none"
        request = CancelRequest(
            generation=generation,
            session_id=session_id,
            seq=seq,
            control_frame_index=0,
            deadline_ns=now_ns + COMMAND_LEASE_MS * 1_000_000,
            reason=reason or "state_cancelled",
        )
        for side in self.config.actuated_sides:
            self._submit_side_cancel(side, request, now_ns)
        self.last_cancel_generation = generation
        self.last_move_key = {
            side: None for side in self.config.actuated_sides
        }
        self.inflight = {
            side: OrderedDict() for side in self.config.actuated_sides
        }

    def _dispatch_cancel_if_needed(self, reason: str, now_ns: int) -> None:
        if self.state.cancel_generation == self.last_cancel_generation:
            return
        try:
            self._submit_cancel(reason, now_ns)
        except BaseException as exc:
            self._abort(
                f"worker_control_queue_failed:{type(exc).__name__}:{exc}",
                now_ns,
                try_cancel=False,
            )

    def _dispatch_moves(self, now_ns: int) -> None:
        plan = self.state.apply_plan(now_ns)
        positions = {
            "left": tuple(normalized_to_raw(plan.normalized[:6])),
            "right": tuple(normalized_to_raw(plan.normalized[6:])),
        }
        for side in self.config.actuated_sides:
            apply = getattr(plan, f"apply_{side}")
            seq = getattr(plan, f"{side}_seq")
            frame = getattr(plan, f"{side}_control_frame_index")
            deadline = getattr(plan, f"{side}_deadline_ns")
            if not apply:
                continue
            # A cancel is a worker-acknowledged stop barrier. Never enqueue the
            # new generation until this side confirms SDK stop for generation N.
            if self.pending_cancel[side] is not None:
                continue
            # Keep the first dispatch envelope immutable until its ACK/drop or
            # an explicit cancel/recovery boundary retires it. The command envelope deadline is immutable; re-dispatching would
            # overwrite the envelope its worker will ACK.
            if (plan.session_id, seq) in self.inflight[side]:
                continue
            # Cancel generation N is followed by movement generation N+1; this
            # positively clears the worker's cancellation latch.
            generation = self.state.cancel_generation + 1
            requested_positions = positions[side]
            key = (
                generation,
                plan.session_id,
                seq,
                frame,
                deadline,
                requested_positions,
            )
            if self.last_move_key[side] == key:
                continue
            request = MoveRequest(
                generation=generation,
                session_id=plan.session_id,
                seq=seq,
                control_frame_index=frame,
                deadline_ns=deadline,
                positions_raw=requested_positions,
            )
            try:
                discarded = self.workers[side].submit_move(request)
            except BaseException as exc:
                discarded = 0
                self._abort(
                    f"{side}_motion_queue_failed:{type(exc).__name__}:{exc}",
                    now_ns,
                )
            if discarded:
                # Evicting a superseded target is the intended latest-only
                # behaviour, not lost data -- but it means the serial worker is
                # not keeping up with the glove, and that was previously
                # invisible.  Report it without changing any control decision.
                self._status_best_effort(
                    {
                        "schema": "revo2.physical_agent_status.v1",
                        "domain": "motor",
                        "state": "motion_queue_backlog",
                        "side": side,
                        "superseded_frames": int(discarded),
                    }
                )
            self.last_move_key[side] = key
            self.inflight[side][(plan.session_id, seq)] = (
                generation,
                frame,
                deadline,
                requested_positions,
            )
            self.inflight[side].move_to_end((plan.session_id, seq))
            while len(self.inflight[side]) > self._MAX_INFLIGHT_HISTORY_PER_SIDE:
                self.inflight[side].popitem(last=False)

    def _check_measurements(self, now_ns: int) -> None:
        if self.state.accepted_mode not in ("enable", "hold"):
            # No hand motion is commanded while DISARMED/ARMED. Feedback may
            # recover there without tearing down Pico, camera and exporter.
            return
        for side in self.config.actuated_sides:
            if self.transport_state[side] != "ready":
                # The worker has explicitly bracketed an SDK operation or is
                # reopening the exact verified transport.  It will not accept
                # another move until fresh motor feedback clears this state.
                continue
            side_state = self.state.left if side == "left" else self.state.right
            if not side_state.ready:
                continue
            measurement = side_state.measurement
            if measurement is None:
                # The state machine already suppresses motion until a real
                # measurement arrives.  Absence is not positive evidence of a
                # hardware fault and the worker owns transport recovery.
                continue
            age_ns = now_ns - measurement.measured_agent_monotonic_ns
            if age_ns < 0 or age_ns >= self.config.measurement_max_age_ms * 1_000_000:
                # Motor writes and reads share one serial connection. A valid
                # in-flight write may consume the normal measurement cadence;
                # its existing lease remains the hard upper bound.
                write_within_lease = any(
                    now_ns < expected[2]
                    for expected in self.inflight[side].values()
                )
                if age_ns >= 0 and write_within_lease:
                    continue
                # Freshness is an availability signal, not proof of a hardware
                # fault.  apply_plan() withholds new motion while stale and
                # resumes automatically after the worker publishes a fresh
                # measurement.
                continue

    def _hands_startup_complete(self) -> bool:
        return all(
            (self.state.left if side == "left" else self.state.right).ready
            for side in self.config.actuated_sides
        )

    def _startup_complete(self) -> bool:
        return self._hands_startup_complete() and (
            self.sink_ready or not self.tactile_runtime_available
        )

    def _emit_ready_if_complete(self) -> None:
        if self.ready_emitted or not self._startup_complete():
            return
        tactile_ready = self.sink_ready and self.tactile_runtime_available
        packet = {
            "schema": (
                READY_SCHEMA_V3
                if self.config.command_schema == COMMAND_SCHEMA_V3
                else READY_SCHEMA
            ),
            "run_id": self.config.run_id,
            "agent_boot_id": self.state.agent_boot_id,
            "hands_ready": {
                side: True for side in self.config.actuated_sides
            },
            "tactile_persistence_ready": tactile_ready,
        }
        if self.config.command_schema == COMMAND_SCHEMA_V3:
            packet["actuated_sides"] = list(self.config.actuated_sides)
            packet["tactile_wal_path"] = (
                self.tactile_wal_path if tactile_ready else ""
            )
        if self.ready_callback is not None:
            self.ready_callback(packet)
        self._status_best_effort(
            {
                "schema": "revo2.physical_agent_status.v1",
                "domain": "motor",
                "state": "configured",
                "move_duration_ms": {
                    side: list(self.workers[side].config.move_durations_ms)
                    for side in self.config.actuated_sides
                },
            }
        )
        self.ready_emitted = True

    def _send_feedback_if_due(self, now_ns: int) -> None:
        if now_ns < self.next_feedback_ns:
            return
        # Do not publish unavailable zero placeholders.  The first feedback
        # waits until every configured worker supplied a real measurement.
        if any(
            (self.state.left if side == "left" else self.state.right).measurement
            is None
            for side in self.config.actuated_sides
        ):
            return
        packet = self.state.feedback_packet(now_ns)
        self.transport.send_feedback(packet)
        self.next_feedback_ns = now_ns + self.config.feedback_interval_ms * 1_000_000

    def _abort(self, reason: str, now_ns: int, *, try_cancel: bool = True) -> None:
        if not self.fatal_reason:
            self.fatal_reason = reason
            self.state.note_transport_reject(reason)
            self.state.force_disarm(reason)
        if try_cancel:
            try:
                self._submit_cancel(reason, now_ns)
            except BaseException as exc:
                self.fatal_reason += f";cancel_failed:{type(exc).__name__}:{exc}"
        raise PhysicalAgentFatal(self.fatal_reason)

    def step(self, now_ns: int | None = None) -> None:
        """Execute one bounded watchdog iteration."""
        if self.closed:
            raise PhysicalAgentFatal("runtime is closed")
        live_clock = now_ns is None
        now = self._now() if live_clock else now_ns
        if type(now) is not int or now < 0:
            raise PhysicalAgentFatal("step now_ns must be non-negative int")
        try:
            for side in self.config.actuated_sides:
                for event in self._get_events(
                    self.workers[side].result_queue,
                    self._MAX_EVENTS_PER_QUEUE_PER_STEP,
                ):
                    # A multiprocessing.Queue event can be produced after the
                    # timestamp sampled at the top of this step.  Compare
                    # worker timestamps with a clock read taken after dequeue,
                    # while retaining explicit ``now_ns`` for deterministic
                    # callers and tests.
                    if live_clock:
                        now = self._now()
                    self._handle_worker_event(side, event, now)
            try:
                persistence_events = self._get_events(
                    self.tactile_sink.result_queue,
                    self._MAX_EVENTS_PER_QUEUE_PER_STEP,
                )
            except Exception as exc:
                self._disable_tactile(
                    f"tactile_persistence_result_queue_failed:"
                    f"{type(exc).__name__}:{exc}"
                )
                persistence_events = []
            for event in persistence_events:
                if live_clock:
                    now = self._now()
                self._handle_persistence_event(event, now)

            if live_clock:
                now = self._now()
            self._check_worker_watchdogs(now)
            if self.tactile_runtime_available:
                try:
                    sink_alive = self._process_alive(self.tactile_sink)
                except Exception as exc:
                    self._disable_tactile(
                        "tactile_persistence_process_check_failed:"
                        f"{type(exc).__name__}:{exc}"
                    )
                else:
                    if not sink_alive:
                        self._disable_tactile("tactile_persistence_died")
            try:
                owner_alive = self.owner_alive()
            except OwnerShutdownRequested:
                raise
            except BaseException:
                owner_alive = True
            if owner_alive is False:
                self._abort("launcher_owner_channel_lost", now)

            for command in self.transport.drain_commands():
                try:
                    self.state.ingest(command, now)
                except (
                    ContractError,
                    DualHandAgentStateError,
                    ValueError,
                    TypeError,
                ) as exc:
                    # Process the bounded queue in arrival order: a trailing
                    # malformed/replayed packet cannot erase an earlier legal
                    # target, and rejected packets never refresh its local lease.
                    self.state.note_transport_reject(
                        "command_packet_rejected:"
                        f"{type(exc).__name__}:{exc}"
                    )

            revoked = self.state.revoke_expired_leases(now)
            self._dispatch_cancel_if_needed(
                revoked or self.state.mode_reject_reason or "state_cancelled",
                now,
            )
            self._check_measurements(now)
            if (
                not self.ready_emitted
                and not self._startup_complete()
                and now - self.started_ns >= self.config.ready_timeout_ms * 1_000_000
            ):
                if self._hands_startup_complete() and self.tactile_runtime_available:
                    self._disable_tactile("tactile_persistence_ready_timeout")
                if not self._startup_complete():
                    pending = ",".join(
                        f"{side}:{self.transport_operation[side]}"
                        for side in self.config.actuated_sides if not self.worker_ready[side]
                    )
                    self._abort(f"startup_ready_timeout:{pending or 'feedback'}", now)
            self._emit_ready_if_complete()
            self._dispatch_moves(now)
            self._send_feedback_if_due(now)
        except OwnerShutdownRequested:
            raise
        except PhysicalAgentFatal as exc:
            if self.fatal_reason:
                raise
            self._abort(f"runtime_failed:{exc}", now)
        except (ContractError, DualHandAgentStateError, ValueError, TypeError) as exc:
            self._abort(f"contract_or_state_failed:{type(exc).__name__}:{exc}", now)
        except BaseException as exc:
            self._abort(f"runtime_io_failed:{type(exc).__name__}:{exc}", now)

    def run(self, *, max_steps: int | None = None) -> int:
        steps = 0
        exit_code = 0
        reason = "normal_shutdown"
        try:
            while max_steps is None or steps < max_steps:
                self.step()
                steps += 1
                self.sleep(self.config.loop_interval_ms / 1000.0)
        except OwnerShutdownRequested:
            reason = "owner_requested_shutdown"
        except KeyboardInterrupt:
            exit_code = 130
            reason = "operator_interrupt"
        except PhysicalAgentFatal as exc:
            exit_code = 1
            reason = str(exc)
        finally:
            self.close(reason)
        return exit_code

    @staticmethod
    def _bounded_stop_process(process: Any, timeout_s: float) -> None:
        try:
            process.join(timeout_s)
        except BaseException:
            pass
        try:
            alive = bool(process.is_alive())
        except BaseException:
            alive = True
        if alive:
            try:
                process.terminate()
            except BaseException:
                pass
            try:
                process.join(timeout_s)
            except BaseException:
                pass
            try:
                alive = bool(process.is_alive())
            except BaseException:
                alive = True
            if alive:
                kill = getattr(process, "kill", None)
                if callable(kill):
                    try:
                        kill()
                    except BaseException:
                        pass
                    try:
                        process.join(timeout_s)
                    except BaseException:
                        pass

    def close(self, reason: str = "shutdown") -> None:
        """Cancel, request close, then bounded join/terminate every child."""
        if self.closed:
            return
        self.closed = True
        try:
            now = self._now()
        except BaseException:
            now = time.monotonic_ns()
        if not self.fatal_reason:
            self.state.note_transport_reject(reason)
            self.state.force_disarm(reason)
            try:
                self._submit_cancel(reason, now)
            except BaseException:
                pass
        generation = self.state.cancel_generation + 2
        close_request = CloseRequest(
            generation=generation,
            session_id=self.state.session_id or "none",
            seq=max(self.state.guard.last_seq or 0, 0),
            control_frame_index=0,
            deadline_ns=now + self.config.shutdown_timeout_ms * 1_000_000,
            reason=reason or "shutdown",
        )
        for side in self.config.actuated_sides:
            try:
                self.workers[side].submit_control(close_request)
            except BaseException:
                pass
        try:
            self.tactile_sink.request_close(reason or "shutdown")
        except BaseException:
            pass
        timeout_s = self.config.shutdown_timeout_ms / 1000.0
        for side in self.config.actuated_sides:
            self._bounded_stop_process(self.workers[side].process, timeout_s)
        self._bounded_stop_process(self.tactile_sink.process, timeout_s)
        try:
            self.transport.close()
        except BaseException:
            pass


# ---------------------------------------------------------------------------
# Installed release evidence and CLI


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _sha256_from_archive_info(value: Any) -> str:
    if type(value) is not dict:
        return ""
    hashes = value.get("hashes")
    candidate = ""
    if type(hashes) is dict and type(hashes.get("sha256")) is str:
        candidate = hashes["sha256"].lower()
    legacy = value.get("hash")
    if not candidate and type(legacy) is str and legacy.startswith("sha256="):
        candidate = legacy.split("=", 1)[1].lower()
    if re.fullmatch(r"[0-9a-f]{64}", candidate or ""):
        return candidate
    return ""


def _record_sha256(payload: bytes) -> str:
    encoded = base64.urlsafe_b64encode(hashlib.sha256(payload).digest())
    return encoded.rstrip(b"=").decode("ascii")


def _source_commit_from_distribution(
    distribution: importlib.metadata.Distribution,
) -> tuple[str, str]:
    """Read canonical build evidence only after proving its wheel RECORD hash."""
    installed_files = distribution.files
    if installed_files is None:
        raise PhysicalAgentVersionError("wheel RECORD file list is unavailable")
    candidates: list[tuple[Any, Path]] = []
    for installed_file in installed_files:
        relative = Path(str(installed_file))
        if (
            not relative.is_absolute()
            and ".." not in relative.parts
            and relative.name == "revo2_build_metadata.json"
            and relative.parent.name.endswith(".dist-info")
        ):
            candidates.append((installed_file, relative))
    if len(candidates) != 1:
        raise PhysicalAgentVersionError(
            "wheel RECORD must list exactly one dist-info build metadata file"
        )
    installed_file, relative = candidates[0]
    distribution_root = Path(distribution.locate_file("")).resolve(strict=True)
    metadata_entry = Path(distribution.locate_file(installed_file))
    if metadata_entry.is_symlink() or not stat.S_ISREG(metadata_entry.lstat().st_mode):
        raise PhysicalAgentVersionError("build metadata must be a regular file")
    metadata_path = metadata_entry.resolve(strict=True)
    try:
        metadata_path.relative_to(distribution_root)
    except ValueError as exc:
        raise PhysicalAgentVersionError(
            "build metadata is outside the installed distribution root"
        ) from exc
    raw_metadata = metadata_path.read_bytes()

    record_text = distribution.read_text("RECORD")
    if not record_text:
        raise PhysicalAgentVersionError("installed wheel RECORD is unavailable")
    try:
        record_rows = list(csv.reader(io.StringIO(record_text)))
    except (csv.Error, TypeError) as exc:
        raise PhysicalAgentVersionError(f"invalid wheel RECORD: {exc}") from exc
    matching_rows = [row for row in record_rows if row and row[0] == str(relative)]
    if len(matching_rows) != 1 or len(matching_rows[0]) != 3:
        raise PhysicalAgentVersionError(
            "build metadata must have exactly one complete wheel RECORD row"
        )
    expected_hash = "sha256=" + _record_sha256(raw_metadata)
    if matching_rows[0][1] != expected_hash or matching_rows[0][2] != str(
        len(raw_metadata)
    ):
        raise PhysicalAgentVersionError("build metadata does not match wheel RECORD")

    try:
        payload = json.loads(raw_metadata)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PhysicalAgentVersionError(
            f"invalid revo2_build_metadata.json: {exc}"
        ) from exc
    if type(payload) is not dict or set(payload) != {"schema", "source_commit"}:
        raise PhysicalAgentVersionError(
            "build metadata must contain exactly schema and source_commit"
        )
    canonical = (
        json.dumps(payload, sort_keys=True, separators=(",", ":")) + "\n"
    ).encode()
    if raw_metadata != canonical:
        raise PhysicalAgentVersionError("build metadata must use canonical JSON")
    if payload["schema"] != "revo2.build_metadata.v1":
        raise PhysicalAgentVersionError("unsupported build metadata schema")
    candidate = payload["source_commit"]
    if type(candidate) is not str or not re.fullmatch(r"[0-9a-f]{40}", candidate):
        raise PhysicalAgentVersionError("build metadata source_commit is invalid")
    return candidate, "build_metadata"


def _glibc_version_tuple(value: str) -> tuple[int, ...] | None:
    if type(value) is not str or not re.fullmatch(r"[0-9]+(?:\.[0-9]+)+", value):
        return None
    return tuple(int(part) for part in value.split("."))


def _physical_runtime_evidence() -> dict[str, Any]:
    libc_name, libc_version = platform.libc_ver()
    evidence = {
        "python_implementation": platform.python_implementation(),
        "python_major": sys.version_info.major,
        "python_minor": sys.version_info.minor,
        "machine": platform.machine().lower(),
        "libc_name": libc_name.lower(),
        "glibc_version": libc_version,
    }
    glibc = _glibc_version_tuple(libc_version)
    evidence["physical_runtime_compatible"] = (
        evidence["python_implementation"] == "CPython"
        and evidence["python_major"] == 3
        and evidence["python_minor"] == 10
        and evidence["machine"] == "aarch64"
        and evidence["libc_name"] == "glibc"
        and glibc is not None
        and glibc >= (2, 31)
    )
    return evidence


def _require_physical_runtime(evidence: Mapping[str, Any]) -> None:
    if evidence.get("python_implementation") != "CPython":
        raise PhysicalAgentVersionError(
            "physical runtime requires CPython implementation"
        )
    if (evidence.get("python_major"), evidence.get("python_minor")) != (3, 10):
        raise PhysicalAgentVersionError("physical runtime requires exactly Python 3.10")
    if evidence.get("machine") != "aarch64":
        raise PhysicalAgentVersionError("physical runtime requires aarch64 machine")
    if evidence.get("libc_name") != "glibc":
        raise PhysicalAgentVersionError("physical runtime requires glibc")
    glibc = _glibc_version_tuple(evidence.get("glibc_version", ""))
    if glibc is None or glibc < (2, 31):
        raise PhysicalAgentVersionError(
            "physical runtime requires glibc >= 2.31"
        )
    if evidence.get("physical_runtime_compatible") is not True:
        raise PhysicalAgentVersionError(
            "physical runtime compatibility evidence is inconsistent"
        )


def build_version_packet(
    *, require_physical_runtime: bool = True
) -> dict[str, Any]:
    """Return only provenance that the installed wheel can prove locally.

    The wheel digest is never computed from installed files and is never read
    from this module.  It must be the archive hash recorded by pip in
    ``direct_url.json``.  This avoids the impossible/self-referential design of
    embedding a wheel's own digest inside that wheel.
    """
    if os.environ.get("PYTHONPATH", ""):
        raise PhysicalAgentVersionError(
            "PYTHONPATH must be empty for production module-origin proof"
        )
    try:
        distribution = importlib.metadata.distribution("revo2-control")
    except importlib.metadata.PackageNotFoundError as exc:
        raise PhysicalAgentVersionError(
            "revo2-control distribution metadata is not installed"
        ) from exc
    direct_text = distribution.read_text("direct_url.json")
    if not direct_text:
        raise PhysicalAgentVersionError(
            "installed wheel lacks pip direct_url.json archive evidence"
        )
    try:
        direct_url = json.loads(direct_text)
    except json.JSONDecodeError as exc:
        raise PhysicalAgentVersionError(f"invalid direct_url.json: {exc}") from exc
    if type(direct_url) is not dict:
        raise PhysicalAgentVersionError("direct_url.json must be an object")
    dir_info = direct_url.get("dir_info")
    if type(dir_info) is dict and dir_info.get("editable") is True:
        raise PhysicalAgentVersionError("editable installs are forbidden")
    archive_url = direct_url.get("url")
    if type(archive_url) is not str or not archive_url.split("?", 1)[0].endswith(
        ".whl"
    ):
        raise PhysicalAgentVersionError(
            "direct_url archive evidence does not identify a wheel artifact"
        )
    wheel_sha256 = _sha256_from_archive_info(direct_url.get("archive_info"))
    if not wheel_sha256:
        raise PhysicalAgentVersionError(
            "direct_url.json has no verified sha256 wheel archive hash"
        )
    source_commit, source_commit_evidence = _source_commit_from_distribution(
        distribution
    )
    module_origin = Path(__file__).resolve(strict=True)
    distribution_root = Path(distribution.locate_file("")).resolve(strict=True)
    try:
        module_relative = module_origin.relative_to(distribution_root)
    except ValueError as exc:
        raise PhysicalAgentVersionError(
            "module origin is outside the installed distribution root"
        ) from exc
    contract_origin = Path(_sonic_contract_module.__file__).resolve(strict=True)
    try:
        contract_relative = contract_origin.relative_to(distribution_root)
    except ValueError as exc:
        raise PhysicalAgentVersionError(
            "contract module origin is outside the installed distribution root"
        ) from exc
    installed_files = distribution.files
    if installed_files is None:
        raise PhysicalAgentVersionError("wheel RECORD file list is unavailable")
    recorded = {Path(str(path)) for path in installed_files}
    if module_relative not in recorded or contract_relative not in recorded:
        raise PhysicalAgentVersionError(
            "physical agent or contract module is absent from the wheel RECORD"
        )
    runtime_evidence = _physical_runtime_evidence()
    if require_physical_runtime:
        _require_physical_runtime(runtime_evidence)
    return {
        "schema": VERSION_SCHEMA,
        "agent_version": distribution.version,
        "source_commit": source_commit,
        "wheel_sha256": wheel_sha256,
        "contract_sha256": _sha256_file(contract_origin),
        "module_origin": str(module_origin),
        "install_mode": "wheel",
        "pythonpath_empty": True,
        "wheel_hash_evidence": "direct_url_archive_hash",
        "source_commit_evidence": source_commit_evidence,
        **runtime_evidence,
    }


def _require_cli(args: argparse.Namespace, names: Sequence[str]) -> None:
    missing = [name for name in names if not getattr(args, name)]
    if missing:
        options = ", ".join("--" + name.replace("_", "-") for name in missing)
        raise PhysicalAgentPreflightError(f"missing required options: {options}")


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m revo2_control.sonic_physical_agent",
        description="Fail-closed dual-Revo2 physical agent",
    )
    version_group = parser.add_mutually_exclusive_group()
    version_group.add_argument("--version-json", action="store_true")
    version_group.add_argument(
        "--artifact-version-json", action="store_true", help=argparse.SUPPRESS
    )
    parser.add_argument("--preflight-json", action="store_true")
    parser.add_argument("--no-open-serial", action="store_true")
    parser.add_argument("--permit-actuation", action="store_true")
    parser.add_argument("--owner-stdin", action="store_true")
    parser.add_argument("--run-id")
    parser.add_argument("--run-dir")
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
    parser.add_argument("--command-endpoint")
    parser.add_argument("--expected-command-lease-ms", type=int)
    parser.add_argument(
        "--feedback-bind-endpoint", "--feedback-bind", dest="feedback_bind_endpoint"
    )
    parser.add_argument("--tactile-wal-dir")
    parser.add_argument("--tactile-pub-bind")
    parser.add_argument("--calibration-id", default="none")
    for side in ("left", "right"):
        parser.add_argument(f"--{side}-port", f"--{side}-tty", dest=f"{side}_port")
        parser.add_argument(f"--{side}-adapter-serial", default="")
        parser.add_argument(f"--{side}-adapter-id-path", default="")
        parser.add_argument(f"--{side}-adapter-vid", default="1a86")
        parser.add_argument(f"--{side}-adapter-pid", default="7523")
        parser.add_argument(f"--{side}-hand-serial")
        parser.add_argument(
            f"--{side}-hand-hardware-type",
            f"--{side}-hardware-type",
            dest=f"{side}_hand_hardware_type",
        )
        parser.add_argument(
            f"--{side}-tactile-kind",
            choices=("auto", "none", "touch", "pressure", "array"),
            default="auto",
        )
        parser.add_argument(f"--{side}-baudrate", type=int, default=460800)
        parser.add_argument(f"--{side}-slave-id", type=int, default=127)
    parser.add_argument("--measurement-max-age-ms", type=int, default=100)
    parser.add_argument("--ready-timeout-ms", type=int, default=5000)
    parser.add_argument("--feedback-interval-ms", type=int, default=20)
    parser.add_argument("--loop-interval-ms", type=int, default=2)
    parser.add_argument("--shutdown-timeout-ms", type=int, default=1000)
    parser.add_argument("--tactile-queue-size", type=int, default=128)
    parser.add_argument(
        "--move-duration-ms",
        type=int,
        default=200,
        help=(
            "per-target Revo2 SDK trajectory duration; field launch selects "
            "a responsive value explicitly"
        ),
    )
    return parser


def _hand_from_args(args: argparse.Namespace, side: str) -> HandPreflightConfig:
    def get(suffix: str) -> Any:
        return getattr(args, f"{side}_{suffix}")

    return HandPreflightConfig(
        side=side,
        port=get("port"),
        adapter_serial=get("adapter_serial"),
        adapter_id_path=get("adapter_id_path"),
        adapter_vid=get("adapter_vid"),
        adapter_pid=get("adapter_pid"),
        hand_serial=get("hand_serial"),
        hardware_type=get("hand_hardware_type"),
        tactile_kind=get("tactile_kind"),
        baudrate=get("baudrate"),
        slave_id=get("slave_id"),
        move_durations_ms=(args.move_duration_ms,) * 6,
        move_duration_min_ms=min(MOVE_DURATION_MIN_MS, args.move_duration_ms),
    )


def config_from_args(args: argparse.Namespace) -> PhysicalAgentConfig:
    try:
        actuated_sides = canonical_actuated_sides(
            args.actuated_sides, "actuated_sides"
        )
    except ContractError as exc:
        raise PhysicalAgentPreflightError(str(exc)) from exc
    _require_cli(
        args,
        (
            "run_id",
            "command_endpoint",
            "feedback_bind_endpoint",
            "tactile_wal_dir",
            "tactile_pub_bind",
            "run_dir",
        ),
    )
    for side in actuated_sides:
        _require_cli(
            args,
            (
                f"{side}_port",
                f"{side}_hand_serial",
                f"{side}_hand_hardware_type",
            ),
        )
    for side in CANONICAL_SIDE_ORDER:
        if side in actuated_sides:
            continue
        supplied = [
            option
            for option in (
                "port",
                "adapter_serial",
                "adapter_id_path",
                "hand_serial",
                "hand_hardware_type",
            )
            if getattr(args, f"{side}_{option}")
        ]
        if supplied:
            raise PhysicalAgentPreflightError(
                f"inactive {side} hand has configured identity fields: {supplied}"
            )
    if args.expected_command_lease_ms != COMMAND_LEASE_MS:
        raise PhysicalAgentPreflightError(
            f"expected command lease must be {COMMAND_LEASE_MS} ms"
        )
    if args.feedback_bind_endpoint == args.tactile_pub_bind:
        raise PhysicalAgentPreflightError(
            "feedback and tactile publishers must use distinct bind endpoints"
        )
    for endpoint in (
        args.command_endpoint,
        args.feedback_bind_endpoint,
        args.tactile_pub_bind,
    ):
        _endpoint_port(endpoint)
    _positive_int(args.tactile_queue_size, "tactile_queue_size")
    _nonempty(args.calibration_id, "calibration_id")
    return PhysicalAgentConfig(
        run_id=args.run_id,
        left=(
            _hand_from_args(args, "left")
            if "left" in actuated_sides
            else None
        ),
        right=(
            _hand_from_args(args, "right")
            if "right" in actuated_sides
            else None
        ),
        measurement_max_age_ms=args.measurement_max_age_ms,
        ready_timeout_ms=args.ready_timeout_ms,
        feedback_interval_ms=args.feedback_interval_ms,
        loop_interval_ms=args.loop_interval_ms,
        shutdown_timeout_ms=args.shutdown_timeout_ms,
        actuated_sides=actuated_sides,
        command_schema=args.command_schema,
    )


def preflight_environment_from_args(args: argparse.Namespace) -> PreflightEnvironment:
    return PreflightEnvironment(
        run_dir=args.run_dir,
        tactile_wal_dir=args.tactile_wal_dir,
        feedback_bind_endpoint=args.feedback_bind_endpoint,
        tactile_pub_bind=args.tactile_pub_bind,
    )


def _secure_created_runtime_directory(path: Path) -> None:
    created_metadata = path.lstat()
    descriptor = os.open(
        path,
        os.O_RDONLY
        | getattr(os, "O_DIRECTORY", 0)
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_NOFOLLOW", 0),
    )
    try:
        opened_metadata = os.fstat(descriptor)
        if (opened_metadata.st_dev, opened_metadata.st_ino) != (
            created_metadata.st_dev,
            created_metadata.st_ino,
        ):
            raise PhysicalAgentError(
                f"runtime directory changed while it was opened: {path}"
            )
        os.fchmod(descriptor, 0o700)
        metadata = os.fstat(descriptor)
        if (
            not stat.S_ISDIR(metadata.st_mode)
            or stat.S_IMODE(metadata.st_mode) != 0o700
        ):
            raise PhysicalAgentError(
                f"runtime directory mode is not 0700: {path}"
            )
    finally:
        os.close(descriptor)


def _create_motor_runtime_directory(environment: PreflightEnvironment) -> None:
    """Claim only the per-run directory after tactile storage failed."""
    run_dir = Path(environment.run_dir)
    created = False
    try:
        os.mkdir(run_dir, 0o700)
        created = True
        _secure_created_runtime_directory(run_dir)
    except BaseException:
        if created:
            try:
                os.rmdir(run_dir)
            except OSError:
                pass
        raise


def create_runtime_directories(environment: PreflightEnvironment) -> None:
    """Atomically claim the new run path at the actuation transition."""
    run_dir = Path(environment.run_dir)
    tactile_dir = Path(environment.tactile_wal_dir)
    created_run = False
    created_tactile = False

    try:
        os.mkdir(run_dir, 0o700)
        created_run = True
        _secure_created_runtime_directory(run_dir)
        os.mkdir(tactile_dir, 0o700)
        created_tactile = True
        _secure_created_runtime_directory(tactile_dir)
    except BaseException:
        if created_tactile:
            try:
                os.rmdir(tactile_dir)
            except OSError:
                pass
        if created_run:
            try:
                os.rmdir(run_dir)
            except OSError:
                pass
        raise


def _json_line(packet: Mapping[str, Any], *, stream: Any = sys.stdout) -> None:
    stream.write(json.dumps(dict(packet), sort_keys=True, separators=(",", ":")) + "\n")
    stream.flush()


def _cleanup_partial(
    workers: Mapping[str, SpawnedHandWorker],
    sink: SpawnedTactilePersistence | UnavailableTactilePersistence | None,
    transport: ZmqPhysicalAgentTransport | None,
) -> None:
    deadline = time.monotonic_ns() + 1_000_000_000
    close_request = CloseRequest(
        generation=0,
        session_id="startup_abort",
        seq=0,
        control_frame_index=0,
        deadline_ns=deadline,
        reason="startup_abort",
    )
    for worker in workers.values():
        try:
            worker.submit_control(close_request)
        except BaseException:
            pass
    if sink is not None:
        try:
            sink.request_close("startup_abort")
        except BaseException:
            pass
    for worker in workers.values():
        PhysicalAgentRuntime._bounded_stop_process(worker.process, 1.0)
    if sink is not None:
        PhysicalAgentRuntime._bounded_stop_process(sink.process, 1.0)
    if transport is not None:
        transport.close()


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    if args.version_json or args.artifact_version_json:
        try:
            _json_line(
                build_version_packet(
                    require_physical_runtime=not args.artifact_version_json
                )
            )
            return 0
        except BaseException as exc:
            _json_line(
                {
                    "schema": VERSION_SCHEMA,
                    "ok": False,
                    "error": f"{type(exc).__name__}: {exc}",
                },
                stream=sys.stderr,
            )
            return 2

    workers: dict[str, SpawnedHandWorker] = {}
    sink = None
    transport = None
    diagnostics = None
    try:
        _require_physical_runtime(_physical_runtime_evidence())
        if args.permit_actuation and (args.no_open_serial or args.preflight_json):
            raise PhysicalAgentPreflightError(
                "--permit-actuation cannot be combined with read-only preflight flags"
            )
        if args.no_open_serial != args.preflight_json:
            raise PhysicalAgentPreflightError(
                "--preflight-json and --no-open-serial must be supplied together"
            )
        if args.permit_actuation != args.owner_stdin:
            raise PhysicalAgentPreflightError(
                "--permit-actuation and --owner-stdin must be supplied together"
            )
        config = config_from_args(args)
        environment = preflight_environment_from_args(args)
        preflight = run_preflight(config, environment=environment)
        _json_line(preflight.as_packet(permit_actuation=False))
        if not args.permit_actuation:
            return 0

        owner_channel = StdinOwnerChannel()
        state = DualHandAgentState(
            require_ready=True,
            actuation_permitted=True,
            measurement_max_age_ms=config.measurement_max_age_ms,
            expected_command_lease_ms=COMMAND_LEASE_MS,
            actuated_sides=config.actuated_sides,
            command_schema=config.command_schema,
        )
        context = multiprocessing.get_context("spawn")

        def worker_factory(
            endpoint_config: HandEndpointConfig,
        ) -> SpawnedHandWorker:
            worker = spawn_hand_worker(
                endpoint_config, context=context,
                diagnostic_queue=diagnostics.queue if diagnostics is not None else None,
            )
            if diagnostics is not None:
                diagnostics.expect_worker()
            return worker

        transport = ZmqPhysicalAgentTransport(
            command_endpoint=args.command_endpoint,
            feedback_bind=args.feedback_bind_endpoint,
        )
        persistence_config = TactilePersistenceConfig(
            run_id=config.run_id,
            agent_boot_id=state.agent_boot_id,
            wal_directory=environment.tactile_wal_dir,
            pub_bind=args.tactile_pub_bind,
            queue_size=args.tactile_queue_size,
        )
        tactile_initial_fault = ""
        try:
            create_runtime_directories(environment)
        except Exception as exc:
            # The full claim is atomic.  Only a tactile subdirectory failure is
            # degradable: independently claiming the run directory must still
            # succeed, otherwise preserve the original hard startup boundary.
            _create_motor_runtime_directory(environment)
            tactile_initial_fault = (
                "tactile_runtime_directory_failed:"
                f"{type(exc).__name__}:{exc}"
            )
            sink = UnavailableTactilePersistence(persistence_config)
        else:
            try:
                sink = spawn_tactile_persistence(
                    persistence_config,
                    context=context,
                )
            except Exception as exc:
                tactile_initial_fault = (
                    "tactile_persistence_spawn_failed:"
                    f"{type(exc).__name__}:{exc}"
                )
                sink = UnavailableTactilePersistence(persistence_config)
        try:
            diagnostics = start_diagnostic_writer(
                Path(environment.run_dir) / "sdk-operations.jsonl", context=context,
                expected_sides=config.actuated_sides,
            )
        except Exception as exc:
            PhysicalAgentRuntime._status_best_effort(dict(
                schema="revo2.physical_agent_status.v1", domain="sdk_trace",
                state="unavailable", reason=f"{type(exc).__name__}:{exc}"[:512],
            ))
        for side in config.actuated_sides:
            workers[side] = worker_factory(
                config.hand(side).worker_config(preflight.identity(side))
            )
        runtime = PhysicalAgentRuntime(
            config,
            workers=workers,
            tactile_sink=sink,
            transport=transport,
            calibration_id=args.calibration_id,
            state=state,
            ready_callback=_json_line,
            owner_alive=owner_channel.alive,
            tactile_initial_fault=tactile_initial_fault,
            worker_factory=worker_factory,
        )
        exit_code = runtime.run()
        if exit_code != 0:
            _json_line(
                {
                    "schema": "revo2.physical_agent_error.v1",
                    "ok": False,
                    "error": runtime.fatal_reason or "operator_interrupt",
                },
                stream=sys.stderr,
            )
        return exit_code
    except BaseException as exc:
        _cleanup_partial(workers, sink, transport)
        _json_line(
            {
                "schema": "revo2.physical_agent_error.v1",
                "ok": False,
                "error": f"{type(exc).__name__}: {exc}",
            },
            stream=sys.stderr,
        )
        return 1
    finally:
        if diagnostics is not None:
            try:
                receipt = diagnostics.close()
                PhysicalAgentRuntime._status_best_effort(dict(
                    schema="revo2.physical_agent_status.v1", domain="sdk_trace", **receipt,
                ))
            except Exception:
                pass


if __name__ == "__main__":  # pragma: no cover - exercised through ``-m``
    raise SystemExit(main())


__all__ = [
    "BODY_CONTROL_LEASE_MS",
    "COMMAND_LEASE_MS",
    "HandPreflightConfig",
    "PersistenceCommitted",
    "PersistenceFault",
    "PersistenceReady",
    "PhysicalAgentConfig",
    "PhysicalAgentError",
    "PhysicalAgentFatal",
    "PhysicalAgentPreflightError",
    "PhysicalAgentRuntime",
    "PhysicalAgentVersionError",
    "PREFLIGHT_SCHEMA",
    "PREFLIGHT_SCHEMA_V2",
    "PreflightResult",
    "READY_SCHEMA",
    "READY_SCHEMA_V2",
    "SpawnedTactilePersistence",
    "StdinOwnerChannel",
    "TactilePersistenceConfig",
    "ZmqPhysicalAgentTransport",
    "build_arg_parser",
    "build_version_packet",
    "config_from_args",
    "main",
    "resolve_tactile_kind",
    "run_preflight",
    "scan_tty_owners",
    "spawn_tactile_persistence",
    "tactile_persistence_process_main",
]
