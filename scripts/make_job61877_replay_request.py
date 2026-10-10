#!/usr/bin/env python3
"""Derive a protocol request from the freshly captured trace; no model/GPU load."""
import argparse
import json
from pathlib import Path


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--bundle', type=Path, required=True)
    p.add_argument('--trace', type=Path, required=True)
    p.add_argument('--output', type=Path, required=True)
    a = p.parse_args()
    if a.output.exists():
        p.error('output must be new')
    from md_wla.deploy.brainco.bundle import load_bundle
    from md_wla.deploy.brainco.trace import load_trace
    from md_wla.deploy.brainco.replay import _request
    contract = load_bundle(a.bundle, verify_weights=False)
    meta, records = load_trace(a.trace, contract)
    if len(records) < 8 or meta.get('input_parity_passed') is not True:
        p.error('at least eight passing newly captured anchors required')
    packet = _request(records[0], contract, 0, session_id='local-service-replay-input')
    with a.output.open('x') as handle:
        json.dump(packet, handle, allow_nan=False, separators=(',', ':'))
        handle.write('\n')
    print(json.dumps({'output': str(a.output), 'bundle_id': contract.bundle_id, 'samples': len(records)}))


if __name__ == '__main__':
    main()
