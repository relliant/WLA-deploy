"""Thin async wrapper around the BrainCo Stark SDK for the Revo2 hand (RS-485).

Goal: decouple our code from the SDK surface. Business/teleop logic depends on
this small interface (connect / read_state / move), not on bc_stark_sdk directly.
All motion commands are sanitized through revo2_control.safety first.

The SDK is imported lazily so this module (and safety.py) can be imported and
unit-tested on machines without the native wheel or hardware.

Note on discovery: on the Jetson Orin, the SDK's list_available_ports() /
auto_detect_modbus_revo2() return nothing for the CH340, but
available_usb_ports(vid, pid) does find /dev/ttyUSB0. So we discover the port by
known USB-serial VID/PID and open it directly (Baud460800, slave_id 127 default).
"""
from __future__ import annotations

import asyncio
import inspect
import json
from dataclasses import dataclass
from typing import List, Optional, Sequence

from .sdk_diagnostics import traced_call
from .safety import (
    MOVE_DURATION_MAX_MS,
    MOVE_DURATION_MIN_MS,
    NUM_FINGERS,
    build_single_finger_target,
    clamp_durations,
    clamp_positions,
)

# Known USB-serial adapter VID/PIDs to probe when no port is given.
# CH340 (the adapter wired to this Orin) first; FTDI / CP210x as fallbacks.
_KNOWN_USB_SERIAL = [
    (0x1A86, 0x7523),  # CH340
    (0x0403, 0x6001),  # FTDI FT232
    (0x0403, 0x6015),  # FTDI FT231X
    (0x10C4, 0xEA60),  # CP210x
]
DEFAULT_BAUD = 460800
DEFAULT_SLAVE_ID = 127
SDK_OPEN_SETTLE_SECONDS = 0.500
SDK_CLOSE_SETTLE_SECONDS = 1.000
TOUCH_FINGER_NAMES = ["Thumb", "Index", "Middle", "Ring", "Pinky"]
PRESSURE_PART_NAMES = TOUCH_FINGER_NAMES + ["Palm"]


class IncompleteTouchSensorMask(RuntimeError):
    """A real enable-register read omitted one or more requested fingers."""

    def __init__(self, expected: int, actual: int) -> None:
        self.expected = expected
        self.actual = actual
        self.missing_bits = expected & ~actual
        super().__init__(
            f"touch sensor enable mask mismatch: expected 0x{expected:02x}, "
            f"got 0x{actual:02x}"
        )


class SDKTransportCloseUnconfirmed(RuntimeError):
    """The serial owner must exit before another SDK client can be opened."""


class SDKTransportOperationError(RuntimeError):
    """A native SDK transaction failed; its shared transport must be retired."""


async def _await_sdk_transport(operation, method, *args):
    async def invoke():
        # Invoke inside the observed coroutine so synchronous SDK failures
        # receive the same trace and transport type as failures while awaiting.
        return await method(*args)

    try:
        return await traced_call(f"sdk.{operation}", invoke())
    except Exception as exc:
        # Keep decoded-data validation outside this boundary. A valid reply
        # with unusable optional values does not poison the shared SDK client.
        raise SDKTransportOperationError(
            f"{operation}: {type(exc).__name__}: {exc}"
        ) from exc


def _sdk():
    from bc_stark_sdk import main_mod as m  # lazy: only needed when talking to hw
    return m


def resolve_sdk_baudrate(sdk, baudrate):
    """Resolve an integer baud rate to the enum required by the vendor SDK."""
    value = DEFAULT_BAUD if baudrate is None else baudrate
    if isinstance(value, bool):
        raise TypeError("baudrate must not be bool")
    if not isinstance(value, int):
        return value

    baudrate_type = getattr(sdk, "Baudrate", None)
    if baudrate_type is None:
        raise RuntimeError("SDK does not expose Baudrate")
    named = getattr(baudrate_type, f"Baud{value}", None)
    if named is not None:
        return named
    from_int = getattr(baudrate_type, "from_int", None)
    if callable(from_int):
        return from_int(value)
    raise ValueError(f"SDK does not support integer baudrate {value}")


