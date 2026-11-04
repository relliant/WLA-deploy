"""Validate and stream one immutable G1 tactile WAL for capture finalization."""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
import hashlib
import json
import os
from pathlib import Path
import stat
import sys
from typing import Any, BinaryIO, Sequence

from .sonic_contract import ContractError, validate_tactile
from .tactile_wal import TactileWalError, scan_tactile_wal

INSPECTION_SCHEMA = "revo2.tactile_wal_inspection.v1"


class TactileWalExportError(RuntimeError):
    """A tactile WAL cannot be exported as immutable formal-capture evidence."""


@dataclass(frozen=True)
class TactileWalInspection:
    schema: str
    path: str
    sha256: str
    bytes: int
    record_count: int
    agent_boot_id: str
    expected_sides: tuple[str, ...]
    observed_sides: tuple[str, ...]
    observed_modalities: tuple[str, ...]
    clean_close: bool

    def as_dict(self) -> dict[str, Any]:
        value = asdict(self)
        value["expected_sides"] = list(self.expected_sides)
        value["observed_sides"] = list(self.observed_sides)
        value["observed_modalities"] = list(self.observed_modalities)
        return value


def _absolute_regular_private(path: Path) -> tuple[Path, os.stat_result]:
    if not path.is_absolute() or ".." in path.parts:
        raise TactileWalExportError("tactile WAL path must be absolute without '..'")
    try:
        metadata = path.lstat()
        resolved = path.resolve(strict=True)
    except OSError as exc:
        raise TactileWalExportError(f"cannot inspect tactile WAL: {exc}") from exc
    if resolved != path:
        raise TactileWalExportError("tactile WAL path must not contain symlink aliases")
    if not stat.S_ISREG(metadata.st_mode):
        raise TactileWalExportError("tactile WAL must be a regular file")
    if metadata.st_uid != os.geteuid() or metadata.st_mode & 0o077:
        raise TactileWalExportError("tactile WAL must be owner-only")
    return resolved, metadata


def _expected_sides(value: Sequence[str]) -> tuple[str, ...]:
    sides = tuple(value)
    if not sides or sides not in (("left",), ("right",), ("left", "right")):
        raise TactileWalExportError(
            "expected sides must be left, right, or canonical left+right"
        )
    return sides


def _stable_sha256(path: Path, expected: os.stat_result) -> str:
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    descriptor = None
    digest = hashlib.sha256()
    try:
        descriptor = os.open(path, flags)
        opened = os.fstat(descriptor)
        if not stat.S_ISREG(opened.st_mode):
            raise TactileWalExportError("tactile WAL changed to a non-regular file")
        if (opened.st_dev, opened.st_ino, opened.st_size, opened.st_mtime_ns) != (
            expected.st_dev,
            expected.st_ino,
            expected.st_size,
            expected.st_mtime_ns,
        ):
            raise TactileWalExportError("tactile WAL changed before hashing")
        for chunk in iter(lambda: os.read(descriptor, 1024 * 1024), b""):
            digest.update(chunk)
        after = os.fstat(descriptor)
        if (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns) != (
            opened.st_dev,
            opened.st_ino,
            opened.st_size,
            opened.st_mtime_ns,
        ):
            raise TactileWalExportError("tactile WAL changed while hashing")
    except OSError as exc:
        raise TactileWalExportError(f"cannot hash tactile WAL: {exc}") from exc
    finally:
        if descriptor is not None:
            os.close(descriptor)
    return digest.hexdigest()


