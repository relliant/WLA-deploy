#!/usr/bin/env python3
"""Create one canonical owner-only physical motion profile from a reviewed draft."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
from typing import Sequence

_ROOT = Path(__file__).resolve().parents[1]
_SOURCE_ROOT = _ROOT / "src"
if str(_SOURCE_ROOT) not in sys.path:
    sys.path.insert(0, str(_SOURCE_ROOT))

from revo2_control.physical_motion_guard import (  # noqa: E402
    PhysicalMotionGuardError,
    write_physical_motion_profile,
)
from revo2_control.single_hand_commissioning import (  # noqa: E402
    SingleHandCommissioningError,
    read_owner_only_json,
)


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
    parser.add_argument("--draft", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    return parser


def _require_isolated_runtime() -> None:
    if not sys.flags.isolated or not sys.flags.dont_write_bytecode:
        raise PhysicalMotionGuardError(
            "profile creation must use Python flags '-I -B'"
        )
    inherited = [name for name in _FORBIDDEN_ENV if name in os.environ]
    if inherited:
        raise PhysicalMotionGuardError(
            "profile creation inherited forbidden environment variables: "
            + ", ".join(sorted(inherited))
        )


def main(argv: Sequence[str] | None = None) -> int:
    try:
        _require_isolated_runtime()
        args = build_arg_parser().parse_args(argv)
        value, draft_sha256 = read_owner_only_json(
            args.draft,
            label="physical motion profile draft",
        )
        digest = write_physical_motion_profile(args.output, value)
        print(
            json.dumps(
                {
                    "schema": value["schema"],
                    "active_sides": value.get(
                        "active_sides",
                        ["left", "right"],
                    ),
                    "draft_sha256": draft_sha256,
                    "output": str(args.output),
                    "sha256": digest,
                },
                sort_keys=True,
            )
        )
    except (
        KeyError,
        OSError,
        PhysicalMotionGuardError,
        SingleHandCommissioningError,
    ) as exc:
        print(f"[create-physical-motion-profile] ERROR: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
