#!/usr/bin/env python3
"""Compatibility entrypoint; implementation lives in src/."""
from pathlib import Path
import runpy, sys
here = Path(__file__).resolve().parent
candidates = (here / 'lib', here.parent.parent / 'src')
for src in candidates:
    if src.is_dir():
        sys.path.insert(0, str(src))
        break
if __name__ == '__main__':
    runpy.run_module('md_wla_thor.gr00t.gr00t_model_selection', run_name='__main__')
