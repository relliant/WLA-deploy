"""Fail-closed identity checks for two Revo2 USB-to-RS485 adapters."""
from __future__ import annotations

from dataclasses import asdict, dataclass
import os
from pathlib import Path
import stat
import subprocess
from typing import Any, Callable, Dict, Mapping, Tuple


class HandIdentityError(RuntimeError):
    """A configured serial path cannot be proven to be the intended hand."""


@dataclass(frozen=True)
class AdapterExpectation:
    side: str
    port: str
    expected_serial: str = ""
    expected_id_path: str = ""
    expected_vid: str = "1a86"
    expected_pid: str = "7523"

    def __post_init__(self) -> None:
        if self.side not in ("left", "right"):
            raise ValueError("adapter side must be left or right")
        if not self.port or not os.path.isabs(self.port):
            raise ValueError("adapter port must be a non-empty absolute path")
        for name in (
            "expected_serial",
            "expected_id_path",
            "expected_vid",
            "expected_pid",
        ):
            if type(getattr(self, name)) is not str:
                raise ValueError(f"{name} must be str")


@dataclass(frozen=True)
class TtyIdentity:
    side: str
    configured_port: str
    real_port: str
    device_number: int
    vid: str
    pid: str
    serial: str
    id_path: str

    def as_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _default_udev_query(real_port: str) -> str:
    completed = subprocess.run(
        ("udevadm", "info", "--query=property", "--name", real_port),
        check=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        timeout=2.0,
    )
    if completed.returncode != 0:
        detail = completed.stderr.strip() or f"exit {completed.returncode}"
        raise HandIdentityError(f"udevadm failed for {real_port}: {detail}")
    return completed.stdout


def parse_udev_properties(text: str) -> Dict[str, str]:
    if type(text) is not str:
        raise HandIdentityError("udev property output must be str")
    properties: Dict[str, str] = {}
    for line_number, line in enumerate(text.splitlines(), 1):
        if not line:
            continue
        if "=" not in line:
            raise HandIdentityError(f"malformed udev property line {line_number}")
        key, value = line.split("=", 1)
        if not key or key in properties:
            raise HandIdentityError(f"duplicate/empty udev key on line {line_number}")
        properties[key] = value
    return properties


def probe_tty_identity(
    expectation: AdapterExpectation,
    *,
    require_stable_identity: bool,
    udev_query: Callable[[str], str] = _default_udev_query,
) -> TtyIdentity:
    """Resolve and verify one configured character device and udev identity."""
    if type(require_stable_identity) is not bool:
        raise HandIdentityError("require_stable_identity must be bool")
    configured = Path(expectation.port)
    if not configured.exists():
        raise HandIdentityError(
            f"{expectation.side} adapter path does not exist: {configured}"
        )
    real_port = os.path.realpath(str(configured))
    try:
        st = os.stat(real_port, follow_symlinks=True)
    except OSError as exc:
        raise HandIdentityError(
            f"cannot stat {expectation.side} adapter {real_port}: {exc}"
        ) from exc
    if not stat.S_ISCHR(st.st_mode):
        raise HandIdentityError(
            f"{expectation.side} adapter is not a character device: {real_port}"
        )
    properties = parse_udev_properties(udev_query(real_port))
    vid = properties.get("ID_VENDOR_ID", "").lower()
    pid = properties.get("ID_MODEL_ID", "").lower()
    serial = properties.get("ID_SERIAL_SHORT", "")
    id_path = properties.get("ID_PATH", "")
    if vid != expectation.expected_vid.lower() or pid != expectation.expected_pid.lower():
        raise HandIdentityError(
            f"{expectation.side} adapter VID:PID {vid}:{pid} does not match "
            f"{expectation.expected_vid.lower()}:{expectation.expected_pid.lower()}"
        )
    if require_stable_identity and not (
        expectation.expected_serial or expectation.expected_id_path
    ):
        raise HandIdentityError(
            f"{expectation.side} adapter requires expected_serial or expected_id_path"
        )
    if expectation.expected_serial and serial != expectation.expected_serial:
        raise HandIdentityError(
            f"{expectation.side} adapter serial {serial!r} does not match expected "
            f"{expectation.expected_serial!r}"
        )
    if expectation.expected_id_path and id_path != expectation.expected_id_path:
        raise HandIdentityError(
            f"{expectation.side} adapter ID_PATH {id_path!r} does not match expected "
            f"{expectation.expected_id_path!r}"
        )
    return TtyIdentity(
        side=expectation.side,
        configured_port=str(configured),
        real_port=real_port,
        device_number=int(st.st_rdev),
        vid=vid,
        pid=pid,
        serial=serial,
        id_path=id_path,
    )


