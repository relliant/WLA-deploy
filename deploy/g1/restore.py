#!/usr/bin/env python3
"""Historical G1 archive inspection only; legacy restore is permanently refused.

This directory remains immutable evidence for the old hand-agent recovery chain.
It must not be used to restore a runtime because doing so would silently
reintroduce the retired executor.  Use unified_recovery.py to build, verify, and
restore a new unified-executor package.  --inspect-history performs only local,
read-only structural inspection of this archive.
"""
from __future__ import annotations

import argparse
from pathlib import Path

ROOT = Path(__file__).resolve().parent
REQUIRED_FILES = (
    "assets/native-controller/g1_deploy_onnx_ref",
    "assets/native-controller/manifest.json",
    "assets/sonic/model_encoder.onnx",
    "assets/sonic/model_decoder.onnx",
    "assets/sonic/observation_config.yaml",
    "tools/md_wla_robot_session.py",
    "tools/md_wla_controller.py",
    "deploy/site.json",
    "components/robot-runtime.tar.gz",
    "components/revo2-source.bundle",
)
REQUIRED_DIRECTORIES = ("assets", "tools", "deploy", "components")
REFUSAL = (
    "legacy restore is disabled before any destination write: this archive "
    "contains the retired hand executor; use "
    "src/md_wla_deploy_kit/unified_recovery.py"
)


def inspect_history(root: Path = ROOT) -> int:
    """Read-only structural inventory; no extraction, clone, or digest claim."""
    root = root.resolve(strict=True)
    invalid = []
    for name, kind in ((*[(name, "file") for name in REQUIRED_FILES],
                        *[(name, "directory") for name in REQUIRED_DIRECTORIES])):
        path = root / name
        try:
            path.resolve(strict=True).relative_to(root)
        except (FileNotFoundError, RuntimeError, ValueError):
            invalid.append(name)
            continue
        expected = path.is_file() if kind == "file" else path.is_dir()
        if path.is_symlink() or not expected:
            invalid.append(name)
    if invalid:
        raise ValueError("incomplete/invalid historical archive: " + ", ".join(sorted(invalid)))
    return len(REQUIRED_FILES) + len(REQUIRED_DIRECTORIES)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inspect-history", action="store_true",
                        help="read-only structural inspection of historical payloads")
    # Retain the old spelling solely to produce the deliberate refusal rather
    # than an ambiguous unknown-option error. It is never resolved or created.
    parser.add_argument("--destination", type=Path, help=argparse.SUPPRESS)
    args, unknown = parser.parse_known_args(argv)
    if args.inspect_history:
        if args.destination is not None or unknown:
            parser.error("--inspect-history accepts no restore options")
        try:
            count = inspect_history()
        except (OSError, ValueError) as exc:
            parser.error(str(exc))
        print(f"HISTORICAL_ARCHIVE_INSPECTED structural_entries={count} digests=not_compared restore=disabled")
        return 0
    parser.error(REFUSAL)


if __name__ == "__main__":
    raise SystemExit(main())
