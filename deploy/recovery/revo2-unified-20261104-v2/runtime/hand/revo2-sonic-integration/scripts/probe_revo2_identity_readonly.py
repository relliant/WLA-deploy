#!/usr/bin/env python3
"""Read one Revo2 identity using only explicit Modbus read requests.

The CLI has no SDK, auto-detection, slave scan, configuration setter, or motor
command path.  It first sends the vendor detector's exact connectivity ping,
FC04 register 3000 quantity 1, to one explicit slave.  Only after that succeeds
does it read firmware, serial number, and hand side in their documented blocks.

The low-level POSIX transport does not issue RTS/DTR ioctls and clears HUPCL,
but software cannot prove the USB-RS485 adapter's electrical wiring.  Do not
power-cycle the hand for this probe: hand firmware may independently perform
position auto-calibration after power-on.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import fcntl
import json
import os
from pathlib import Path
import re
import select
import stat
import struct
import subprocess
import sys
import termios
import time
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Set, Tuple


REPORT_SCHEMA = "revo2.read_only_modbus_identity.v3"
BAUDRATE = 460800
OPEN_SETTLE_SECONDS = 0.150
INTER_FRAME_SILENCE_SECONDS = 0.00175
READ_HOLDING_REGISTERS = 0x03
READ_INPUT_REGISTERS = 0x04
HAND_SIDE_REGISTER = 901
FIRMWARE_REGISTER = 3000
SERIAL_REGISTER = 3010
STRING_REGISTER_COUNT = 10
CONNECTIVITY_PING = (READ_INPUT_REGISTERS, FIRMWARE_REGISTER, 1)
IDENTITY_READ_PLAN = (
    CONNECTIVITY_PING,
    (READ_INPUT_REGISTERS, FIRMWARE_REGISTER, STRING_REGISTER_COUNT),
    (READ_INPUT_REGISTERS, SERIAL_REGISTER, STRING_REGISTER_COUNT),
    (READ_HOLDING_REGISTERS, HAND_SIDE_REGISTER, 1),
)
_HEX4 = re.compile(r"[0-9a-fA-F]{4}\Z")
_PID = re.compile(r"[0-9]+\Z")
_HAND_SIDE_VALUES = {1: "right", 2: "left"}


class ReadOnlyIdentityError(RuntimeError):
    """The adapter or read-only Modbus identity could not be proven."""


@dataclass(frozen=True)
class ReadTransaction:
    function_code: int
    address: int
    quantity: int
    request_hex: str
    response_hex: str
    registers: Tuple[int, ...]

    def as_dict(self) -> Dict[str, Any]:
        return {
            "function_code": self.function_code,
            "address": self.address,
            "quantity": self.quantity,
            "request_hex": self.request_hex,
            "response_hex": self.response_hex,
            "registers": list(self.registers),
        }


class PosixSerialTransport:
    """Minimal Linux tty transport with no modem-control ioctl path."""

    def __init__(self, descriptor: int, file_identity: Mapping[str, int]):
        self._descriptor = descriptor
        self._file_identity = dict(file_identity)
        self._closed = False

    @classmethod
    def open(cls, port: str) -> "PosixSerialTransport":
        required = {
            "O_NOFOLLOW": getattr(os, "O_NOFOLLOW", None),
            "O_CLOEXEC": getattr(os, "O_CLOEXEC", None),
            "B460800": getattr(termios, "B460800", None),
            "TIOCEXCL": getattr(termios, "TIOCEXCL", None),
        }
        missing = sorted(name for name, value in required.items() if value is None)
        if missing:
            raise ReadOnlyIdentityError(
                "platform lacks required safe tty primitives: {}".format(
                    ",".join(missing)
                )
            )
        flags = (
            os.O_RDWR
            | os.O_NOCTTY
            | os.O_NONBLOCK
            | required["O_NOFOLLOW"]
            | required["O_CLOEXEC"]
        )
        descriptor: Optional[int] = None
        try:
            descriptor = os.open(port, flags)
            metadata = os.fstat(descriptor)
            if not stat.S_ISCHR(metadata.st_mode):
                raise ReadOnlyIdentityError("opened serial path is not a character device")
            fcntl.ioctl(descriptor, required["TIOCEXCL"])
            attributes = termios.tcgetattr(descriptor)
            attributes[0] = 0
            attributes[1] = 0
            attributes[2] = termios.CS8 | termios.CREAD | termios.CLOCAL
            attributes[3] = 0
            attributes[4] = required["B460800"]
            attributes[5] = required["B460800"]
            attributes[6][termios.VMIN] = 0
            attributes[6][termios.VTIME] = 0
            termios.tcsetattr(descriptor, termios.TCSANOW, attributes)
            termios.tcflush(descriptor, termios.TCIFLUSH)
            return cls(descriptor, _file_identity(metadata))
        except BaseException as exc:
            if descriptor is not None:
                try:
                    os.close(descriptor)
                except OSError:
                    pass
            if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                raise
            if isinstance(exc, ReadOnlyIdentityError):
                raise
            raise ReadOnlyIdentityError(
                "cannot open/configure the tty without modem-control writes: {}".format(
                    exc
                )
            ) from exc

    @property
    def file_identity(self) -> Dict[str, int]:
        return dict(self._file_identity)

    def fileno(self) -> int:
        if self._closed:
            raise ReadOnlyIdentityError("serial transport is closed")
        return self._descriptor

    def discard_input(self) -> None:
        termios.tcflush(self.fileno(), termios.TCIFLUSH)

    def write(self, payload: bytes, deadline: float) -> int:
        if type(payload) is not bytes or len(payload) != 8:
            raise ReadOnlyIdentityError(
                "tty transport accepts only one complete Modbus read request"
            )
        slave_id, function_code, address, quantity = struct.unpack(
            ">BBHH", payload[:6]
        )
        if payload != build_read_request(
            slave_id, function_code, address, quantity
        ):
            raise ReadOnlyIdentityError(
                "tty transport rejected an invalid Modbus read request"
            )
        total = 0
        descriptor = self.fileno()
        while total < len(payload):
            remaining = _remaining(deadline)
            _, writable, _ = select.select([], [descriptor], [], remaining)
            if not writable:
                raise ReadOnlyIdentityError("timed out sending a Modbus read request")
            written = os.write(descriptor, payload[total:])
            if written <= 0:
                raise ReadOnlyIdentityError("short tty write for a Modbus read request")
            total += written
        return total

    def read(self, size: int, deadline: float) -> bytes:
        descriptor = self.fileno()
        readable, _, _ = select.select([descriptor], [], [], _remaining(deadline))
        if not readable:
            raise ReadOnlyIdentityError("timed out while reading the Modbus response")
        payload = os.read(descriptor, size)
        if not payload:
            raise ReadOnlyIdentityError("tty closed while reading the Modbus response")
        return payload

    def require_silent_input(self, seconds: float, deadline: float) -> None:
        descriptor = self.fileno()
        wait = min(seconds, _remaining(deadline))
        readable, _, _ = select.select([descriptor], [], [], wait)
        if readable:
            unexpected = os.read(descriptor, 256)
            raise ReadOnlyIdentityError(
                "unexpected extra Modbus bytes between transactions: {}".format(
                    unexpected.hex()
                )
            )
        if wait < seconds:
            raise ReadOnlyIdentityError("probe deadline expired during RTU silence")

    def close(self) -> None:
        if self._closed:
            return
        descriptor = self._descriptor
        self._closed = True
        os.close(descriptor)


def _remaining(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise ReadOnlyIdentityError("read-only identity probe deadline expired")
    return remaining


def _file_identity(metadata: os.stat_result) -> Dict[str, int]:
    return {
        "st_dev": int(metadata.st_dev),
        "st_ino": int(metadata.st_ino),
        "st_rdev": int(metadata.st_rdev),
    }


def crc16_modbus(data: bytes) -> int:
    """Return the Modbus RTU CRC-16 for *data*."""
    if type(data) is not bytes:
        raise TypeError("CRC input must be bytes")
    crc = 0xFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            if crc & 1:
                crc = (crc >> 1) ^ 0xA001
            else:
                crc >>= 1
    return crc & 0xFFFF


def build_read_request(
    slave_id: int, function_code: int, address: int, quantity: int
) -> bytes:
    """Build one FC03/FC04 request; write function codes are unrepresentable."""
    if type(slave_id) is not int or not 1 <= slave_id <= 254:
        raise ReadOnlyIdentityError("slave_id must be an integer in [1, 254]")
    if function_code not in (READ_HOLDING_REGISTERS, READ_INPUT_REGISTERS):
        raise ReadOnlyIdentityError(
            "only Modbus read function codes 0x03/0x04 are allowed"
        )
    if type(address) is not int or not 0 <= address <= 0xFFFF:
        raise ReadOnlyIdentityError("register address is out of range")
    if type(quantity) is not int or not 1 <= quantity <= 125:
        raise ReadOnlyIdentityError("register quantity must be in [1, 125]")
    body = struct.pack(">BBHH", slave_id, function_code, address, quantity)
    return body + struct.pack("<H", crc16_modbus(body))


def _read_exact(port: Any, size: int, deadline: float) -> bytes:
    payload = bytearray()
    while len(payload) < size:
        chunk = port.read(size - len(payload), deadline)
        if not isinstance(chunk, (bytes, bytearray)):
            raise ReadOnlyIdentityError("serial read returned a non-bytes value")
        if not chunk:
            raise ReadOnlyIdentityError("serial read returned no bytes")
        payload.extend(chunk)
    return bytes(payload)


def read_registers(
    port: Any,
    *,
    slave_id: int,
    function_code: int,
    address: int,
    quantity: int,
    deadline: float,
) -> ReadTransaction:
    """Issue one read request and retain the exact TX/RX evidence."""
    request = build_read_request(slave_id, function_code, address, quantity)
    written = port.write(request, deadline)
    if written != len(request):
        raise ReadOnlyIdentityError("short tty write while sending a read request")

    header = _read_exact(port, 3, deadline)
    response_slave, response_function, third = header
    if response_slave != slave_id:
        raise ReadOnlyIdentityError("response came from an unexpected slave ID")
    if response_function == (function_code | 0x80):
        response = header + _read_exact(port, 2, deadline)
        if response[-2:] != struct.pack("<H", crc16_modbus(response[:-2])):
            raise ReadOnlyIdentityError("exception response has an invalid CRC")
        raise ReadOnlyIdentityError(
            "device returned Modbus exception code 0x{:02x}".format(third)
        )
    if response_function != function_code:
        raise ReadOnlyIdentityError("response function code does not match request")
    byte_count = third
    if byte_count != quantity * 2:
        raise ReadOnlyIdentityError("response byte count does not match request")
    response = header + _read_exact(port, byte_count + 2, deadline)
    if response[-2:] != struct.pack("<H", crc16_modbus(response[:-2])):
        raise ReadOnlyIdentityError("response has an invalid CRC")
    payload = response[3:-2]
    registers = tuple(
        struct.unpack(">H", payload[index : index + 2])[0]
        for index in range(0, len(payload), 2)
    )
    return ReadTransaction(
        function_code=function_code,
        address=address,
        quantity=quantity,
        request_hex=request.hex(),
        response_hex=response.hex(),
        registers=registers,
    )


def decode_register_string(registers: Sequence[int], label: str) -> str:
    """Decode an exact big-endian register string with optional NUL padding."""
    if len(registers) != STRING_REGISTER_COUNT:
        raise ReadOnlyIdentityError(
            "{} must contain exactly {} registers".format(
                label, STRING_REGISTER_COUNT
            )
        )
    raw = bytearray()
    for value in registers:
        if type(value) is not int or not 0 <= value <= 0xFFFF:
            raise ReadOnlyIdentityError("{} register is not uint16".format(label))
        raw.extend(struct.pack(">H", value))
    before_nul, separator, after_nul = bytes(raw).partition(b"\x00")
    if separator and any(after_nul):
        raise ReadOnlyIdentityError("{} has nonzero bytes after NUL".format(label))
    encoded = before_nul if separator else bytes(raw)
    if not encoded:
        raise ReadOnlyIdentityError("{} is empty".format(label))
    try:
        decoded = encoded.decode("ascii")
    except UnicodeDecodeError as exc:
        raise ReadOnlyIdentityError("{} is not ASCII".format(label)) from exc
    if any(ord(char) < 0x20 or ord(char) > 0x7E for char in decoded):
        raise ReadOnlyIdentityError(
            "{} contains non-printable characters".format(label)
        )
    if not decoded.strip():
        raise ReadOnlyIdentityError("{} contains only whitespace".format(label))
    return decoded


def parse_udev_properties(text: str) -> Dict[str, str]:
    if type(text) is not str:
        raise ReadOnlyIdentityError("udev output must be str")
    result: Dict[str, str] = {}
    for line_number, line in enumerate(text.splitlines(), 1):
        if not line:
            continue
        if "=" not in line:
            raise ReadOnlyIdentityError(
                "malformed udev property line {}".format(line_number)
            )
        key, value = line.split("=", 1)
        if not key or key in result:
            raise ReadOnlyIdentityError(
                "duplicate or empty udev key on line {}".format(line_number)
            )
        result[key] = value
    return result


def inspect_adapter(
    port: Path,
    *,
    expected_vid: str,
    expected_pid: str,
    expected_id_path: str,
    runner: Callable[..., Any] = subprocess.run,
) -> Dict[str, Any]:
    """Bind a stable symlink to exact filesystem and udev identity."""
    if not port.is_absolute() or ".." in port.parts:
        raise ReadOnlyIdentityError("port must be an absolute path without '..'")
    if not port.is_symlink():
        raise ReadOnlyIdentityError("port must be a stable symlink, not /dev/ttyUSB*")
    if not _HEX4.fullmatch(expected_vid) or not _HEX4.fullmatch(expected_pid):
        raise ReadOnlyIdentityError("expected VID/PID must be four hexadecimal digits")
    if type(expected_id_path) is not str or not expected_id_path:
        raise ReadOnlyIdentityError("expected ID_PATH is required")
    try:
        real_port = Path(os.path.realpath(str(port))).resolve(strict=True)
        metadata = real_port.stat()
    except OSError as exc:
        raise ReadOnlyIdentityError("cannot resolve adapter port: {}".format(exc)) from exc
    if not stat.S_ISCHR(metadata.st_mode):
        raise ReadOnlyIdentityError("resolved adapter is not a character device")
    properties = _udev_properties(real_port, runner=runner)
    actual_vid = properties.get("ID_VENDOR_ID", "").lower()
    actual_pid = properties.get("ID_MODEL_ID", "").lower()
    actual_id_path = properties.get("ID_PATH", "")
    devpath = properties.get("DEVPATH", "")
    if actual_vid != expected_vid.lower() or actual_pid != expected_pid.lower():
        raise ReadOnlyIdentityError("adapter VID:PID does not match expectation")
    if actual_id_path != expected_id_path:
        raise ReadOnlyIdentityError("adapter ID_PATH does not match expectation")
    if not devpath.startswith("/devices/"):
        raise ReadOnlyIdentityError("adapter DEVPATH is missing or malformed")
    return {
        "configured_port": str(port),
        "real_port": str(real_port),
        "file_identity": _file_identity(metadata),
        "vid": actual_vid,
        "pid": actual_pid,
        "serial": properties.get("ID_SERIAL_SHORT", ""),
        "id_path": actual_id_path,
        "devpath": devpath,
    }


def _udev_properties(
    real_port: Path, *, runner: Callable[..., Any] = subprocess.run
) -> Dict[str, str]:
    try:
        completed = runner(
            ("udevadm", "info", "--query=property", "--name", str(real_port)),
            check=False,
            capture_output=True,
            text=True,
            timeout=2.0,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ReadOnlyIdentityError("udevadm failed: {}".format(exc)) from exc
    if completed.returncode != 0:
        detail = completed.stderr.strip() or "exit {}".format(completed.returncode)
        raise ReadOnlyIdentityError("udevadm failed: {}".format(detail))
    return parse_udev_properties(completed.stdout)


def tty_owner_pids(
    real_port: str, *, runner: Callable[..., Any] = subprocess.run
) -> Set[int]:
    """Return fuser-visible owners without claiming cross-user completeness."""
    try:
        completed = runner(
            ("fuser", real_port),
            check=False,
            capture_output=True,
            text=True,
            timeout=2.0,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ReadOnlyIdentityError("fuser ownership check failed: {}".format(exc)) from exc
    if "permission denied" in completed.stderr.lower():
        raise ReadOnlyIdentityError("fuser could not inspect every tty owner")
    if completed.returncode not in (0, 1):
        raise ReadOnlyIdentityError(
            "fuser ownership check exited with {}".format(completed.returncode)
        )
    tokens = completed.stdout.split()
    if completed.returncode == 1:
        if tokens or completed.stderr.strip():
            raise ReadOnlyIdentityError(
                "fuser no-owner status included output or a diagnostic"
            )
        return set()
    if not tokens or any(not _PID.fullmatch(token) for token in tokens):
        raise ReadOnlyIdentityError("fuser owner output is malformed")
    return {int(token) for token in tokens}


def probe_identity(
    *,
    port: str,
    slave_id: int,
    expected_side: str,
    timeout_seconds: float,
    expected_file_identity: Mapping[str, int],
    post_open_validator: Callable[[Any], Mapping[str, Any]],
    transport_factory: Callable[[str], Any] = PosixSerialTransport.open,
) -> Dict[str, Any]:
    """Perform the fixed vendor-aligned reads after open-file validation."""
    if expected_side not in ("left", "right"):
        raise ReadOnlyIdentityError("expected_side must be left or right")
    if type(timeout_seconds) not in (int, float) or not 0.05 <= timeout_seconds <= 2.0:
        raise ReadOnlyIdentityError("timeout_seconds must be in [0.05, 2.0]")
    expected_identity = {
        key: int(expected_file_identity[key])
        for key in ("st_dev", "st_ino", "st_rdev")
    }
    build_read_request(slave_id, *IDENTITY_READ_PLAN[0])

    try:
        transport = transport_factory(port)
    except ReadOnlyIdentityError:
        raise
    except Exception as exc:
        raise ReadOnlyIdentityError("cannot open tty transport: {}".format(exc)) from exc

    primary_error: Optional[BaseException] = None
    result: Optional[Dict[str, Any]] = None
    try:
        if transport.file_identity != expected_identity:
            raise ReadOnlyIdentityError("opened tty identity changed before first request")
        time.sleep(OPEN_SETTLE_SECONDS)
        open_safety = dict(post_open_validator(transport))
        if open_safety.get("kernel_tiocexcl_acquired") is not True:
            raise ReadOnlyIdentityError("kernel TIOCEXCL acquisition is not verified")
        if open_safety.get("fuser_visible_owner_set_verified") is not True:
            raise ReadOnlyIdentityError("visible tty owner set is not verified")
        transport.discard_input()
        deadline = time.monotonic() + float(timeout_seconds)

        transactions_raw: List[ReadTransaction] = []
        try:
            ping_tx = read_registers(
                transport,
                slave_id=slave_id,
                function_code=IDENTITY_READ_PLAN[0][0],
                address=IDENTITY_READ_PLAN[0][1],
                quantity=IDENTITY_READ_PLAN[0][2],
                deadline=deadline,
            )
        except (KeyboardInterrupt, SystemExit):
            raise
        except Exception as exc:
            raise ReadOnlyIdentityError(
                "official FC04/3000 connectivity ping failed: {}".format(
                    str(exc) or type(exc).__name__
                )
            ) from exc
        transactions_raw.append(ping_tx)
        identity_stage = "RTU silence after connectivity ping"
        try:
            transport.require_silent_input(INTER_FRAME_SILENCE_SECONDS, deadline)

            stage_reads = (
                ("firmware block", IDENTITY_READ_PLAN[1]),
                ("serial-number block", IDENTITY_READ_PLAN[2]),
                ("hand-side register", IDENTITY_READ_PLAN[3]),
            )
            for stage_name, (function_code, address, quantity) in stage_reads:
                identity_stage = stage_name
                transaction = read_registers(
                    transport,
                    slave_id=slave_id,
                    function_code=function_code,
                    address=address,
                    quantity=quantity,
                    deadline=deadline,
                )
                transactions_raw.append(transaction)
                identity_stage = "RTU silence after {}".format(stage_name)
                transport.require_silent_input(
                    INTER_FRAME_SILENCE_SECONDS, deadline
                )

            firmware_tx = transactions_raw[1]
            serial_tx = transactions_raw[2]
            side_tx = transactions_raw[3]
            side_value = side_tx.registers[0]
            identity_stage = "hand-side value validation"
            actual_side = _HAND_SIDE_VALUES.get(side_value)
            if actual_side is None:
                raise ReadOnlyIdentityError(
                    "hand side register returned unknown value {}".format(side_value)
                )
            if actual_side != expected_side:
                raise ReadOnlyIdentityError(
                    "hand side is {}, expected {}".format(actual_side, expected_side)
                )

            identity_stage = "serial-number decode"
            serial_number = decode_register_string(
                serial_tx.registers, "serial number"
            )
            identity_stage = "firmware-version decode"
            firmware_version = decode_register_string(
                firmware_tx.registers, "firmware version"
            )
        except (KeyboardInterrupt, SystemExit):
            raise
        except Exception as exc:
            raise ReadOnlyIdentityError(
                "official FC04/3000 connectivity ping succeeded; identity "
                "verification failed during {}: {}".format(
                    identity_stage, str(exc) or type(exc).__name__
                )
            ) from exc

        transactions = [transaction.as_dict() for transaction in transactions_raw]
        actual_function_codes = [item["function_code"] for item in transactions]
        if any(
            code not in (READ_HOLDING_REGISTERS, READ_INPUT_REGISTERS)
            for code in actual_function_codes
        ):
            raise ReadOnlyIdentityError("actual transcript contains a non-read function")
        result = {
            "slave_id": slave_id,
            "hand_side": actual_side,
            "hand_side_register": side_value,
            "serial_number": serial_number,
            "firmware_version": firmware_version,
            "hardware_type": None,
            "hardware_type_verified": False,
            "identity_complete_for_final_physical_config": False,
            "transactions": transactions,
            "modbus_function_codes_sent_by_this_process": actual_function_codes,
            "open_safety": open_safety,
        }
    except BaseException as exc:
        primary_error = exc

    close_error: Optional[BaseException] = None
    try:
        transport.close()
    except BaseException as exc:
        close_error = exc
    if primary_error is not None:
        if close_error is not None:
            if isinstance(primary_error, (KeyboardInterrupt, SystemExit)):
                raise primary_error from close_error
            raise ReadOnlyIdentityError(
                "{}; tty close also failed: {}".format(primary_error, close_error)
            ) from primary_error
        if isinstance(primary_error, (ReadOnlyIdentityError, KeyboardInterrupt, SystemExit)):
            raise primary_error
        raise ReadOnlyIdentityError(
            "read-only identity transaction failed: {}".format(primary_error)
        ) from primary_error
    if close_error is not None:
        if isinstance(close_error, (KeyboardInterrupt, SystemExit)):
            raise close_error
        raise ReadOnlyIdentityError("tty close failed: {}".format(close_error))
    if result is None:
        raise ReadOnlyIdentityError("read-only identity result is missing")
    return result


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", required=True, type=Path)
    parser.add_argument("--slave-id", required=True, type=int)
    parser.add_argument("--expected-side", required=True, choices=("left", "right"))
    parser.add_argument("--expected-vid", required=True)
    parser.add_argument("--expected-pid", required=True)
    parser.add_argument("--expected-id-path", required=True)
    parser.add_argument("--timeout-seconds", type=float, default=0.5)
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_arg_parser().parse_args(argv)
    try:
        adapter_before = inspect_adapter(
            args.port,
            expected_vid=args.expected_vid,
            expected_pid=args.expected_pid,
            expected_id_path=args.expected_id_path,
        )
        owners_before = tty_owner_pids(adapter_before["real_port"])
        if owners_before:
            raise ReadOnlyIdentityError(
                "tty already has owner PIDs: {}".format(
                    ",".join(str(pid) for pid in sorted(owners_before))
                )
            )

        def post_open_validator(transport: Any) -> Mapping[str, Any]:
            adapter_after = inspect_adapter(
                args.port,
                expected_vid=args.expected_vid,
                expected_pid=args.expected_pid,
                expected_id_path=args.expected_id_path,
            )
            if adapter_after != adapter_before:
                raise ReadOnlyIdentityError(
                    "adapter identity changed after tty open"
                )
            if transport.file_identity != adapter_after["file_identity"]:
                raise ReadOnlyIdentityError(
                    "opened fd does not match revalidated adapter"
                )
            owners_after = tty_owner_pids(adapter_after["real_port"])
            expected_owners = {os.getpid()}
            if owners_after != expected_owners:
                raise ReadOnlyIdentityError(
                    "tty owner set is {}, expected only this process {}".format(
                        sorted(owners_after), os.getpid()
                    )
                )
            return {
                "kernel_tiocexcl_acquired": True,
                "fuser_visible_owner_set_verified": True,
                "visible_owners_before_open": [],
                "visible_owners_after_open": sorted(owners_after),
                "effective_uid": os.geteuid(),
                "privileged_owner_visibility_verified": os.geteuid() == 0,
                "bus_exclusivity_fully_verified": False,
                "fd_identity_revalidated": True,
                "udev_identity_revalidated": True,
            }

        device = probe_identity(
            port=adapter_before["real_port"],
            slave_id=args.slave_id,
            expected_side=args.expected_side,
            timeout_seconds=args.timeout_seconds,
            expected_file_identity=adapter_before["file_identity"],
            post_open_validator=post_open_validator,
        )
    except (KeyError, ReadOnlyIdentityError) as exc:
        print("[revo2-read-only-identity] ERROR: {}".format(exc), file=sys.stderr)
        return 2

    function_codes = device["modbus_function_codes_sent_by_this_process"]
    only_reads = all(
        code in (READ_HOLDING_REGISTERS, READ_INPUT_REGISTERS)
        for code in function_codes
    )
    if not only_reads:
        print(
            "[revo2-read-only-identity] ERROR: transcript is not read-only",
            file=sys.stderr,
        )
        return 2
    report: Mapping[str, Any] = {
        "schema": REPORT_SCHEMA,
        "scope": "single_explicit_slave_identity_read_only",
        "safety": {
            "sdk_loaded": False,
            "auto_detect_or_slave_scan_used": False,
            "serial_modem_control_ioctls_sent_by_this_process": False,
            "serial_control_line_glitch_absence_electrically_proven": False,
            "allowed_modbus_function_codes": [
                READ_HOLDING_REGISTERS,
                READ_INPUT_REGISTERS,
            ],
            "modbus_function_codes_sent_by_this_process": function_codes,
            "modbus_write_function_codes_sent_by_this_process": not only_reads,
            "motion_commands_sent_by_this_process": False,
            "configuration_setters_called_by_this_process": False,
            "unit_mode_written_by_this_process": False,
            "power_cycle_requested_by_this_process": False,
            "open_settle_ms": int(OPEN_SETTLE_SECONDS * 1000),
            "rtu_inter_frame_silence_ms": INTER_FRAME_SILENCE_SECONDS * 1000,
            "firmware_self_motion_after_external_power_cycle_not_controlled": True,
            "kernel_tiocexcl_acquired": device["open_safety"][
                "kernel_tiocexcl_acquired"
            ],
            "fuser_visible_owner_set_verified": device["open_safety"][
                "fuser_visible_owner_set_verified"
            ],
            "privileged_owner_visibility_verified": device["open_safety"][
                "privileged_owner_visibility_verified"
            ],
            "bus_exclusivity_fully_verified": device["open_safety"][
                "bus_exclusivity_fully_verified"
            ],
        },
        "adapter": adapter_before,
        "device": device,
    }
    print(json.dumps(report, allow_nan=False, sort_keys=True, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = [
    "BAUDRATE",
    "CONNECTIVITY_PING",
    "FIRMWARE_REGISTER",
    "HAND_SIDE_REGISTER",
    "IDENTITY_READ_PLAN",
    "INTER_FRAME_SILENCE_SECONDS",
    "OPEN_SETTLE_SECONDS",
    "PosixSerialTransport",
    "READ_HOLDING_REGISTERS",
    "READ_INPUT_REGISTERS",
    "REPORT_SCHEMA",
    "ReadOnlyIdentityError",
    "ReadTransaction",
    "SERIAL_REGISTER",
    "build_arg_parser",
    "build_read_request",
    "crc16_modbus",
    "decode_register_string",
    "inspect_adapter",
    "main",
    "parse_udev_properties",
    "probe_identity",
    "read_registers",
    "tty_owner_pids",
]