async def settle_sdk_transport_open() -> None:
    """Wait for the vendor transport worker before its first register read."""
    await asyncio.sleep(SDK_OPEN_SETTLE_SECONDS)


async def close_sdk_transport(sdk, client) -> None:
    """Close the vendor transport and let its callback worker drain."""
    async def invoke_close():
        completion = sdk.modbus_close(client)
        if inspect.isawaitable(completion):
            await completion

    await traced_call("sdk.modbus_close", invoke_close())
    await asyncio.sleep(SDK_CLOSE_SETTLE_SECONDS)


def _discover_port(m) -> Optional[str]:
    """Return the first /dev/ttyUSB* matching a known USB-serial VID/PID, or None."""
    for vid, pid in _KNOWN_USB_SERIAL:
        try:
            raw = m.available_usb_ports(vid, pid)
        except Exception:
            continue
        try:
            text = raw.decode("utf-8") if isinstance(raw, (bytes, bytearray)) else raw
            ports = json.loads(text)
        except Exception:
            ports = []
        if ports:
            return ports[0].get("port_name")
    return None


@dataclass
class HandState:
    """Snapshot of motor status, decoupled from the SDK status object."""
    positions: List[int]
    speeds: List[int]
    currents: List[int]
    states: List[int]

    @property
    def description(self) -> str:
        return ("pos={} speed={} cur={} state={}"
                .format(self.positions, self.speeds, self.currents, self.states))


@dataclass
class TouchFingerState:
    """One finger's normalized touch fields, independent of SDK object shape."""
    name: str
    normal_forces: List[int]
    tangential_forces: List[int]
    tangential_directions: List[int]
    proximity: List[int]
    status: int

    @property
    def normal_total(self) -> int:
        return sum(self.normal_forces)

    @property
    def tangential_total(self) -> int:
        return sum(self.tangential_forces)

    @property
    def proximity_max(self) -> int:
        return max(self.proximity) if self.proximity else 0


@dataclass
class TouchState:
    """Five-finger touch snapshot in SDK finger order."""
    fingers: List[TouchFingerState]


@dataclass
class PressurePartState:
    """One pressure-touch summary value, in SDK-reported mN units."""
    name: str
    summary_mn: int


@dataclass
class PressureTouchState:
    """Revo2TouchPressure / Modulus pressure snapshot."""
    parts: List[PressurePartState]
    detail: List[int]


@dataclass
class ArrayPressureFingerState:
    """One ArrayPressure finger's 3D force + 2-axis torque."""
    name: str
    fx_n: float
    fy_n: float
    fz_n: float
    mx_nm: float
    my_nm: float
    status_ok: bool


@dataclass
class ArrayPressureState:
    """Revo2 ArrayPressure snapshot."""
    sensor_status: int
    warmup_complete: bool
    fingers: List[ArrayPressureFingerState]


@dataclass
class HandObservation:
    """Combined force/load observation for the visualization HUD."""
    state: HandState
    touch: Optional[TouchState] = None
    pressure_touch: Optional[PressureTouchState] = None
    array_pressure: Optional[ArrayPressureState] = None
    touch_error: Optional[str] = None
    pressure_error: Optional[str] = None
    array_pressure_error: Optional[str] = None


_TOUCH_LABELS_ZH = {
    "Thumb": "拇",
    "Index": "食",
    "Middle": "中",
    "Ring": "无",
    "Pinky": "小",
    "Palm": "掌",
}


def _format_current_list(currents: Sequence[int]) -> str:
    return ",".join("{:+d}".format(int(v)) for v in currents)


def _format_finger_values(fingers: Sequence[TouchFingerState], value_fn) -> str:
    parts = []
    for finger in fingers:
        label = _TOUCH_LABELS_ZH.get(finger.name, finger.name)
        parts.append("{}{}".format(label, int(value_fn(finger))))
    return " ".join(parts)


def _format_pressure_values(parts_in: Sequence[PressurePartState]) -> str:
    parts = []
    for part in parts_in:
        label = _TOUCH_LABELS_ZH.get(part.name, part.name)
        parts.append("{}{}".format(label, int(part.summary_mn)))
    return " ".join(parts)