def inspect_tactile_wal(
    path: Path,
    *,
    expected_agent_boot_id: str,
    expected_sides: Sequence[str],
) -> TactileWalInspection:
    if type(expected_agent_boot_id) is not str or not expected_agent_boot_id:
        raise TactileWalExportError("expected agent boot ID must be a non-empty string")
    sides = _expected_sides(expected_sides)
    resolved, before = _absolute_regular_private(path)
    try:
        scan = scan_tactile_wal(resolved)
    except (OSError, TactileWalError) as exc:
        raise TactileWalExportError(f"invalid tactile WAL: {exc}") from exc
    if not scan.clean_close or scan.last_good_offset != before.st_size:
        raise TactileWalExportError("tactile WAL is not cleanly sealed")

    previous_sequences: dict[tuple[str, str], int] = {}
    observed_sides: set[str] = set()
    observed_modalities: set[str] = set()
    for record in scan.records:
        try:
            packet = validate_tactile(record.packet)
        except ContractError as exc:
            raise TactileWalExportError(
                f"tactile WAL record {record.sequence} violates the wire contract: {exc}"
            ) from exc
        if packet.agent_boot_id != expected_agent_boot_id:
            raise TactileWalExportError(
                f"tactile WAL record {record.sequence} has a different agent boot ID"
            )
        if packet.side not in sides:
            raise TactileWalExportError(
                f"tactile WAL record {record.sequence} has an inactive side"
            )
        key = (packet.side, packet.modality)
        expected_sequence = previous_sequences.get(key, -1) + 1
        if packet.sample_seq != expected_sequence:
            raise TactileWalExportError(
                f"tactile WAL stream {packet.side}/{packet.modality} has a sequence gap"
            )
        previous_sequences[key] = packet.sample_seq
        observed_sides.add(packet.side)
        observed_modalities.add(packet.modality)

    sha256 = _stable_sha256(resolved, before)
    after = resolved.stat()
    if (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns) != (
        before.st_dev,
        before.st_ino,
        before.st_size,
        before.st_mtime_ns,
    ):
        raise TactileWalExportError("tactile WAL changed during inspection")
    return TactileWalInspection(
        schema=INSPECTION_SCHEMA,
        path=str(resolved),
        sha256=sha256,
        bytes=before.st_size,
        record_count=len(scan.records),
        agent_boot_id=expected_agent_boot_id,
        expected_sides=sides,
        observed_sides=tuple(
            side for side in ("left", "right") if side in observed_sides
        ),
        observed_modalities=tuple(sorted(observed_modalities)),
        clean_close=True,
    )


def stream_tactile_wal(
    path: Path,
    output: BinaryIO,
    *,
    expected_agent_boot_id: str,
    expected_sides: Sequence[str],
) -> TactileWalInspection:
    inspection = inspect_tactile_wal(
        path,
        expected_agent_boot_id=expected_agent_boot_id,
        expected_sides=expected_sides,
    )
    resolved = Path(inspection.path)
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    descriptor = None
    digest = hashlib.sha256()
    byte_count = 0
    try:
        descriptor = os.open(resolved, flags)
        metadata = os.fstat(descriptor)
        if not stat.S_ISREG(metadata.st_mode):
            raise TactileWalExportError("tactile WAL changed to a non-regular file")
        for chunk in iter(lambda: os.read(descriptor, 1024 * 1024), b""):
            output.write(chunk)
            digest.update(chunk)
            byte_count += len(chunk)
        output.flush()
    except OSError as exc:
        raise TactileWalExportError(f"cannot stream tactile WAL: {exc}") from exc
    finally:
        if descriptor is not None:
            os.close(descriptor)
    if byte_count != inspection.bytes or digest.hexdigest() != inspection.sha256:
        raise TactileWalExportError("tactile WAL changed while streaming")
    return inspection


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--path", required=True, type=Path)
    parser.add_argument("--expected-agent-boot-id", required=True)
    parser.add_argument(
        "--expected-side",
        required=True,
        action="append",
        choices=("left", "right"),
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--inspect-json", action="store_true")
    mode.add_argument("--emit-bytes", action="store_true")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    try:
        if args.emit_bytes:
            stream_tactile_wal(
                args.path,
                sys.stdout.buffer,
                expected_agent_boot_id=args.expected_agent_boot_id,
                expected_sides=args.expected_side,
            )
        else:
            inspection = inspect_tactile_wal(
                args.path,
                expected_agent_boot_id=args.expected_agent_boot_id,
                expected_sides=args.expected_side,
            )
            print(
                json.dumps(
                    inspection.as_dict(),
                    allow_nan=False,
                    ensure_ascii=True,
                    sort_keys=True,
                    separators=(",", ":"),
                )
            )
    except (BrokenPipeError, TactileWalExportError) as exc:
        print(f"[tactile-wal-export] ERROR: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = [
    "INSPECTION_SCHEMA",
    "TactileWalExportError",
    "TactileWalInspection",
    "build_arg_parser",
    "inspect_tactile_wal",
    "main",
    "stream_tactile_wal",
]
