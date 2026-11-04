#!/usr/bin/env python3
"""Create one immutable approval from a passed commissioning summary."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import stat
import sys
from typing import Any, Mapping, Sequence

_ROOT = Path(__file__).resolve().parents[1]
_SOURCE_ROOT = _ROOT / "src"
if str(_SOURCE_ROOT) not in sys.path:
    sys.path.insert(0, str(_SOURCE_ROOT))

from revo2_control.physical_approval import (
    PhysicalApprovalError,
    write_physical_approval,
)
from revo2_control.single_hand_commissioning import (
    COMMISSIONING_SUMMARY_SCHEMA,
    SingleHandCommissioningError,
    parse_single_hand_commissioning_run_config,
)


_FORBIDDEN_ENV = (
    "PYTHONPATH",
    "PYTHONHOME",
    "PYTHONINSPECT",
    "PYTHONSTARTUP",
    "LD_PRELOAD",
    "LD_AUDIT",
)


def _require_isolated_runtime(
    *,
    flags: Any | None = None,
    environ: Mapping[str, str] | None = None,
) -> None:
    flags = sys.flags if flags is None else flags
    environ = os.environ if environ is None else environ
    if not flags.isolated or not flags.dont_write_bytecode:
        raise PhysicalApprovalError(
            "approval creation must use Python flags '-I -B'"
        )
    inherited = [name for name in _FORBIDDEN_ENV if name in environ]
    if inherited:
        raise PhysicalApprovalError(
            "approval creation inherited forbidden environment variables: "
            + ", ".join(sorted(inherited))
        )


def _read_owner_file(path: Path, label: str) -> bytes:
    if not path.is_absolute() or ".." in path.parts:
        raise PhysicalApprovalError(f"{label} path must be absolute without '..'")
    expected_uid = os.geteuid()
    try:
        parent = path.parent.lstat()
        metadata = path.lstat()
    except OSError as exc:
        raise PhysicalApprovalError(f"cannot inspect {label}: {exc}") from exc
    if (
        not stat.S_ISDIR(parent.st_mode)
        or parent.st_uid != expected_uid
        or stat.S_IMODE(parent.st_mode) != 0o700
    ):
        raise PhysicalApprovalError(
            f"{label} parent must be owner-owned mode 0700"
        )
    if (
        stat.S_ISLNK(metadata.st_mode)
        or not stat.S_ISREG(metadata.st_mode)
        or metadata.st_uid != expected_uid
        or stat.S_IMODE(metadata.st_mode) != 0o600
    ):
        raise PhysicalApprovalError(
            f"{label} must be an owner-owned regular mode-0600 file"
        )
    if metadata.st_size > 256 * 1024:
        raise PhysicalApprovalError(f"{label} exceeds 256 KiB")
    flags = (
        os.O_RDONLY
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_NOFOLLOW", 0)
    )
    descriptor = None
    try:
        descriptor = os.open(path, flags)
        opened = os.fstat(descriptor)
        if (
            (opened.st_dev, opened.st_ino)
            != (metadata.st_dev, metadata.st_ino)
            or opened.st_uid != expected_uid
            or stat.S_IMODE(opened.st_mode) != 0o600
        ):
            raise PhysicalApprovalError(f"{label} changed while opening")
        chunks = []
        remaining = 256 * 1024 + 1
        while remaining:
            chunk = os.read(descriptor, min(remaining, 16 * 1024))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        raw = b"".join(chunks)
        after = os.fstat(descriptor)
        if (
            after.st_size != opened.st_size
            or after.st_mtime_ns != opened.st_mtime_ns
            or after.st_ctime_ns != opened.st_ctime_ns
        ):
            raise PhysicalApprovalError(f"{label} changed while reading")
    except OSError as exc:
        raise PhysicalApprovalError(f"cannot read {label}: {exc}") from exc
    finally:
        if descriptor is not None:
            os.close(descriptor)
    if len(raw) > 256 * 1024:
        raise PhysicalApprovalError(f"{label} exceeds 256 KiB")
    return raw


def _json(raw: bytes, label: str) -> dict[str, Any]:
    try:
        value = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PhysicalApprovalError(f"{label} is not valid JSON: {exc}") from exc
    if type(value) is not dict:
        raise PhysicalApprovalError(f"{label} must contain a JSON object")
    return value


def build_approval(
    draft: Mapping[str, Any],
    *,
    summaries: Mapping[str, tuple[Mapping[str, Any], Path, str]],
) -> dict[str, Any]:
    if "commissioning" in draft:
        raise PhysicalApprovalError(
            "approval draft must not supply commissioning evidence"
        )
    if "motion_profile" in draft:
        raise PhysicalApprovalError(
            "physical approval v3 must not supply a motion_profile"
        )
    active_sides = draft.get("active_sides")
    if (
        type(active_sides) is not list
        or not active_sides
        or set(summaries) != set(active_sides)
    ):
        raise PhysicalApprovalError(
            "one commissioning summary is required for every active side"
        )
    hands = draft.get("hands")
    code = draft.get("code")
    if type(hands) is not dict or type(code) is not dict:
        raise PhysicalApprovalError("approval draft lacks hands or code")
    commissioning = {}
    for side in active_sides:
        summary, summary_path, summary_sha256 = summaries[side]
        if summary.get("schema") != COMMISSIONING_SUMMARY_SCHEMA:
            raise PhysicalApprovalError(
                f"{side} commissioning summary schema is unsupported"
            )
        if (
            summary.get("passed") is not True
            or summary.get("error") != ""
            or summary.get("side") != side
        ):
            raise PhysicalApprovalError(
                f"{side} commissioning summary did not pass cleanly"
            )
        profile = summary.get("profile")
        if (
            type(profile) is not dict
            or set(profile) != {"path", "sha256", "profile_id"}
        ):
            raise PhysicalApprovalError(
                f"{side} commissioning profile identity is missing"
            )
        if type(hands.get(side)) is not dict:
            raise PhysicalApprovalError(
                f"approval draft lacks the {side} hand"
            )
        approved_hand = hands[side]
        device = summary.get("device_identity")
        adapter = summary.get("adapter_identity")
        if type(device) is not dict or type(adapter) is not dict:
            raise PhysicalApprovalError(
                f"{side} commissioning lacks hand/adapter identity"
            )
        if (
            device.get("serial_number") != approved_hand.get("hand_serial")
            or device.get("hardware_type") != approved_hand.get("hardware_type")
        ):
            raise PhysicalApprovalError(
                f"{side} commissioning hand identity differs from approval"
            )
        identity_pairs = {
            "serial": "adapter_serial",
            "id_path": "adapter_id_path",
            "vid": "adapter_vid",
            "pid": "adapter_pid",
        }
        for summary_key, approval_key in identity_pairs.items():
            if adapter.get(summary_key) != approved_hand.get(approval_key):
                raise PhysicalApprovalError(
                    f"{side} commissioning adapter {summary_key} differs from approval"
                )
        summary_code = summary.get("code")
        if (
            type(summary_code) is not dict
            or summary_code.get("revo2_commit") != code.get("revo2_commit")
        ):
            raise PhysicalApprovalError(
                f"{side} commissioning Revo2 commit differs from approval"
            )
        config_identity = summary.get("commissioning_config")
        if (
            type(config_identity) is not dict
            or set(config_identity) != {"path", "sha256"}
        ):
            raise PhysicalApprovalError(
                f"{side} commissioning config identity is missing"
            )
        config_path = Path(str(config_identity.get("path", "")))
        config_raw = _read_owner_file(
            config_path, f"{side} commissioning config"
        )
        config_sha256 = hashlib.sha256(config_raw).hexdigest()
        if config_sha256 != config_identity.get("sha256"):
            raise PhysicalApprovalError(
                f"{side} commissioning config SHA-256 differs from summary"
            )
        config_value = _json(config_raw, f"{side} commissioning config")
        try:
            run_config = parse_single_hand_commissioning_run_config(config_value)
        except SingleHandCommissioningError as exc:
            raise PhysicalApprovalError(
                f"{side} commissioning config is invalid: {exc}"
            ) from exc
        if (
            run_config.motion.side != side
            or run_config.expected_revo2_commit != code.get("revo2_commit")
            or run_config.hand_serial != approved_hand.get("hand_serial")
            or run_config.hardware_type != approved_hand.get("hardware_type")
            or run_config.physical_safety_profile
            != profile.get("path")
            or run_config.physical_safety_profile_sha256
            != profile.get("sha256")
        ):
            raise PhysicalApprovalError(
                f"{side} commissioning config differs from approval"
            )
        events_path = Path(str(summary.get("events_path", "")))
        events_raw = _read_owner_file(
            events_path, f"{side} commissioning events"
        )
        events_sha256 = hashlib.sha256(events_raw).hexdigest()
        if events_sha256 != summary.get("events_sha256"):
            raise PhysicalApprovalError(
                f"{side} commissioning events SHA-256 differs from summary"
            )
        commissioning[side] = {
            "summary_path": str(summary_path),
            "summary_sha256": summary_sha256,
            "evidence_path": str(events_path),
            "evidence_sha256": events_sha256,
            "config_path": str(config_path),
            "config_sha256": config_sha256,
            "passed": True,
        }
    return {
        **dict(draft),
        "commissioning": commissioning,
    }


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--draft", required=True, type=Path)
    parser.add_argument(
        "--commissioning-summary",
        required=True,
        action="append",
        metavar="SIDE=/ABS/PATH",
        help="repeat once for every active side",
    )
    parser.add_argument("--output", required=True, type=Path)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    try:
        _require_isolated_runtime()
        args = build_arg_parser().parse_args(argv)
        draft_raw = _read_owner_file(args.draft, "approval draft")
        summaries = {}
        for item in args.commissioning_summary:
            side, separator, raw_path = item.partition("=")
            if (
                not separator
                or side not in ("left", "right")
                or side in summaries
            ):
                raise PhysicalApprovalError(
                    "--commissioning-summary must be unique SIDE=/ABS/PATH"
                )
            summary_path = Path(raw_path)
            summary_raw = _read_owner_file(
                summary_path, f"{side} commissioning summary"
            )
            summaries[side] = (
                _json(summary_raw, f"{side} commissioning summary"),
                summary_path,
                hashlib.sha256(summary_raw).hexdigest(),
            )
        approval = build_approval(
            _json(draft_raw, "approval draft"),
            summaries=summaries,
        )
        digest = write_physical_approval(args.output, approval)
        print(
            json.dumps(
                {
                    "schema": approval["schema"],
                    "output": str(args.output),
                    "sha256": digest,
                },
                sort_keys=True,
            )
        )
    except (OSError, PhysicalApprovalError) as exc:
        print(f"[create-physical-approval] ERROR: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