def _format_array_fz(fingers: Sequence[ArrayPressureFingerState]) -> str:
    parts = []
    for finger in fingers:
        label = _TOUCH_LABELS_ZH.get(finger.name, finger.name)
        parts.append("{}{:+.2f}".format(label, finger.fz_n))
    return " ".join(parts)


def format_hand_observation(obs: Optional[HandObservation]) -> str:
    """Compact one-line touch/load observation for the visualization HUD."""
    if obs is None:
        return "触觉/力观测: 未连接"
    parts = [
        "触觉/力观测",
        "力(电流代理) cur=[{}]".format(_format_current_list(obs.state.currents)),
    ]
    if obs.touch is None:
        msg = obs.touch_error or "无触觉数据"
        parts.append("触觉: {}".format(msg))
    else:
        fingers = obs.touch.fingers
        parts.append("触觉raw N=[{}]".format(
            _format_finger_values(fingers, lambda f: f.normal_total)))
        parts.append("T=[{}]".format(
            _format_finger_values(fingers, lambda f: f.tangential_total)))
        parts.append("P=[{}]".format(
            _format_finger_values(fingers, lambda f: f.proximity_max)))
        parts.append("st=[{}]".format(
            ",".join(str(int(f.status)) for f in fingers)))
    if obs.pressure_touch is not None:
        parts.append("压力mN=[{}]".format(
            _format_pressure_values(obs.pressure_touch.parts)))
        parts.append("detail={}".format(len(obs.pressure_touch.detail)))
    if obs.array_pressure is not None:
        parts.append("阵列3D Fz=[{}]N".format(
            _format_array_fz(obs.array_pressure.fingers)))
        parts.append("ready={}".format(1 if obs.array_pressure.warmup_complete else 0))
        parts.append("ok=[{}]".format(
            ",".join("1" if f.status_ok else "0"
                     for f in obs.array_pressure.fingers)))
    return " | ".join(parts)


def _trim_trailing_zeroes(values: Sequence[int]) -> List[int]:
    out = [int(v) for v in values]
    while len(out) > 1 and out[-1] == 0:
        out.pop()
    return out


def _touch_int(item, name: str) -> int:
    return int(getattr(item, name, 0) or 0)


def _touch_finger_from_sdk(name: str, item) -> TouchFingerState:
    normal = _trim_trailing_zeroes([
        _touch_int(item, "normal_force1"),
        _touch_int(item, "normal_force2"),
        _touch_int(item, "normal_force3"),
    ])
    tangential = _trim_trailing_zeroes([
        _touch_int(item, "tangential_force1"),
        _touch_int(item, "tangential_force2"),
        _touch_int(item, "tangential_force3"),
    ])
    directions = _trim_trailing_zeroes([
        _touch_int(item, "tangential_direction1"),
        _touch_int(item, "tangential_direction2"),
        _touch_int(item, "tangential_direction3"),
    ])
    proximity = _trim_trailing_zeroes([
        _touch_int(item, "self_proximity1"),
        _touch_int(item, "self_proximity2"),
        _touch_int(item, "mutual_proximity"),
    ])
    return TouchFingerState(
        name=name,
        normal_forces=normal,
        tangential_forces=tangential,
        tangential_directions=directions,
        proximity=proximity,
        status=_touch_int(item, "status"),
    )


def _signed_i16(value: int) -> int:
    v = int(value)
    if v < 0:
        return v
    v = v & 0xFFFF
    return v - 0x10000 if v & 0x8000 else v


