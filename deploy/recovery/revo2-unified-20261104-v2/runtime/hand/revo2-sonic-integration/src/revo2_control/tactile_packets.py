"""Strict fixed-shape builders for the independent ``revo2.tactile.v1`` flow."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Mapping, Sequence, Tuple

from .sonic_contract import ContractError, TACTILE_MODALITIES, validate_tactile


FINGER_ORDER: Tuple[str, ...] = ("thumb", "index", "middle", "ring", "pinky")


def _int_vector(value: Any, length: int, path: str) -> list[int]:
    if type(value) not in (list, tuple) or len(value) != length:
        raise ContractError(f"{path} must contain exactly {length} values")
    result = []
    for index, component in enumerate(value):
        if type(component) is not int:
            raise ContractError(f"{path}[{index}] must be a built-in int")
        result.append(component)
    return result


def _nonnegative_ns(value: Any, path: str) -> int:
    if type(value) is not int or value < 0:
        raise ContractError(f"{path} must be a non-negative built-in int")
    return value


def _signed_i16(value: int) -> int:
    if not 0 <= value <= 0xFFFF:
        raise ContractError(f"array pressure value must be uint16, got {value}")
    return value - 0x10000 if value & 0x8000 else value


@dataclass
class TactilePacketFactory:
    """Allocate independent sequence numbers for each side and modality."""

    agent_boot_id: str
    calibration_id: str = "none"
    _next_seq: Dict[Tuple[str, str], int] = field(default_factory=dict, init=False)

    def __post_init__(self) -> None:
        if type(self.agent_boot_id) is not str or not self.agent_boot_id:
            raise ValueError("agent_boot_id must be a non-empty str")
        if type(self.calibration_id) is not str or not self.calibration_id:
            raise ValueError("calibration_id must be a non-empty str")

    def _envelope(
        self,
        *,
        side: str,
        modality: str,
        hardware_type: str,
        sample_ns: int,
        publish_ns: int,
        present: bool,
        valid: bool,
        status: Mapping[str, Any],
        raw: Mapping[str, Any],
        derived: Mapping[str, Any],
        derived_valid: bool,
        derived_error: str,
        derived_schema_version: str,
        error: str,
    ) -> Dict[str, Any]:
        if side not in ("left", "right"):
            raise ContractError("tactile side must be left or right")
        if modality not in TACTILE_MODALITIES:
            raise ContractError(f"unsupported tactile modality {modality!r}")
        sample = _nonnegative_ns(sample_ns, "sample_ns")
        publish = _nonnegative_ns(publish_ns, "publish_ns")
        if publish < sample:
            raise ContractError("publish_ns must not precede sample_ns")
        key = (side, modality)
        seq = self._next_seq.get(key, 0)
        packet = {
            "schema": "revo2.tactile.v1",
            "agent_boot_id": self.agent_boot_id,
            "side": side,
            "modality": modality,
            "sample_seq": seq,
            "sample_agent_monotonic_ns": sample,
            "publish_agent_monotonic_ns": publish,
            "sample_age_ms_at_send": (publish - sample) / 1_000_000.0,
            "hardware_type": hardware_type,
            "present": present,
            "valid": valid,
            "status": dict(status),
            "raw": dict(raw),
            "derived": dict(derived),
            "derived_valid": derived_valid,
            "derived_error": derived_error,
            "derived_schema_version": derived_schema_version,
            "calibration_id": self.calibration_id,
            "error": error,
        }
        validate_tactile(packet)
        self._next_seq[key] = seq + 1
        return packet

    def touch(
        self, *, side: str, hardware_type: str, sample_ns: int,
        publish_ns: int, raw: Mapping[str, Any],
    ) -> Dict[str, Any]:
        expected = ("normal", "tangential", "direction", "proximity", "status")
        if type(raw) is not dict or set(raw) != set(expected):
            raise ContractError(f"touch raw fields must be exactly {list(expected)}")
        fixed = {key: _int_vector(raw[key], 5, f"touch.{key}") for key in expected}
        if any(
            not 0 <= value <= 0xFFFF
            for value in fixed["status"]
        ):
            raise ContractError("touch.status must be packed uint16")
        # Revo2 Modbus encodes the sensor packet counter in the high byte and
        # health flags in the low byte: bit0 raw-value error, bit1 stale data,
        # bit2 trigger timeout. The counter is evidence of fresh data, not an
        # error; preserve the full word and derive validity from the flags.
        finger_valid = [(value & 0xFF) == 0 for value in fixed["status"]]
        valid = all(finger_valid)
        return self._envelope(
            side=side, modality="touch", hardware_type=hardware_type,
            sample_ns=sample_ns, publish_ns=publish_ns, present=True, valid=valid,
            status={"finger_valid": finger_valid}, raw=fixed, derived={},
            derived_valid=False, derived_error="unit-not-validated",
            derived_schema_version="none", error="" if valid else "touch_status_error",
        )

    def pressure(
        self, *, side: str, modality: str, hardware_type: str,
        sample_ns: int, publish_ns: int, values: Sequence[Any], data_type: str,
    ) -> Dict[str, Any]:
        if modality not in ("pressure_summary", "pressure_detail"):
            raise ContractError("pressure modality must be summary or detail")
        if type(data_type) is not str or not data_type:
            raise ContractError("pressure data_type must be a non-empty str")
        length = 6 if modality == "pressure_summary" else 91
        fixed = _int_vector(values, length, f"{modality}.values")
        return self._envelope(
            side=side, modality=modality, hardware_type=hardware_type,
            sample_ns=sample_ns, publish_ns=publish_ns, present=True, valid=True,
            status={"data_type": data_type},
            raw={"values": fixed, "data_type": data_type}, derived={},
            derived_valid=False, derived_error="physical-unit-not-validated",
            derived_schema_version="none", error="",
        )

    def array_pressure(
        self, *, side: str, hardware_type: str, sample_ns: int,
        publish_ns: int, values_u16: Sequence[Any], sensor_status: int,
        warmup_complete: bool,
    ) -> Dict[str, Any]:
        raw_u16 = _int_vector(values_u16, 25, "array_pressure.values_u16")
        if type(sensor_status) is not int or not 0 <= sensor_status <= 0x1F:
            raise ContractError("array_pressure.sensor_status must fit five bits")
        if type(warmup_complete) is not bool:
            raise ContractError("array_pressure.warmup_complete must be bool")
        signed = [_signed_i16(component) for component in raw_u16]
        force = []
        torque = []
        for index in range(5):
            base = index * 5
            force.append([component / 100.0 for component in signed[base:base + 3]])
            torque.append([component / 100.0 for component in signed[base + 3:base + 5]])
        status_ok = [not bool((sensor_status >> index) & 1) for index in range(5)]
        valid = warmup_complete and all(status_ok)
        error_parts = []
        if not warmup_complete:
            error_parts.append("not_warmed_up")
        if not all(status_ok):
            error_parts.append("sensor_status_error")
        return self._envelope(
            side=side, modality="array_pressure", hardware_type=hardware_type,
            sample_ns=sample_ns, publish_ns=publish_ns, present=True, valid=valid,
            status={
                "sensor_status": sensor_status,
                "warmup_complete": warmup_complete,
                "status_ok": status_ok,
            },
            raw={"values_u16": raw_u16},
            derived={"force_n": force, "torque_nm": torque, "status_ok": status_ok},
            derived_valid=valid,
            derived_error="" if valid else ",".join(error_parts),
            derived_schema_version="array-pressure-int16-div100-v1",
            error="" if valid else ",".join(error_parts),
        )

    def unavailable(
        self, *, side: str, modality: str, hardware_type: str,
        sample_ns: int, publish_ns: int, present: bool, error: str,
    ) -> Dict[str, Any]:
        if type(present) is not bool or type(error) is not str or not error:
            raise ContractError("unavailable tactile sample requires present bool and error")
        return self._envelope(
            side=side, modality=modality, hardware_type=hardware_type,
            sample_ns=sample_ns, publish_ns=publish_ns, present=present, valid=False,
            status={}, raw={}, derived={}, derived_valid=False,
            derived_error="raw-invalid", derived_schema_version="none", error=error,
        )


__all__ = ["FINGER_ORDER", "TactilePacketFactory"]
