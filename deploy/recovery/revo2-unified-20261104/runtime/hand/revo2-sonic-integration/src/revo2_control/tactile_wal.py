"""Durable append-only WAL for G1-local Revo2 tactile packets.

The physical hand agent must persist a tactile packet with :meth:`append` and
wait for it to return *before* publishing that packet.  A successful return is
the durability boundary: the complete frame has been flushed from Python and
``fdatasync(2)`` has completed.

Each frame is self-describing and independently checksummed::

    magic[4] | version:u16 | payload_length:u32 | canonical JSON | crc32:u32

The CRC covers the complete header and payload.  Packet payloads are wrapped
with a monotonically increasing sequence number; a final ``seal`` frame records
the packet count.  Recovery may remove only an incomplete final frame.  A bad
magic, unsupported version, invalid length, non-canonical JSON, sequence error,
or CRC mismatch is corruption and always fails closed.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import math
import os
from pathlib import Path
import stat
import struct
import threading
from typing import Any
import zlib


TACTILE_WAL_MAGIC = b"R2TW"
TACTILE_WAL_VERSION = 1
DEFAULT_MAX_RECORD_BYTES = 1024 * 1024
ABSOLUTE_MAX_RECORD_BYTES = 16 * 1024 * 1024

_HEADER = struct.Struct(">4sHI")
_CHECKSUM = struct.Struct(">I")
_PACKET_FIELDS = frozenset(("kind", "sequence", "packet"))
_SEAL_FIELDS = frozenset(("kind", "record_count"))


class TactileWalError(RuntimeError):
    """Base class for WAL I/O, lifecycle, and encoding failures."""


class TactileWalCorruptionError(TactileWalError):
    """The WAL contains bytes that cannot be safely recovered."""


@dataclass(frozen=True)
class TactileWalPosition:
    """Durable location returned after one packet frame is synced."""

    sequence: int
    frame_offset: int
    frame_end_offset: int
    payload_length: int


@dataclass(frozen=True)
class TactileWalRecord:
    """One validated packet recovered from the WAL."""

    sequence: int
    packet: dict[str, Any]
    frame_offset: int
    frame_end_offset: int


@dataclass(frozen=True)
class TactileWalScan:
    """Validated scan result and, when requested, tail-recovery evidence."""

    records: tuple[TactileWalRecord, ...]
    sealed: bool
    truncated_tail: bool
    last_good_offset: int
    original_file_size: int
    recovered_tail_bytes: int

    @property
    def clean_close(self) -> bool:
        return self.sealed and not self.truncated_tail


def _max_record_bytes(value: Any) -> int:
    if type(value) is not int or not 1 <= value <= ABSOLUTE_MAX_RECORD_BYTES:
        raise TactileWalError(
            "max_record_bytes must be a built-in int in "
            f"[1, {ABSOLUTE_MAX_RECORD_BYTES}]"
        )
    return value


def _canonical_json_value(value: Any, path: str) -> Any:
    """Return an unambiguous copy containing only built-in JSON values."""

    if value is None or type(value) in (bool, str, int):
        return value
    if type(value) is float:
        if not math.isfinite(value):
            raise TactileWalError(f"{path} must not contain NaN or infinity")
        return value
    if type(value) is list:
        return [
            _canonical_json_value(item, f"{path}[{index}]")
            for index, item in enumerate(value)
        ]
    if type(value) is dict:
        result: dict[str, Any] = {}
        for key, item in value.items():
            if type(key) is not str:
                raise TactileWalError(f"{path} keys must be built-in strings")
            result[key] = _canonical_json_value(item, f"{path}.{key}")
        return result
    raise TactileWalError(
        f"{path} contains unsupported value type {type(value).__name__}"
    )


def _canonical_json_bytes(value: Any) -> bytes:
    normalized = _canonical_json_value(value, "payload")
    try:
        text = json.dumps(
            normalized,
            allow_nan=False,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        )
    except (TypeError, ValueError) as exc:
        raise TactileWalError(f"payload is not canonical JSON: {exc}") from exc
    return text.encode("utf-8")


def _encode_frame(value: Any, max_record_bytes: int) -> tuple[bytes, int]:
    payload = _canonical_json_bytes(value)
    if not payload or len(payload) > max_record_bytes:
        raise TactileWalError(
            "WAL payload length must be in "
            f"[1, {max_record_bytes}], got {len(payload)}"
        )
    header = _HEADER.pack(TACTILE_WAL_MAGIC, TACTILE_WAL_VERSION, len(payload))
    checksum = zlib.crc32(header + payload) & 0xFFFFFFFF
    return header + payload + _CHECKSUM.pack(checksum), len(payload)


def _decode_payload(payload: bytes, frame_offset: int) -> dict[str, Any]:
    try:
        decoded = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise TactileWalCorruptionError(
            f"invalid JSON payload at frame offset {frame_offset}: {exc}"
        ) from exc
    if type(decoded) is not dict:
        raise TactileWalCorruptionError(
            f"frame payload at offset {frame_offset} must be a JSON object"
        )
    try:
        canonical = _canonical_json_bytes(decoded)
    except TactileWalError as exc:
        raise TactileWalCorruptionError(
            f"invalid canonical JSON value at frame offset {frame_offset}: {exc}"
        ) from exc
    if canonical != payload:
        raise TactileWalCorruptionError(
            f"non-canonical JSON payload at frame offset {frame_offset}"
        )
    return decoded


def _sync_file(handle) -> None:
    """Flush userspace buffers and cross the required durability boundary."""

    handle.flush()
    try:
        os.fdatasync(handle.fileno())
    except AttributeError as exc:  # pragma: no cover - G1 Linux always has it
        raise TactileWalError("os.fdatasync is required for tactile WAL durability") from exc


def _sync_parent_directory(path: Path) -> None:
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_CLOEXEC", 0)
    descriptor = os.open(path.parent, flags)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _open_regular_readonly(path: Path):
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(path, flags)
    except OSError as exc:
        raise TactileWalError(f"cannot open tactile WAL {path}: {exc}") from exc
    try:
        metadata = os.fstat(descriptor)
        if not stat.S_ISREG(metadata.st_mode):
            raise TactileWalError(f"tactile WAL must be a regular file: {path}")
        return os.fdopen(descriptor, "rb", buffering=0), metadata.st_size
    except Exception:
        os.close(descriptor)
        raise


def _recover_tail(path: Path, offset: int, expected_size: int) -> None:
    flags = os.O_RDWR | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(path, flags)
    except OSError as exc:
        raise TactileWalError(f"cannot open tactile WAL for recovery {path}: {exc}") from exc
    try:
        metadata = os.fstat(descriptor)
        if not stat.S_ISREG(metadata.st_mode):
            raise TactileWalError(f"tactile WAL must be a regular file: {path}")
        if metadata.st_size != expected_size:
            raise TactileWalError(
                "tactile WAL changed between scan and recovery: "
                f"expected {expected_size} bytes, found {metadata.st_size}"
            )
        os.ftruncate(descriptor, offset)
        os.fdatasync(descriptor)
    except TactileWalError:
        raise
    except OSError as exc:
        raise TactileWalError(f"failed to recover tactile WAL tail: {exc}") from exc
    finally:
        os.close(descriptor)


class TactileWalWriter:
    """Exclusive append-only writer; one successful append permits publication."""

    def __init__(
        self,
        path: str | os.PathLike[str],
        *,
        max_record_bytes: int = DEFAULT_MAX_RECORD_BYTES,
    ) -> None:
        self.path = Path(path)
        self.max_record_bytes = _max_record_bytes(max_record_bytes)
        self._lock = threading.Lock()
        self._next_sequence = 0
        self._sealed = False
        self._closed = False
        self._failed = False
        self._seal_position: TactileWalPosition | None = None

        flags = (
            os.O_WRONLY
            | os.O_CREAT
            | os.O_EXCL
            | os.O_APPEND
            | getattr(os, "O_CLOEXEC", 0)
            | getattr(os, "O_NOFOLLOW", 0)
        )
        descriptor: int | None = None
        file_handle = None
        try:
            descriptor = os.open(self.path, flags, 0o600)
            os.fchmod(descriptor, 0o600)
            file_handle = os.fdopen(descriptor, "ab")
            descriptor = None  # ownership transferred to the Python file object
            _sync_parent_directory(self.path)
            self._file = file_handle
        except Exception as exc:
            if file_handle is not None:
                try:
                    file_handle.close()
                except Exception:
                    pass
            elif descriptor is not None:
                try:
                    os.close(descriptor)
                except OSError:
                    pass
            raise TactileWalError(f"cannot create tactile WAL {self.path}: {exc}") from exc

    @property
    def sealed(self) -> bool:
        return self._sealed

    @property
    def closed(self) -> bool:
        return self._closed

    def _ensure_writable(self) -> None:
        if self._closed:
            raise TactileWalError("tactile WAL is closed")
        if self._failed:
            raise TactileWalError("tactile WAL writer is poisoned by an earlier I/O failure")
        if self._sealed:
            raise TactileWalError("tactile WAL is sealed")

    def _write_frame(self, value: dict[str, Any], sequence: int) -> TactileWalPosition:
        frame, payload_length = _encode_frame(value, self.max_record_bytes)
        frame_offset = os.lseek(self._file.fileno(), 0, os.SEEK_END)
        try:
            written = self._file.write(frame)
            if written != len(frame):
                raise OSError(f"short WAL write: {written} of {len(frame)} bytes")
            _sync_file(self._file)
        except Exception as exc:
            self._failed = True
            raise TactileWalError(
                f"tactile WAL frame was not durably committed: {exc}"
            ) from exc
        return TactileWalPosition(
            sequence=sequence,
            frame_offset=frame_offset,
            frame_end_offset=frame_offset + len(frame),
            payload_length=payload_length,
        )

    def append(self, packet: dict[str, Any]) -> TactileWalPosition:
        """Durably append one packet and return its position.

        The caller must not publish ``packet`` unless this method returns.  Any
        write, flush, or ``fdatasync`` failure raises and permanently poisons
        this writer so later packets cannot overtake an uncertain frame.
        """

        if type(packet) is not dict:
            raise TactileWalError("tactile packet must be a built-in dict")
        normalized_packet = _canonical_json_value(packet, "packet")
        with self._lock:
            self._ensure_writable()
            sequence = self._next_sequence
            position = self._write_frame(
                {"kind": "packet", "sequence": sequence, "packet": normalized_packet},
                sequence,
            )
            self._next_sequence += 1
            return position

    def seal(self) -> TactileWalPosition:
        """Append and sync the single final seal frame."""

        with self._lock:
            if self._closed:
                raise TactileWalError("cannot seal a closed tactile WAL")
            if self._sealed:
                assert self._seal_position is not None
                return self._seal_position
            self._ensure_writable()
            position = self._write_frame(
                {"kind": "seal", "record_count": self._next_sequence},
                self._next_sequence,
            )
            self._sealed = True
            self._seal_position = position
            return position

    def close(self) -> None:
        """Close without inventing a seal; call :meth:`seal` for clean close."""

        with self._lock:
            if self._closed:
                return
            error: Exception | None = None
            if not self._failed:
                try:
                    _sync_file(self._file)
                except Exception as exc:
                    self._failed = True
                    error = exc
            try:
                self._file.close()
            finally:
                self._closed = True
            if error is not None:
                raise TactileWalError(
                    f"tactile WAL could not be synced during close: {error}"
                ) from error

    def __enter__(self) -> "TactileWalWriter":
        return self

    def __exit__(self, exc_type, exc, traceback) -> bool:
        try:
            if exc_type is None and not self._failed:
                self.seal()
        finally:
            self.close()
        return False


def scan_tactile_wal(
    path: str | os.PathLike[str],
    *,
    recover_truncated_tail: bool = False,
    max_record_bytes: int = DEFAULT_MAX_RECORD_BYTES,
) -> TactileWalScan:
    """Validate a WAL and optionally remove only an incomplete final frame.

    A truncated header, payload, or CRC trailer is reported as a recoverable
    tail.  CRC or structural damage raises :class:`TactileWalCorruptionError`
    even when ``recover_truncated_tail`` is true.
    """

    wal_path = Path(path)
    limit = _max_record_bytes(max_record_bytes)
    records: list[TactileWalRecord] = []
    sealed = False
    truncated_tail = False
    last_good_offset = 0

    handle, original_size = _open_regular_readonly(wal_path)
    try:
        while last_good_offset < original_size:
            frame_offset = last_good_offset
            if sealed:
                raise TactileWalCorruptionError(
                    f"bytes exist after seal frame at offset {frame_offset}"
                )
            header = handle.read(_HEADER.size)
            if len(header) < _HEADER.size:
                truncated_tail = True
                break
            magic, version, payload_length = _HEADER.unpack(header)
            if magic != TACTILE_WAL_MAGIC:
                raise TactileWalCorruptionError(
                    f"bad frame magic at offset {frame_offset}"
                )
            if version != TACTILE_WAL_VERSION:
                raise TactileWalCorruptionError(
                    f"unsupported WAL version {version} at offset {frame_offset}"
                )
            if not 1 <= payload_length <= limit:
                raise TactileWalCorruptionError(
                    f"invalid payload length {payload_length} at offset {frame_offset}"
                )
            payload = handle.read(payload_length)
            if len(payload) < payload_length:
                truncated_tail = True
                break
            trailer = handle.read(_CHECKSUM.size)
            if len(trailer) < _CHECKSUM.size:
                truncated_tail = True
                break
            expected_crc = _CHECKSUM.unpack(trailer)[0]
            actual_crc = zlib.crc32(header + payload) & 0xFFFFFFFF
            if actual_crc != expected_crc:
                raise TactileWalCorruptionError(
                    f"CRC mismatch at frame offset {frame_offset}"
                )
            decoded = _decode_payload(payload, frame_offset)
            frame_end = frame_offset + _HEADER.size + payload_length + _CHECKSUM.size
            kind = decoded.get("kind")
            if kind == "packet":
                if frozenset(decoded) != _PACKET_FIELDS:
                    raise TactileWalCorruptionError(
                        f"packet frame field mismatch at offset {frame_offset}"
                    )
                sequence = decoded.get("sequence")
                if type(sequence) is not int or sequence != len(records):
                    raise TactileWalCorruptionError(
                        f"packet sequence mismatch at offset {frame_offset}: "
                        f"expected {len(records)}, got {sequence!r}"
                    )
                packet = decoded.get("packet")
                if type(packet) is not dict:
                    raise TactileWalCorruptionError(
                        f"packet at offset {frame_offset} must be an object"
                    )
                records.append(
                    TactileWalRecord(
                        sequence=sequence,
                        packet=packet,
                        frame_offset=frame_offset,
                        frame_end_offset=frame_end,
                    )
                )
            elif kind == "seal":
                if frozenset(decoded) != _SEAL_FIELDS:
                    raise TactileWalCorruptionError(
                        f"seal frame field mismatch at offset {frame_offset}"
                    )
                count = decoded.get("record_count")
                if type(count) is not int or count != len(records):
                    raise TactileWalCorruptionError(
                        f"seal count mismatch at offset {frame_offset}: "
                        f"expected {len(records)}, got {count!r}"
                    )
                sealed = True
            else:
                raise TactileWalCorruptionError(
                    f"unknown frame kind {kind!r} at offset {frame_offset}"
                )
            last_good_offset = frame_end
    finally:
        handle.close()

    recovered_tail_bytes = 0
    if truncated_tail and recover_truncated_tail:
        recovered_tail_bytes = original_size - last_good_offset
        _recover_tail(wal_path, last_good_offset, original_size)

    return TactileWalScan(
        records=tuple(records),
        sealed=sealed,
        truncated_tail=truncated_tail,
        last_good_offset=last_good_offset,
        original_file_size=original_size,
        recovered_tail_bytes=recovered_tail_bytes,
    )
