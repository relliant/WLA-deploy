#!/usr/bin/env python3
"""Inspect a full native build without constructing the controller; pin its stop entry."""
from __future__ import annotations
import argparse
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / 'experiments/job61877-native-fullbuild-20261013-r1/stage_candidate.py'


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--candidate', type=Path, required=True)
    args = parser.parse_args()
    out = args.candidate.resolve()
    if out.parent != ROOT / 'experiments' or not re.fullmatch(r'job61877-native-[a-zA-Z0-9-]+', out.name):
        parser.error('candidate must be a direct experiments/job61877-native-* directory')
    if not (out / 'robot-build-receipt.json').is_file():
        parser.error('candidate requires a completed full robot build receipt')
    stage = out / 'stage_candidate.py'
    if stage.exists() or (out / 'robot-deployment-receipt.json').exists():
        parser.error('stage evidence already exists; refusing overwrite')
    source = TEMPLATE.read_text()
    before = '''        'startup currently releases motion service before loading the decoder/input',
        'startup INIT uses standing ramp rather than first-token decoder handover',
'''
    after = '''        'on-site explicit startup authorization and first-token handover not physically qualified',
'''
    if source.count(before) != 1:
        raise RuntimeError('Inspection template differs from the reviewed version')
    source = source.replace(before, after)
    # r4 adds a no-device capability flag; pin the current expected early branch.
    source = source.replace('"hand_backend_required":"none","controller_constructed":false',
                            '"hand_backend_required":"none","fixed_endpoint_supported":true,"controller_constructed":false')
    source = source.replace("and info.get('encoder_required') is False)",
                            "and info.get('encoder_required') is False and info.get('fixed_endpoint_supported') is True)")
    compile(source, str(stage), 'exec')
    with stage.open('x') as stream:
        stream.write(source)
    return subprocess.run([sys.executable, '-B', str(stage)], cwd=ROOT).returncode


if __name__ == '__main__':
    sys.exit(main())