def verify_distinct_adapters(
    left: TtyIdentity, right: TtyIdentity
) -> Tuple[TtyIdentity, TtyIdentity]:
    if left.side != "left" or right.side != "right":
        raise HandIdentityError("adapter identities must be ordered left, right")
    if left.real_port == right.real_port or left.device_number == right.device_number:
        raise HandIdentityError("left and right adapters resolve to the same tty device")
    if left.serial and right.serial and left.serial == right.serial:
        raise HandIdentityError("left and right adapters report the same USB serial")
    return left, right


def _plain_device_value(value: Any) -> Any:
    if value is None or type(value) in (str, int, float, bool):
        return value
    name = getattr(value, "name", None)
    if type(name) is str and name:
        return name
    text = str(value)
    enum_type, separator, member = text.rpartition(".")
    if (
        separator
        and member.isidentifier()
        and all(part.isidentifier() for part in enum_type.split("."))
    ):
        return member
    return text


def device_info_snapshot(info: Any) -> Dict[str, Any]:
    """Extract the SDK identity fields used by physical preflight evidence."""
    if info is None:
        raise HandIdentityError("device info is missing")
    out = {
        key: _plain_device_value(getattr(info, key, None))
        for key in (
            "hardware_type",
            "serial_number",
            "firmware_version",
            "sku_type",
            "description",
        )
    }
    if not out["hardware_type"] or not out["serial_number"]:
        raise HandIdentityError(
            "device info must include hardware_type and serial_number"
        )
    for predicate in ("uses_revo2_motor_api", "uses_revo2_touch_api"):
        method = getattr(info, predicate, None)
        if callable(method):
            try:
                out[predicate] = bool(method())
            except Exception as exc:
                raise HandIdentityError(f"device info {predicate} failed: {exc}") from exc
    return out


def serial_hand_side(serial: str) -> str | None:
    """Return the handedness encoded in a BrainCo serial, or None if unknown.

    Both field units follow "BCXT<L|R>...": the left hand is BCXTL1357J2500013
    and the right is BCXTR1357J2500010.  Returning None for anything else keeps
    this advisory -- it can reject a proven mismatch but never invent one.
    """

    if type(serial) is not str or len(serial) < 5:
        return None
    if not serial.startswith("BCXT"):
        return None
    return {"L": "left", "R": "right"}.get(serial[4].upper())


def verify_hand_device(
    side: str,
    snapshot: Mapping[str, Any],
    *,
    expected_serial: str,
    expected_hardware_type: str,
) -> None:
    if side not in ("left", "right"):
        raise HandIdentityError("hand side must be left or right")
    if type(expected_serial) is not str or not expected_serial:
        raise HandIdentityError(f"{side} hand expected serial is required")
    if type(expected_hardware_type) is not str or not expected_hardware_type:
        raise HandIdentityError(f"{side} hand expected hardware type is required")
    actual_serial = str(snapshot.get("serial_number", ""))
    actual_type = str(snapshot.get("hardware_type", ""))
    if actual_serial != expected_serial:
        raise HandIdentityError(
            f"{side} hand serial {actual_serial!r} does not match {expected_serial!r}"
        )
    if actual_type != expected_hardware_type:
        raise HandIdentityError(
            f"{side} hand hardware type {actual_type!r} does not match "
            f"{expected_hardware_type!r}"
        )
    # Nothing else here ties the device to `side`: serial, hardware type and the
    # API predicates are all side-agnostic, so transposing two serials in the
    # config passed every gate and drove one hand with the other's retargeting.
    # BrainCo encodes handedness in the serial ("BCXTL..." / "BCXTR..."), which
    # is checkable without an extra SDK call.  An unrecognised layout is left
    # alone rather than guessed, so this can only reject a proven mismatch.
    reported_side = serial_hand_side(actual_serial)
    if reported_side is not None and reported_side != side:
        raise HandIdentityError(
            f"{side} hand serial {actual_serial!r} identifies a "
            f"{reported_side} hand"
        )
    if snapshot.get("uses_revo2_motor_api") is not True:
        raise HandIdentityError(
            f"{side} hand does not positively report Revo2 motor API support"
        )


__all__ = [
    "AdapterExpectation",
    "HandIdentityError",
    "TtyIdentity",
    "device_info_snapshot",
    "parse_udev_properties",
    "probe_tty_identity",
    "verify_distinct_adapters",
    "verify_hand_device",
]
