#!/usr/bin/env python3
"""Capture a bounded, no-motion Revo2 tactile stream as JSONL evidence."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from typing import Any, Awaitable, Callable, Mapping, Sequence

_ROOT = Path(__file__).resolve().parents[1]
_SOURCE_ROOT = _ROOT / "src"
if str(_SOURCE_ROOT) not in sys.path:
    sys.path.insert(0, str(_SOURCE_ROOT))

from revo2_control.hand import Revo2Hand  # noqa: E402
from revo2_control.sonic_hand_identity import (  # noqa: E402
    AdapterExpectation,
    TtyIdentity,
    device_info_snapshot,
    probe_tty_identity,
    verify_hand_device,
)
from revo2_control.sonic_physical_agent import scan_tty_owners  # noqa: E402


SAMPLE_SCHEMA = "revo2.tactile_probe_sample.v1"
SUMMARY_SCHEMA = "revo2.tactile_probe_summary.v1"
FINGER_PHASES = ("thumb", "index", "middle", "ring", "pinky")
OPERATOR_PHASES = (
    "baseline",
    "touch_thumb",
    "release_after_thumb",
    "touch_index",
    "release_after_index",
    "touch_middle",
    "release_after_middle",
    "touch_ring",
    "release_after_ring",
    "touch_pinky",
    "release_after_pinky",
)
GATED_CAPTURE_PHASES = (
    "baseline",
    "touch_thumb",
    "touch_index",
    "touch_middle",
    "touch_ring",
    "touch_pinky",
)
TOUCH_FIELDS = ("normal", "tangential", "direction", "proximity", "status")
MODALITIES = (
    "motor",
    "touch",
    "pressure_summary",
    "pressure_detail",
    "array_pressure",
)
_FORBIDDEN_ENV = (
    "PYTHONPATH",
    "PYTHONHOME",
    "PYTHONINSPECT",
    "PYTHONSTARTUP",
    "LD_PRELOAD",
    "LD_AUDIT",
)


class TactileProbeError(RuntimeError):
    """The bounded tactile probe could not run within its safety contract."""


def _require_isolated_runtime(
    *,
    flags: Any | None = None,
    environ: Mapping[str, str] | None = None,
) -> None:
    flags = sys.flags if flags is None else flags
    environ = os.environ if environ is None else environ
    if not flags.isolated or not flags.dont_write_bytecode:
        raise TactileProbeError("tactile probe must use Python flags '-I -B'")
    inherited = [name for name in _FORBIDDEN_ENV if name in environ]
    if inherited:
        raise TactileProbeError(
            "tactile probe inherited forbidden environment variables: "
            + ", ".join(sorted(inherited))
        )


def _json_error(exc: BaseException) -> dict[str, str]:
    return {"type": type(exc).__name__, "message": str(exc)}


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _git_output(*args: str) -> str:
    completed = subprocess.run(
        ("git", "-C", str(_ROOT), *args),
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        timeout=5.0,
    )
    return completed.stdout.strip()


def _code_identity() -> dict[str, Any]:
    status = _git_output("status", "--porcelain=v1", "--untracked-files=all")
    script_path = Path(__file__).resolve()
    return {
        "root": str(_ROOT),
        "head": _git_output("rev-parse", "HEAD"),
        "dirty": bool(status),
        "status": status.splitlines(),
        "script_path": str(script_path),
        "script_sha256": _sha256(script_path),
    }


def _phase_schedule(
    duration_seconds: float,
    baseline_seconds: float,
    release_seconds: float,
) -> list[dict[str, Any]]:
    schedule = [
        {
            "phase": "baseline",
            "start_seconds": 0.0,
            "end_seconds": baseline_seconds,
        }
    ]
    cycle_seconds = (duration_seconds - baseline_seconds) / len(FINGER_PHASES)
    touch_seconds = cycle_seconds - release_seconds
    for index, finger in enumerate(FINGER_PHASES):
        start = baseline_seconds + index * cycle_seconds
        touch_end = start + touch_seconds
        release_end = (
            duration_seconds
            if index == len(FINGER_PHASES) - 1
            else start + cycle_seconds
        )
        schedule.append(
            {
                "phase": f"touch_{finger}",
                "start_seconds": start,
                "end_seconds": touch_end,
            }
        )
        schedule.append(
            {
                "phase": f"release_after_{finger}",
                "start_seconds": touch_end,
                "end_seconds": release_end,
            }
        )
    return schedule


def _phase_at(elapsed_seconds: float, schedule: Sequence[Mapping[str, Any]]) -> str:
    for item in schedule:
        if elapsed_seconds < float(item["end_seconds"]):
            return str(item["phase"])
    return str(schedule[-1]["phase"])


def _prompt_for_phase(phase: str) -> str:
    if phase == "baseline":
        return "BASELINE: keep all five tactile surfaces untouched"
    if phase.startswith("release_after_"):
        return "RELEASE: remove the human hand from all tactile surfaces"
    return "CONTACT: lightly touch only the {} sensor".format(
        phase.removeprefix("touch_")
    )


def _read_operator_phase(path: Path) -> str:
    try:
        phase = path.read_text(encoding="ascii").strip()
    except OSError as exc:
        raise TactileProbeError(f"cannot read operator phase file: {exc}") from exc
    if phase not in OPERATOR_PHASES:
        raise TactileProbeError(f"invalid operator phase {phase!r}")
    return phase


async def _capture_value(
    reader: Callable[[], Awaitable[Any]],
    *,
    clock_ns: Callable[[], int],
) -> dict[str, Any]:
    started_ns = clock_ns()
    try:
        data = await reader()
    except Exception as exc:
        return {
            "status": "unavailable",
            "started_monotonic_ns": started_ns,
            "completed_monotonic_ns": clock_ns(),
            "data": None,
            "error": _json_error(exc),
        }
    return {
        "status": "ok",
        "started_monotonic_ns": started_ns,
        "completed_monotonic_ns": clock_ns(),
        "data": data,
        "error": None,
    }


async def _read_motor(hand: Revo2Hand) -> dict[str, list[int]]:
    state = await hand.read_state()
    values = {
        "positions": list(state.positions),
        "speeds": list(state.speeds),
        "currents": list(state.currents),
        "states": list(state.states),
    }
    if any(len(item) != 6 for item in values.values()):
        raise TactileProbeError("motor status must contain exactly six values per field")
    return values


def _same_tty(before: TtyIdentity, after: TtyIdentity) -> bool:
    return before == after


def _validate_args(args: argparse.Namespace) -> None:
    if not os.path.isabs(args.port):
        raise TactileProbeError("--port must be an absolute stable device path")
    if not 1 <= args.slave_id <= 247:
        raise TactileProbeError("--slave-id must be in [1, 247]")
    if not 30.0 <= args.duration <= 60.0:
        raise TactileProbeError("--duration must be in [30, 60] seconds")
    if not 0.1 <= args.poll_hz <= 100.0:
        raise TactileProbeError("--poll-hz must be in [0.1, 100]")
    if not 0.0 < args.baseline_seconds < args.duration:
        raise TactileProbeError("--baseline-seconds must be between 0 and duration")
    cycle_seconds = (args.duration - args.baseline_seconds) / len(FINGER_PHASES)
    if not 0.0 < args.release_seconds < cycle_seconds:
        raise TactileProbeError(
            "--release-seconds must be positive and shorter than each finger cycle"
        )
    if not args.output_dir.is_absolute():
        raise TactileProbeError("--output-dir must be absolute")
    if not args.expected_serial:
        raise TactileProbeError("--expected-serial is required")
    if not args.expected_adapter_id_path and not args.expected_adapter_serial:
        raise TactileProbeError(
            "an expected adapter ID_PATH or serial is required"
        )
    if args.phase_file is not None:
        if not args.phase_file.is_absolute():
            raise TactileProbeError("--phase-file must be absolute")
        _read_operator_phase(args.phase_file)
    if args.gated_operator and args.phase_file is None:
        raise TactileProbeError("--gated-operator requires --phase-file")


def _prepare_outputs(output_dir: Path) -> tuple[Path, Path]:
    if not output_dir.is_dir():
        raise TactileProbeError(
            f"output directory must already exist: {output_dir}"
        )
    samples_path = output_dir / "samples.jsonl"
    summary_path = output_dir / "summary.json"
    for path in (samples_path, summary_path):
        if path.exists():
            raise TactileProbeError(f"refusing to overwrite evidence: {path}")
    return samples_path, summary_path


def _empty_statistics() -> dict[str, Any]:
    return {
        "sample_timestamps_ns": [],
        "sample_completed_ns": [],
        "phase_timestamps_ns": {},
        "phase_completed_ns": {},
        "error_counts": {name: 0 for name in MODALITIES},
        "success_counts": {name: 0 for name in MODALITIES},
        "touch_shapes": [],
        "pressure_summary_lengths": [],
        "pressure_detail_lengths": [],
        "array_pressure_lengths": [],
        "motor_position_min": None,
        "motor_position_max": None,
        "motor_max_abs_speed": [0] * 6,
        "unexpected_motor_speed": None,
    }


def _update_statistics(
    statistics: dict[str, Any],
    frame: Mapping[str, Any],
    *,
    max_abs_motor_speed: int,
) -> None:
    statistics["sample_timestamps_ns"].append(frame["monotonic_ns"])
    statistics["sample_completed_ns"].append(frame["completed_monotonic_ns"])
    phase = frame["phase"]
    statistics["phase_timestamps_ns"].setdefault(phase, []).append(
        frame["monotonic_ns"]
    )
    statistics["phase_completed_ns"].setdefault(phase, []).append(
        frame["completed_monotonic_ns"]
    )
    for name in MODALITIES:
        result = frame[name]
        key = "success_counts" if result["status"] == "ok" else "error_counts"
        statistics[key][name] += 1

    motor = frame["motor"]
    if motor["status"] == "ok":
        positions = motor["data"]["positions"]
        speeds = motor["data"]["speeds"]
        if statistics["motor_position_min"] is None:
            statistics["motor_position_min"] = list(positions)
            statistics["motor_position_max"] = list(positions)
        else:
            statistics["motor_position_min"] = [
                min(old, value)
                for old, value in zip(statistics["motor_position_min"], positions)
            ]
            statistics["motor_position_max"] = [
                max(old, value)
                for old, value in zip(statistics["motor_position_max"], positions)
            ]
        statistics["motor_max_abs_speed"] = [
            max(old, abs(value))
            for old, value in zip(statistics["motor_max_abs_speed"], speeds)
        ]
        if (
            statistics["unexpected_motor_speed"] is None
            and any(abs(value) > max_abs_motor_speed for value in speeds)
        ):
            statistics["unexpected_motor_speed"] = {
                "sample_index": frame["sample_index"],
                "speeds": list(speeds),
                "threshold": max_abs_motor_speed,
            }

    touch = frame["touch"]
    if touch["status"] == "ok":
        statistics["touch_shapes"].append(
            {field: len(touch["data"].get(field, [])) for field in TOUCH_FIELDS}
        )
    pressure_summary = frame["pressure_summary"]
    if pressure_summary["status"] == "ok":
        statistics["pressure_summary_lengths"].append(
            len(pressure_summary["data"])
        )
    pressure_detail = frame["pressure_detail"]
    if pressure_detail["status"] == "ok":
        statistics["pressure_detail_lengths"].append(len(pressure_detail["data"]))
    array_pressure = frame["array_pressure"]
    if array_pressure["status"] == "ok":
        statistics["array_pressure_lengths"].append(
            len(array_pressure["data"]["values_u16"])
        )


def _finish_statistics(statistics: Mapping[str, Any]) -> dict[str, Any]:
    timestamps = list(statistics["sample_timestamps_ns"])
    completed = list(statistics["sample_completed_ns"])
    gaps = [
        current - previous
        for previous, current in zip(timestamps, timestamps[1:])
    ]
    phase_metrics = {}
    active_gaps = []
    active_intervals = 0
    active_cadence_ns = 0
    active_capture_ns = 0
    for phase, phase_timestamps in statistics["phase_timestamps_ns"].items():
        phase_completed = statistics["phase_completed_ns"][phase]
        phase_gaps = [
            current - previous
            for previous, current in zip(phase_timestamps, phase_timestamps[1:])
        ]
        active_gaps.extend(phase_gaps)
        active_intervals += max(0, len(phase_timestamps) - 1)
        if len(phase_timestamps) > 1:
            active_cadence_ns += phase_timestamps[-1] - phase_timestamps[0]
        phase_capture_ns = phase_completed[-1] - phase_timestamps[0]
        active_capture_ns += phase_capture_ns
        phase_metrics[phase] = {
            "sample_count": len(phase_timestamps),
            "capture_duration_seconds": phase_capture_ns / 1_000_000_000,
            "max_sample_gap_ms": (
                max(phase_gaps) / 1_000_000 if phase_gaps else 0.0
            ),
        }
    start_ns = timestamps[0] if timestamps else None
    end_ns = completed[-1] if completed else None
    duration_seconds = (
        (end_ns - start_ns) / 1_000_000_000
        if start_ns is not None and end_ns is not None
        else 0.0
    )
    cadence_seconds = active_cadence_ns / 1_000_000_000
    frequency_hz = (
        active_intervals / cadence_seconds
        if cadence_seconds > 0.0
        else 0.0
    )
    position_min = statistics["motor_position_min"]
    position_max = statistics["motor_position_max"]
    position_span = (
        [high - low for low, high in zip(position_min, position_max)]
        if position_min is not None and position_max is not None
        else None
    )
    touch_shapes = list(statistics["touch_shapes"])
    fixed_touch = bool(touch_shapes) and all(
        shape == {field: 5 for field in TOUCH_FIELDS}
        for shape in touch_shapes
    )
    modalities = {
        name: {
            "available": statistics["success_counts"][name] > 0,
            "successful_samples": statistics["success_counts"][name],
            "error_samples": statistics["error_counts"][name],
        }
        for name in MODALITIES
    }
    return {
        "sample_count": len(timestamps),
        "actual_duration_seconds": duration_seconds,
        "active_capture_duration_seconds": active_capture_ns / 1_000_000_000,
        "approx_frequency_hz": frequency_hz,
        "max_sample_gap_ms": (
            max(active_gaps) / 1_000_000 if active_gaps else 0.0
        ),
        "max_wall_sample_gap_ms": max(gaps) / 1_000_000 if gaps else 0.0,
        "phase_metrics": phase_metrics,
        "error_count_total": sum(statistics["error_counts"].values()),
        "error_counts": dict(statistics["error_counts"]),
        "modalities": modalities,
        "structures": {
            "touch_five_finger_fixed": fixed_touch,
            "touch_shapes_observed": _unique_json_values(touch_shapes),
            "pressure_summary_lengths_observed": sorted(
                set(statistics["pressure_summary_lengths"])
            ),
            "pressure_detail_lengths_observed": sorted(
                set(statistics["pressure_detail_lengths"])
            ),
            "array_pressure_lengths_observed": sorted(
                set(statistics["array_pressure_lengths"])
            ),
        },
        "motor": {
            "position_min": position_min,
            "position_max": position_max,
            "position_span": position_span,
            "max_abs_speed": list(statistics["motor_max_abs_speed"]),
            "unexpected_speed": statistics["unexpected_motor_speed"],
        },
    }


def _unique_json_values(values: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    unique: dict[str, dict[str, Any]] = {}
    for value in values:
        normalized = dict(value)
        unique[json.dumps(normalized, sort_keys=True)] = normalized
    return [unique[key] for key in sorted(unique)]


def _write_json_exclusive(path: Path, payload: Mapping[str, Any]) -> None:
    with path.open("x", encoding="utf-8") as stream:
        json.dump(payload, stream, allow_nan=False, sort_keys=True, separators=(",", ":"))
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())


async def _run(
    args: argparse.Namespace,
    *,
    clock_ns: Callable[[], int] = time.monotonic_ns,
    sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
    sample_limit: int | None = None,
) -> dict[str, Any]:
    _validate_args(args)
    samples_path, summary_path = _prepare_outputs(args.output_dir)
    code = _code_identity()
    schedule = _phase_schedule(
        args.duration,
        args.baseline_seconds,
        args.release_seconds,
    )
    phase_source = (
        "gated_operator_file"
        if args.gated_operator
        else "operator_file"
        if args.phase_file is not None
        else "schedule"
    )
    statistics = _empty_statistics()
    adapter_before: TtyIdentity | None = None
    adapter_after: TtyIdentity | None = None
    identity_start: dict[str, Any] | None = None
    identity_end: dict[str, Any] | None = None
    fatal_error: dict[str, str] | None = None
    exit_reason = "not_started"
    touch_setup_called = False
    hand: Revo2Hand | None = None

    expectation = AdapterExpectation(
        side=args.expected_side,
        port=args.port,
        expected_serial=args.expected_adapter_serial,
        expected_id_path=args.expected_adapter_id_path,
        expected_vid=args.expected_adapter_vid,
        expected_pid=args.expected_adapter_pid,
    )

    with samples_path.open("x", encoding="utf-8") as samples:
        try:
            adapter_before = probe_tty_identity(
                expectation, require_stable_identity=True
            )
            owners = scan_tty_owners((adapter_before,))
            if owners.get(args.expected_side):
                raise TactileProbeError(
                    f"{args.expected_side} adapter is already open by PIDs "
                    f"{list(owners[args.expected_side])}"
                )

            hand = await Revo2Hand.connect(
                port=adapter_before.real_port,
                baudrate=args.baudrate,
                slave_id=args.slave_id,
                strict_hardware_type=True,
            )
            identity_start = device_info_snapshot(hand.info)
            verify_hand_device(
                args.expected_side,
                identity_start,
                expected_serial=args.expected_serial,
                expected_hardware_type=args.expected_hardware_type,
            )
            if identity_start.get("uses_revo2_touch_api") is not True:
                raise TactileProbeError(
                    "device does not positively report Revo2 touch API support"
                )
            adapter_open = probe_tty_identity(
                expectation, require_stable_identity=True
            )
            if not _same_tty(adapter_before, adapter_open):
                raise TactileProbeError(
                    "adapter identity changed after SDK open and before touch setup"
                )

            await hand.enable_touch_sensors(bits=0x1F)
            touch_setup_called = True
            exit_reason = "duration_complete"
            stream_start_ns = clock_ns()
            period_ns = int(round(1_000_000_000 / args.poll_hz))
            previous_phase = ""
            sample_index = 0

            async def capture_one(phase: str) -> bool:
                nonlocal sample_index, previous_phase, exit_reason
                frame_start_ns = clock_ns()
                elapsed_seconds = (
                    frame_start_ns - stream_start_ns
                ) / 1_000_000_000
                if phase != previous_phase:
                    print(
                        "[revo2-tactile] t={:.1f}s {}".format(
                            elapsed_seconds, _prompt_for_phase(phase)
                        ),
                        file=sys.stderr,
                        flush=True,
                    )
                    previous_phase = phase

                frame: dict[str, Any] = {
                    "schema": SAMPLE_SCHEMA,
                    "sample_index": sample_index,
                    "monotonic_ns": frame_start_ns,
                    "elapsed_seconds": elapsed_seconds,
                    "phase": phase,
                }
                frame["motor"] = await _capture_value(
                    lambda: _read_motor(hand), clock_ns=clock_ns
                )
                frame["touch"] = await _capture_value(
                    hand.read_touch_raw_fixed, clock_ns=clock_ns
                )
                frame["pressure_summary"] = await _capture_value(
                    hand.read_pressure_summary_raw, clock_ns=clock_ns
                )
                frame["pressure_detail"] = await _capture_value(
                    hand.read_pressure_detail_raw, clock_ns=clock_ns
                )
                frame["array_pressure"] = await _capture_value(
                    hand.read_array_pressure_raw, clock_ns=clock_ns
                )
                frame["completed_monotonic_ns"] = clock_ns()
                _update_statistics(
                    statistics,
                    frame,
                    max_abs_motor_speed=args.max_abs_motor_speed,
                )
                samples.write(
                    json.dumps(
                        frame,
                        allow_nan=False,
                        sort_keys=True,
                        separators=(",", ":"),
                    )
                    + "\n"
                )
                samples.flush()

                if statistics["unexpected_motor_speed"] is not None:
                    exit_reason = "unexpected_motor_speed"
                    return False
                sample_index += 1
                if sample_limit is not None and sample_index >= sample_limit:
                    exit_reason = "sample_limit"
                    return False
                return True

            if args.gated_operator:
                exit_reason = "gated_phases_complete"
                finger_seconds = (
                    args.duration - args.baseline_seconds
                ) / len(FINGER_PHASES)
                for expected_phase in GATED_CAPTURE_PHASES:
                    print(
                        f"[revo2-tactile] WAITING for operator phase {expected_phase}",
                        file=sys.stderr,
                        flush=True,
                    )
                    while _read_operator_phase(args.phase_file) != expected_phase:
                        await sleep(0.1)
                    phase_seconds = (
                        args.baseline_seconds
                        if expected_phase == "baseline"
                        else finger_seconds
                    )
                    phase_samples = max(
                        1, int(round(phase_seconds * args.poll_hz))
                    )
                    phase_start_ns = clock_ns()
                    for phase_index in range(phase_samples):
                        if not await capture_one(expected_phase):
                            break
                        target_ns = phase_start_ns + (phase_index + 1) * period_ns
                        delay_seconds = max(
                            0.0, (target_ns - clock_ns()) / 1_000_000_000
                        )
                        await sleep(delay_seconds)
                    if exit_reason in (
                        "unexpected_motor_speed",
                        "sample_limit",
                    ):
                        break
                    print(
                        f"[revo2-tactile] PHASE COMPLETE {expected_phase}",
                        file=sys.stderr,
                        flush=True,
                    )
            else:
                while True:
                    frame_start_ns = clock_ns()
                    if (
                        sample_index > 0
                        and frame_start_ns - stream_start_ns
                        >= int(args.duration * 1_000_000_000)
                    ):
                        break
                    elapsed_seconds = (
                        frame_start_ns - stream_start_ns
                    ) / 1_000_000_000
                    phase = (
                        _read_operator_phase(args.phase_file)
                        if args.phase_file is not None
                        else _phase_at(elapsed_seconds, schedule)
                    )
                    if not await capture_one(phase):
                        break
                    target_ns = stream_start_ns + sample_index * period_ns
                    delay_seconds = max(
                        0.0, (target_ns - clock_ns()) / 1_000_000_000
                    )
                    await sleep(delay_seconds)

            identity_end = device_info_snapshot(await hand.device_info())
            verify_hand_device(
                args.expected_side,
                identity_end,
                expected_serial=args.expected_serial,
                expected_hardware_type=args.expected_hardware_type,
            )
            if identity_end != identity_start:
                raise TactileProbeError("device identity changed during tactile stream")
            adapter_after = probe_tty_identity(
                expectation, require_stable_identity=True
            )
            if not _same_tty(adapter_before, adapter_after):
                raise TactileProbeError("adapter identity changed during tactile stream")
        except Exception as exc:
            fatal_error = _json_error(exc)
            exit_reason = "fatal_error"
        finally:
            if hand is not None:
                try:
                    await hand.close()
                except Exception as exc:
                    if fatal_error is None:
                        fatal_error = _json_error(exc)
                        exit_reason = "close_error"
            samples.flush()
            os.fsync(samples.fileno())

    metrics = _finish_statistics(statistics)
    summary = {
        "schema": SUMMARY_SCHEMA,
        "exit_reason": exit_reason,
        "fatal_error": fatal_error,
        "request": {
            "port": args.port,
            "baudrate": args.baudrate,
            "slave_id": args.slave_id,
            "duration_seconds": args.duration,
            "poll_hz": args.poll_hz,
            "baseline_seconds": args.baseline_seconds,
            "release_seconds": args.release_seconds,
            "max_abs_motor_speed": args.max_abs_motor_speed,
            "output_dir": str(args.output_dir),
            "phase_file": (
                str(args.phase_file) if args.phase_file is not None else None
            ),
            "gated_operator": args.gated_operator,
        },
        "phase_source": phase_source,
        "phase_schedule": schedule if args.phase_file is None else None,
        "operator_phase_order": (
            list(OPERATOR_PHASES) if args.phase_file is not None else None
        ),
        "code": code,
        "adapter_identity_start": (
            adapter_before.as_dict() if adapter_before is not None else None
        ),
        "adapter_identity_end": (
            adapter_after.as_dict() if adapter_after is not None else None
        ),
        "device_identity_start": identity_start,
        "device_identity_end": identity_end,
        "safety": {
            "allowed_sdk_calls": [
                "get_device_info",
                "get_motor_status",
                "set_hardware_type",
                "touch_sensor_setup(0x1F)",
                "get_touch_sensor_status",
                "get_modulus_touch_summary",
                "get_modulus_touch_data",
                "get_array_pressure_touch_data",
                "close",
            ],
            "touch_sensor_setup_called": touch_setup_called,
            "finger_motion_api_called": False,
            "body_control_started": False,
            "probe_level_automatic_retry_used": False,
            "vendor_sdk_internal_retry_controlled_by_probe": False,
        },
        "samples_path": str(samples_path),
        "samples_sha256": _sha256(samples_path),
        **metrics,
    }
    _write_json_exclusive(summary_path, summary)
    return summary


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", required=True)
    parser.add_argument("--slave-id", type=int, required=True)
    parser.add_argument("--duration", type=float, required=True)
    parser.add_argument("--poll-hz", type=float, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--baudrate", type=int, default=460800, choices=(460800,))
    parser.add_argument("--baseline-seconds", type=float, default=10.0)
    parser.add_argument("--release-seconds", type=float, default=3.0)
    parser.add_argument("--phase-file", type=Path)
    parser.add_argument("--gated-operator", action="store_true")
    parser.add_argument("--max-abs-motor-speed", type=int, default=0)
    parser.add_argument(
        "--expected-side", required=True, choices=("left", "right")
    )
    parser.add_argument("--expected-serial", required=True)
    parser.add_argument(
        "--expected-hardware-type", default="Revo2Touch", choices=("Revo2Touch",)
    )
    parser.add_argument("--expected-adapter-serial", default="")
    parser.add_argument("--expected-adapter-id-path", default="")
    parser.add_argument("--expected-adapter-vid", default="1a86")
    parser.add_argument("--expected-adapter-pid", default="7523")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    try:
        _require_isolated_runtime()
        args = build_arg_parser().parse_args(argv)
        summary = asyncio.run(_run(args))
        print(json.dumps(summary, allow_nan=False, sort_keys=True))
        if summary["fatal_error"] is not None:
            return 2
        if summary["motor"]["unexpected_speed"] is not None:
            return 3
    except (OSError, ValueError, subprocess.SubprocessError, TactileProbeError) as exc:
        print(f"[revo2-tactile] ERROR: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = [
    "SAMPLE_SCHEMA",
    "SUMMARY_SCHEMA",
    "TactileProbeError",
    "build_arg_parser",
    "main",
]