def _array_pressure_from_sdk(raw) -> ArrayPressureState:
    status = dict(raw.get("status", {})) if isinstance(raw, dict) else {}
    data = list(raw.get("data", [])) if isinstance(raw, dict) else []
    sensor_status = int(status.get("sensor_status", 0) or 0)
    warmup_complete = bool(status.get("warmup_complete", False))
    fingers = []
    for i, name in enumerate(TOUCH_FINGER_NAMES):
        base = i * 5
        vals = data[base:base + 5]
        if len(vals) < 5:
            vals = vals + [0] * (5 - len(vals))
        fx, fy, fz, mx, my = [_signed_i16(v) / 100.0 for v in vals]
        status_ok = not bool((sensor_status >> i) & 1)
        fingers.append(ArrayPressureFingerState(
            name=name,
            fx_n=fx,
            fy_n=fy,
            fz_n=fz,
            mx_nm=mx,
            my_nm=my,
            status_ok=status_ok,
        ))
    return ArrayPressureState(
        sensor_status=sensor_status,
        warmup_complete=warmup_complete,
        fingers=fingers,
    )


class Revo2Hand:
    """Minimal control surface for one Revo2 hand over Modbus/RS-485."""

    def __init__(self, client, slave_id: int, info=None):
        self._client = client
        self._slave_id = slave_id
        self._info = info

    @classmethod
    async def connect(cls, port: Optional[str] = None,
                      baudrate: Optional[int] = None,
                      slave_id: Optional[int] = None,
                      strict_hardware_type: bool = False) -> "Revo2Hand":
        """Connect to a Revo2 hand over RS-485/Modbus.

        port: explicit /dev/tty* or None to auto-discover via known VID/PID.
        baudrate: int bps (e.g. 460800) or SDK Baudrate enum; defaults to 460800.
        slave_id: device id; defaults to 127.
        strict_hardware_type: fail and close when the SDK register-map selection
            cannot be confirmed.  Production physical agents must set this;
            the legacy default remains false for backward compatibility.
        """
        if type(strict_hardware_type) is not bool:
            raise TypeError("strict_hardware_type must be bool")
        m = _sdk()
        m.init_logging()

        if port is None:
            port = _discover_port(m)
            if port is None:
                raise RuntimeError("No USB-serial adapter found (CH340/FTDI/CP210x). "
                                   "Is the hand plugged in and ch341 loaded?")

        br = resolve_sdk_baudrate(m, baudrate)

        sid = DEFAULT_SLAVE_ID if slave_id is None else slave_id
        client = await traced_call("sdk.modbus_open", m.modbus_open(port, br))
        try:
            await settle_sdk_transport_open()

            # Read device info first, then tell the SDK the real hardware type so it
            # uses the correct register map (this hand is Revo2Touch, not Revo2Basic).
            info = await traced_call("sdk.get_device_info", client.get_device_info(sid))
            try:
                await traced_call("sdk.set_hardware_type", client.set_hardware_type(sid, info.hardware_type))
            except Exception as exc:
                if strict_hardware_type:
                    raise RuntimeError(
                        "failed to select the Revo2 hardware register map"
                    ) from exc
                # Legacy GUI/read-only behavior is preserved.  Production code must
                # opt into the strict branch above instead of accepting this path.
                pass
        except BaseException as operation_error:
            try:
                await close_sdk_transport(m, client)
            except BaseException as close_error:
                raise SDKTransportCloseUnconfirmed(
                    f"transport_close_unconfirmed:connect:"
                    f"{type(operation_error).__name__}:{operation_error};"
                    f"close:{type(close_error).__name__}:{close_error}"
                ) from close_error
            raise

        return cls(client, sid, info)

    @property
    def slave_id(self) -> int:
        return self._slave_id

    @property
    def info(self):
        return self._info

    async def device_info(self):
        self._info = await traced_call("sdk.get_device_info", self._client.get_device_info(self._slave_id))
        return self._info

    async def set_unit_mode_normalized(self) -> None:
        m = _sdk()
        await traced_call("sdk.set_finger_unit_mode", self._client.set_finger_unit_mode(self._slave_id, m.FingerUnitMode.Normalized))

    async def read_state(self) -> HandState:
        st = await _await_sdk_transport(
            "get_motor_status", self._client.get_motor_status, self._slave_id
        )
        return HandState(
            positions=list(st.positions),
            speeds=list(st.speeds),
            currents=list(st.currents),
            states=[int(s) for s in st.states],
        )

    async def enable_touch_sensors(self, bits: int = 0x1F) -> None:
        """Enable capacitive touch sensors through the SDK.

        ``bits`` follows the SDK convention: bit0..bit4 are thumb..pinky.
        This does not command hand motion; it only enables touch reporting.
        """
        setup = getattr(self._client, "touch_sensor_setup", None)
        if setup is None:
            raise RuntimeError("touch sensor setup API not available")
        await _await_sdk_transport("touch_sensor_setup", setup, self._slave_id, int(bits))

    async def verify_touch_sensors_enabled(self, bits: int = 0x1F) -> int:
        """Return the enabled touch mask and reject an incomplete setup.

        BrainCo's Revo2Touch reference sequence verifies this register after
        the one-second sensor startup delay.  Keeping the check in the hardware
        wrapper lets the worker distinguish a real tactile setup from corrupt
        data returned by a partially initialized sensor path.
        """
        getter = getattr(self._client, "get_touch_sensor_enabled", None)
        if getter is None:
            raise RuntimeError("touch sensor enabled-status API not available")
        expected = int(bits) & 0x1F
        enabled = int(await _await_sdk_transport(
            "get_touch_sensor_enabled", getter, self._slave_id
        ))
        if enabled & expected != expected:
            raise IncompleteTouchSensorMask(expected, enabled)
        return enabled

    async def reset_touch_sensors(self, bits: int) -> None:
        """Reset selected tactile acquisition channels without commanding motion."""
        reset = getattr(self._client, "touch_sensor_reset", None)
        if reset is None:
            raise RuntimeError("touch sensor reset API not available")
        mask = int(bits)
        if not 0 < mask <= 0x1F:
            raise ValueError("touch sensor reset mask must select one to five fingers")
        await _await_sdk_transport("touch_sensor_reset", reset, self._slave_id, mask)

    async def read_touch(self) -> TouchState:
        """Read and normalize Revo2 capacitive touch status.

        BrainCo's Python SDK exposes ``get_touch_sensor_status`` as a list of
        five SDK objects. Revo2 Touch uses one force/proximity group per finger;
        Revo1/advanced variants can expose more groups. We preserve all present
        groups and trim only unused trailing zero fields.
        """
        get_status = getattr(self._client, "get_touch_sensor_status", None)
        if get_status is None:
            raise RuntimeError("touch sensor API not available")
        raw = await traced_call("sdk.get_touch_sensor_status", get_status(self._slave_id))
        items = list(raw or [])
        fingers = [
            _touch_finger_from_sdk(name, item)
            for name, item in zip(TOUCH_FINGER_NAMES, items[:5])
        ]
        return TouchState(fingers=fingers)

    async def read_touch_raw_fixed(self) -> dict:
        """Read the production Revo2Touch fixed-shape raw snapshot.

        This deliberately differs from the legacy visualisation wrapper above:
        exactly five physical fingers are required and only each finger's first
        Revo2 sensor group is retained.  Zero is data and is never trimmed.
        """
        get_status = getattr(self._client, "get_touch_sensor_status", None)
        if get_status is None:
            raise RuntimeError("touch sensor API not available")
        items = list((await _await_sdk_transport(
            "get_touch_sensor_status", get_status, self._slave_id
        )) or [])
        if len(items) != 5:
            raise RuntimeError(
                f"Revo2Touch status must contain exactly 5 fingers, got {len(items)}"
            )

        def required_int(item, field: str, finger_index: int) -> int:
            if not hasattr(item, field):
                raise RuntimeError(
                    f"touch finger {finger_index} missing required field {field}"
                )
            value = getattr(item, field)
            if type(value) is not int:
                raise RuntimeError(
                    f"touch finger {finger_index} field {field} must be a built-in int"
                )
            return value

        field_map = {
            "normal": "normal_force1",
            "tangential": "tangential_force1",
            "direction": "tangential_direction1",
            "proximity": "self_proximity1",
            "status": "status",
        }
        return {
            output_name: [
                required_int(item, sdk_name, index)
                for index, item in enumerate(items)
            ]
            for output_name, sdk_name in field_map.items()
        }

    async def read_pressure_data_type(self) -> str:
        """Return the configured Pressure raw/calibrated/force mode by name."""
        getter = getattr(self._client, "get_modulus_touch_data_type", None)
        if getter is None:
            raise RuntimeError("pressure touch data-type API not available")
        value = await _await_sdk_transport("get_modulus_touch_data_type", getter, self._slave_id)
        name = getattr(value, "name", None)
        result = name if isinstance(name, str) and name else str(value)
        if not result:
            raise RuntimeError("pressure touch data type is empty")
        return result

    async def read_pressure_summary_raw(self) -> List[int]:
        """Read exactly five-finger-plus-palm Pressure summary values."""
        getter = getattr(self._client, "get_modulus_touch_summary", None)
        if getter is None:
            raise RuntimeError("pressure touch summary API not available")
        values = list((await _await_sdk_transport(
            "get_modulus_touch_summary", getter, self._slave_id
        )) or [])
        if len(values) != 6:
            raise RuntimeError(
                f"pressure summary must contain exactly 6 values, got {len(values)}"
            )
        if any(type(value) is not int for value in values):
            raise RuntimeError("pressure summary values must be built-in ints")
        return values

    async def read_pressure_detail_raw(self) -> List[int]:
        """Read exactly 91 Pressure taxels (5x9 finger + 46 palm)."""
        getter = getattr(self._client, "get_modulus_touch_data", None)
        if getter is None:
            raise RuntimeError("pressure touch detail API not available")
        values = list((await _await_sdk_transport(
            "get_modulus_touch_data", getter, self._slave_id
        )) or [])
        if len(values) != 91:
            raise RuntimeError(
                f"pressure detail must contain exactly 91 values, got {len(values)}"
            )
        if any(type(value) is not int for value in values):
            raise RuntimeError("pressure detail values must be built-in ints")
        return values

    async def read_array_pressure_raw(self) -> dict:
        """Read an exact 25-register ArrayPressure sample without padding."""
        getter = getattr(self._client, "get_array_pressure_touch_data", None)
        if getter is None:
            raise RuntimeError("array pressure API not available")
        value = await _await_sdk_transport("get_array_pressure_touch_data", getter, self._slave_id)
        if not isinstance(value, dict):
            raise RuntimeError("array pressure response must be a dict")
        status = value.get("status")
        if not isinstance(status, dict):
            raise RuntimeError("array pressure status must be a dict")
        if "sensor_status" not in status or "warmup_complete" not in status:
            raise RuntimeError("array pressure status fields are incomplete")
        raw = list(value.get("data", []))
        if len(raw) != 25:
            raise RuntimeError(
                f"array pressure must contain exactly 25 values, got {len(raw)}"
            )
        for index, component in enumerate(raw):
            if type(component) is not int or not 0 <= component <= 0xFFFF:
                raise RuntimeError(
                    f"array pressure raw[{index}] must be uint16, got {component}"
                )
        sensor_status = status["sensor_status"]
        if type(sensor_status) is not int or not 0 <= sensor_status <= 0x1F:
            raise RuntimeError("array pressure sensor_status must fit five bits")
        warmup = status["warmup_complete"]
        if type(warmup) is not bool:
            raise RuntimeError("array pressure warmup_complete must be bool")
        return {
            "values_u16": raw,
            "sensor_status": sensor_status,
            "warmup_complete": warmup,
        }

    async def read_pressure_touch(self) -> PressureTouchState:
        """Read Revo2TouchPressure summary + detailed pressure data."""
        get_summary = getattr(self._client, "get_modulus_touch_summary", None)
        get_detail = getattr(self._client, "get_modulus_touch_data", None)
        if get_summary is None:
            raise RuntimeError("pressure touch summary API not available")
        if get_detail is None:
            raise RuntimeError("pressure touch detail API not available")
        summary = [int(v) for v in (await traced_call("sdk.get_modulus_touch_summary", get_summary(self._slave_id)) or [])]
        detail = [int(v) for v in (await traced_call("sdk.get_modulus_touch_data", get_detail(self._slave_id)) or [])]
        parts = [
            PressurePartState(name=name, summary_mn=value)
            for name, value in zip(PRESSURE_PART_NAMES, summary[:6])
        ]
        return PressureTouchState(parts=parts, detail=detail)

    async def read_array_pressure(self) -> ArrayPressureState:
        """Read Revo2 ArrayPressure 3D force/torque data."""
        get_data = getattr(self._client, "get_array_pressure_touch_data", None)
        if get_data is None:
            raise RuntimeError("array pressure API not available")
        raw = await traced_call("sdk.get_array_pressure_touch_data", get_data(self._slave_id))
        return _array_pressure_from_sdk(raw)

    async def read_observation(self) -> HandObservation:
        """Read motor load/current plus all best-effort touch modalities."""
        state = await self.read_state()
        touch = None
        pressure = None
        array_pressure = None
        touch_error = None
        pressure_error = None
        array_pressure_error = None
        try:
            touch = await self.read_touch()
        except Exception as e:
            touch_error = str(e)
        try:
            pressure = await self.read_pressure_touch()
        except Exception as e:
            pressure_error = str(e)
        try:
            array_pressure = await self.read_array_pressure()
        except Exception as e:
            array_pressure_error = str(e)
        return HandObservation(
            state=state,
            touch=touch,
            pressure_touch=pressure,
            array_pressure=array_pressure,
            touch_error=touch_error,
            pressure_error=pressure_error,
            array_pressure_error=array_pressure_error,
        )

    async def move(
        self,
        positions: Sequence[float],
        durations_ms: Sequence[float],
        min_ms: int = MOVE_DURATION_MIN_MS,
        max_ms: int = MOVE_DURATION_MAX_MS,
    ) -> List[int]:
        """Move all fingers to clamped positions over clamped durations.

        Returns the actually-sent (clamped) positions so callers can log/verify.
        """
        pos = clamp_positions(positions)
        dur = clamp_durations(durations_ms, min_ms=min_ms, max_ms=max_ms)
        await traced_call(
            "sdk.set_finger_positions_and_durations",
            self._client.set_finger_positions_and_durations(self._slave_id, pos, dur),
            arguments=dict(positions_raw=pos, durations_ms=dur),
        )
        return pos

    async def stop(self) -> None:
        """Stop all six motors through the vendor speed-control primitive.

        BrainCo SDK 2.0.2 documents speed ``0`` as ``stop`` and its official
        Revo2 demo uses the six-channel speed API for an all-motor stop.  This
        is deliberately not called a hold: the SDK exposes no independently
        verified position-hold primitive, and resending a measured position
        would be a new trajectory command rather than an emergency stop.
        """
        stop_all = getattr(self._client, "set_finger_speeds", None)
        if stop_all is None:
            raise RuntimeError("all-motor stop API is not available")
        await traced_call("sdk.set_finger_speeds", stop_all(self._slave_id, [0] * NUM_FINGERS),
                          arguments=dict(speeds_raw=[0] * NUM_FINGERS))

    async def move_one(
        self,
        finger: int,
        value: float,
        duration_ms: int = 800,
        min_ms: int = MOVE_DURATION_MIN_MS,
        max_ms: int = MOVE_DURATION_MAX_MS,
    ) -> List[int]:
        """Move ONE finger to value, holding all others at their CURRENT position.

        Reads the live motor status first and reuses those positions as the hold
        target, so resting fingers do not move (unlike a fixed absolute vector).
        Returns the actually-sent (clamped) 6-vector.
        """
        state = await self.read_state()
        target = build_single_finger_target(state.positions, finger, value)
        return await self.move(target, [duration_ms] * NUM_FINGERS,
                               min_ms=min_ms, max_ms=max_ms)

    async def open_hand(self, duration_ms: int = 800) -> List[int]:
        """Fully open all fingers (all zeros)."""
        return await self.move([0] * NUM_FINGERS, [duration_ms] * NUM_FINGERS)

    async def close(self) -> None:
        m = _sdk()
        await close_sdk_transport(m, self._client)
