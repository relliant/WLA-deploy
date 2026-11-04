#!/usr/bin/env python3
"""CLI wrapper for :mod:`revo2_control.sonic_glove_source`."""

import sys
from pathlib import Path

# Always use this checkout's contract/solver when the script is launched from
# an isolated deployment worktree.  Otherwise an editable install from an old
# checkout can silently supply a different wire schema or channel mapping.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from revo2_control.sonic_glove_source import main


if __name__ == "__main__":
    raise SystemExit(main())
