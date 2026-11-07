#!/usr/bin/env python3
"""Compatibility name for the generic explicit-selection Thor launcher.

Requires --root, --bundle and --model-path. The old fixed-release/waiver CLI is
intentionally unsupported: ordinary serving has no historical evidence gate.
"""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from md_wla_thor.launch_thor_model_service import main


if __name__ == '__main__':
    main()
