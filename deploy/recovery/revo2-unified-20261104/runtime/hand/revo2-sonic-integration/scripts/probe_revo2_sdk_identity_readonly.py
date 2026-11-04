#!/usr/bin/env python3
"""Read SDK hardware identity without selecting a mode or commanding motion.

Run the protocol-level Modbus identity probe first to establish hand side,
serial number, firmware, and an exact stable tty. This second-stage probe opens
that same tty through the vendor SDK, calls only get_device_info(), and closes
it. It never calls a hardware-type setter, unit-mode setter, or motor API.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path
import sys
from typing import Any, Mapping, Sequence

_ROOT = Path(__file__).resolve().parents[1]
_SOURCE_ROOT = _ROOT / "src"
if str(_SOURCE_ROOT) not in sys.path:
    sys.path.insert(0, str(_SOURCE_ROOT))

from revo2_control.sonic_hand_identity import (  # noqa: E402
    AdapterExpectation,
    device_info_snapshot,
    probe_tty_identity,
)
from revo2_control.hand import (  # noqa: E402
    SDK_CLOSE_SETTLE_SECONDS,
    SDK_OPEN_SETTLE_SECONDS,
    close_sdk_transport,
    resolve_sdk_baudrate,
    settle_sdk_transport_open,
)
from revo2_control.sonic_physical_agent import scan_tty_owners  # noqa: E402


REPORT_SCHEMA = "revo2.sdk_read_only_identity.v1"
_FORBIDDEN_ENV = (
    "PYTHONPATH",
    "PYTHONHOME",
    "PYTHONINSPECT",
    "PYTHONSTARTUP",
    "LD_PRELOAD",
    "LD_AUDIT",
)


class SdkIdentityProbeError(RuntimeError):
    """The SDK identity could not be proven without entering a control mode."""


def _require_isolated_runtime(
    *,
    flags: Any | None = None,
    environ: Mapping[str, str] | None = None,
) -> None:
    flags = sys.flags if flags is None else flags
    environ = os.environ if environ is None else environ
    if not flags.isolated or not flags.dont_write_bytecode:
        raise SdkIdentityProbeError(
            "SDK identity probe must use Python flags '-I -B'"
        )
    inherited = [name for name in _FORBIDDEN_ENV if name in environ]
    if inherited:
        raise SdkIdentityProbeError(
            "SDK identity probe inherited forbidden environment variables: "
            + ", ".join(sorted(inherited))
        )


async def read_sdk_identity(
    sdk: Any,
    *,
    port: str,
    baudrate: int,
    slave_id: int,
    timeout_seconds: float,
) -> dict[str, Any]:
    """Call only the SDK open, get-device-info, and close surfaces."""

    if type(port) is not str or not os.path.isabs(port):
        raise SdkIdentityProbeError("SDK port must be an explicit absolute path")
    if type(baudrate) is not int or baudrate != 460800:
        raise SdkIdentityProbeError("SDK identity baudrate must be 460800")
    if type(slave_id) is not int or not 1 <= slave_id <= 247:
        raise SdkIdentityProbeError("SDK identity slave_id must be in [1, 247]")
    if (
        type(timeout_seconds) not in (int, float)
        or not 0.1 <= float(timeout_seconds) <= 30.0
    ):
        raise SdkIdentityProbeError(
            "SDK identity timeout_seconds must be in [0.1, 30]"
        )

    client = None
    try:
        sdk.init_logging()
        baud = resolve_sdk_baudrate(sdk, baudrate)
        client = await asyncio.wait_for(
            sdk.modbus_open(port, baud),
            timeout=float(timeout_seconds),
        )
        await settle_sdk_transport_open()
        info = await asyncio.wait_for(
            client.get_device_info(slave_id),
            timeout=float(timeout_seconds),
        )
        return device_info_snapshot(info)
    except asyncio.TimeoutError as exc:
        raise SdkIdentityProbeError("SDK identity read timed out") from exc
    except SdkIdentityProbeError:
        raise
    except Exception as exc:
        raise SdkIdentityProbeError(
            f"SDK identity read failed: {type(exc).__name__}: {exc}"
        ) from exc
    finally:
        active_exception = sys.exc_info()[0] is not None
        if client is not None:
            try:
                await close_sdk_transport(sdk, client)
            except Exception as exc:
                if not active_exception:
                    raise SdkIdentityProbeError(
                        f"SDK identity close failed: {type(exc).__name__}: {exc}"
                    ) from exc


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--side", required=True, choices=("left", "right"))
    parser.add_argument("--port", required=True)
    parser.add_argument("--adapter-serial", default="")
    parser.add_argument("--adapter-id-path", default="")
    parser.add_argument("--adapter-vid", default="1a86")
    parser.add_argument("--adapter-pid", default="7523")
    parser.add_argument("--hand-serial", required=True)
    parser.add_argument("--baudrate", type=int, default=460800, choices=(460800,))
    parser.add_argument("--slave-id", type=int, required=True)
    parser.add_argument("--timeout-seconds", type=float, default=3.0)
    return parser


async def _run(args: argparse.Namespace, *, sdk: Any | None = None) -> dict[str, Any]:
    expectation = AdapterExpectation(
        side=args.side,
        port=args.port,
        expected_serial=args.adapter_serial,
        expected_id_path=args.adapter_id_path,
        expected_vid=args.adapter_vid,
        expected_pid=args.adapter_pid,
    )
    tty = probe_tty_identity(expectation, require_stable_identity=True)
    owners = scan_tty_owners((tty,))
    if owners.get(args.side):
        raise SdkIdentityProbeError(
            f"{args.side} adapter is already open by PIDs "
            f"{list(owners[args.side])}"
        )
    if sdk is None:
        try:
            from bc_stark_sdk import main_mod as sdk
        except ImportError as exc:
            raise SdkIdentityProbeError(
                "bc_stark_sdk is required for the SDK identity probe"
            ) from exc
    snapshot = await read_sdk_identity(
        sdk,
        port=tty.real_port,
        baudrate=args.baudrate,
        slave_id=args.slave_id,
        timeout_seconds=args.timeout_seconds,
    )
    if snapshot.get("serial_number") != args.hand_serial:
        raise SdkIdentityProbeError(
            "SDK serial number differs from the protocol-level expected serial"
        )
    if snapshot.get("uses_revo2_motor_api") is not True:
        raise SdkIdentityProbeError(
            "SDK identity does not report the required Revo2 motor API"
        )
    return {
        "schema": REPORT_SCHEMA,
        "side": args.side,
        "baudrate": args.baudrate,
        "slave_id": args.slave_id,
        "adapter_identity": tty.as_dict(),
        "device_identity": snapshot,
        "sdk_calls": ["modbus_open", "get_device_info", "modbus_close"],
        "open_settle_ms": int(SDK_OPEN_SETTLE_SECONDS * 1000),
        "close_settle_ms": int(SDK_CLOSE_SETTLE_SECONDS * 1000),
        "hardware_type_setter_called": False,
        "unit_mode_setter_called": False,
        "motor_command_called": False,
        "body_control_started": False,
    }


def main(argv: Sequence[str] | None = None) -> int:
    try:
        _require_isolated_runtime()
        args = build_arg_parser().parse_args(argv)
        report = asyncio.run(_run(args))
        print(json.dumps(report, allow_nan=False, sort_keys=True))
    except (OSError, ValueError, SdkIdentityProbeError) as exc:
        print(f"[revo2-sdk-read-only-identity] ERROR: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = [
    "REPORT_SCHEMA",
    "SdkIdentityProbeError",
    "build_arg_parser",
    "main",
    "read_sdk_identity",
]
