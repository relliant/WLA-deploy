#!/usr/bin/env python3
"""Commission one Revo2 channel with no G1 body-control process."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Any, Sequence

_ROOT = Path(__file__).resolve().parents[1]
_SOURCE_ROOT = _ROOT / "src"
if str(_SOURCE_ROOT) not in sys.path:
    sys.path.insert(0, str(_SOURCE_ROOT))

from revo2_control.physical_hand_worker import (
    HandEndpointConfig,
    connect_verified_hand,
)
from revo2_control.physical_motion_guard import load_physical_motion_profile
from revo2_control.single_hand_commissioning import (
    CommissioningEvidenceWriter,
    SingleHandCommissioningError,
    SingleHandCommissioningRunConfig,
    parse_single_hand_commissioning_run_config,
    read_owner_only_json,
    run_single_hand_commissioning,
)
from revo2_control.sonic_hand_identity import (
    AdapterExpectation,
    probe_tty_identity,
)
from revo2_control.sonic_physical_agent import scan_tty_owners


_FORBIDDEN_ENV = (
    "PYTHONPATH",
    "PYTHONHOME",
    "PYTHONINSPECT",
    "PYTHONSTARTUP",
    "LD_PRELOAD",
    "LD_AUDIT",
)


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--config",
        required=True,
        type=Path,
        help="owner-only mode-0600 commissioning JSON",
    )
    return parser


def _require_isolated_runtime() -> None:
    if not sys.flags.isolated or not sys.flags.dont_write_bytecode:
        raise SingleHandCommissioningError(
            "commissioning must use Python flags '-I -B'"
        )
    inherited = [name for name in _FORBIDDEN_ENV if name in os.environ]
    if inherited:
        raise SingleHandCommissioningError(
            "commissioning inherited forbidden environment variables: "
            + ", ".join(sorted(inherited))
        )


def _confirm(value: dict[str, Any]) -> None:
    if not sys.stdin.isatty():
        raise SingleHandCommissioningError(
            "commissioning requires an interactive TTY; there is no --yes bypass"
        )
    verb = "HOLD" if value.get("hold_position") else "COMMISSION"
    expected = (
        f"{verb} {value['side'].upper()} {value['run_id']} "
        f"{value['channel']} {value['delta_raw']:+d}"
    )
    answer = input(
        "Only the listed Revo2 channel may move by a tiny raw step. "
        "The G1 body is not controlled.\n"
        f"Type exactly {expected!r} to continue: "
    )
    if answer != expected:
        raise SingleHandCommissioningError(
            "commissioning confirmation did not match the run-bound text"
        )


async def _run(args: argparse.Namespace) -> int:
    value, config_sha256 = read_owner_only_json(
        args.config,
        label="commissioning config",
    )
    run_config = parse_single_hand_commissioning_run_config(value)
    _require_clean_source(run_config)
    config = run_config.motion
    profile = load_physical_motion_profile(
        run_config.physical_safety_profile,
        expected_sha256=run_config.physical_safety_profile_sha256,
    )
    expectation = AdapterExpectation(
        side=config.side,
        port=run_config.port,
        expected_serial=run_config.adapter_serial,
        expected_id_path=run_config.adapter_id_path,
        expected_vid=run_config.adapter_vid,
        expected_pid=run_config.adapter_pid,
    )
    tty_identity = probe_tty_identity(
        expectation,
        require_stable_identity=True,
    )
    owners = scan_tty_owners((tty_identity,))
    if owners.get(config.side):
        raise SingleHandCommissioningError(
            f"{config.side} adapter is already open by PIDs "
            f"{list(owners[config.side])}"
        )

    writer = CommissioningEvidenceWriter(
        run_config.evidence_dir,
        run_id=config.run_id,
    )
    connected = None
    summary: dict[str, Any] | None = None
    error = ""
    try:
        writer.append(
            "preflight_passed",
            {
                "body_control_started": False,
                "adapter_identity": tty_identity.as_dict(),
                "profile": {
                    "profile_id": profile.profile_id,
                    "path": profile.source_path,
                    "sha256": profile.sha256,
                },
                "code": {
                    "revo2_root": run_config.revo2_root,
                    "revo2_commit": run_config.expected_revo2_commit,
                },
                "commissioning_config": {
                    "path": str(args.config),
                    "sha256": config_sha256,
                },
            },
        )
        endpoint = HandEndpointConfig(
            side=config.side,
            port=tty_identity.real_port,
            expected_hand_serial=run_config.hand_serial,
            expected_hardware_type=run_config.hardware_type,
            baudrate=run_config.baudrate,
            slave_id=run_config.slave_id,
        )
        connected = await connect_verified_hand(endpoint)
        writer.append(
            "hand_identity_verified",
            {"device_identity": dict(connected.identity)},
        )
        summary = await run_single_hand_commissioning(
            connected.hand,
            config=config,
            profile=profile,
            device_identity=connected.identity,
            adapter_identity=tty_identity.as_dict(),
            confirm=_confirm,
            event=writer.append,
        )
    except BaseException as exc:
        error = f"{type(exc).__name__}: {exc}"
        try:
            writer.append("failed", {"error": error})
        except BaseException:
            pass
    finally:
        if connected is not None:
            try:
                await connected.hand.close()
            except BaseException as close_exc:
                if not error:
                    error = f"{type(close_exc).__name__}: {close_exc}"
        terminal = summary or {
            "passed": False,
            "side": config.side,
            "channel": config.channel,
            "delta_raw": config.delta_raw,
            "profile": {
                "profile_id": profile.profile_id,
                "path": profile.source_path,
                "sha256": profile.sha256,
            },
            "adapter_identity": tty_identity.as_dict(),
        }
        terminal["error"] = error
        terminal["body_control_started"] = False
        terminal["code"] = {
            "revo2_root": run_config.revo2_root,
            "revo2_commit": run_config.expected_revo2_commit,
        }
        terminal["commissioning_config"] = {
            "path": str(args.config),
            "sha256": config_sha256,
        }
        finalized = writer.finalize(terminal)
        print(json.dumps(finalized, sort_keys=True), flush=True)
    return 0 if summary is not None and not error else 2


def _require_clean_source(config: SingleHandCommissioningRunConfig) -> None:
    expected_script = (
        Path(config.revo2_root) / "scripts" / "commission_single_revo2.py"
    )
    try:
        if Path(__file__).resolve(strict=True) != expected_script.resolve(strict=True):
            raise SingleHandCommissioningError(
                "commissioning script is outside the configured Revo2 checkout"
            )
        before = subprocess.run(
            ("git", "-C", config.revo2_root, "rev-parse", "HEAD"),
            check=False,
            capture_output=True,
            text=True,
            timeout=5,
        )
        status = subprocess.run(
            (
                "git",
                "-C",
                config.revo2_root,
                "status",
                "--porcelain=v1",
                "--untracked-files=all",
            ),
            check=False,
            capture_output=True,
            text=True,
            timeout=5,
        )
        after = subprocess.run(
            ("git", "-C", config.revo2_root, "rev-parse", "HEAD"),
            check=False,
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise SingleHandCommissioningError(
            f"cannot verify commissioning source checkout: {exc}"
        ) from exc
    if before.returncode or status.returncode or after.returncode:
        raise SingleHandCommissioningError(
            "cannot verify commissioning source checkout"
        )
    if status.stdout:
        raise SingleHandCommissioningError(
            "commissioning requires a clean Revo2 checkout"
        )
    if (
        before.stdout.strip() != config.expected_revo2_commit
        or after.stdout.strip() != config.expected_revo2_commit
    ):
        raise SingleHandCommissioningError(
            "commissioning Revo2 commit differs from the configured commit"
        )


def main(argv: Sequence[str] | None = None) -> int:
    try:
        _require_isolated_runtime()
        args = build_arg_parser().parse_args(argv)
        return asyncio.run(_run(args))
    except (OSError, ValueError, SingleHandCommissioningError) as exc:
        print(f"[single-hand-commissioning] ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
