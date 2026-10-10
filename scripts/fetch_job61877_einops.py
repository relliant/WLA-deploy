#!/usr/bin/env python3
"""Fetch the explicitly reviewed missing einops wheel and validate its PyPI hash."""
import argparse
import datetime
import hashlib
import json
import os
from pathlib import Path
import subprocess
import urllib.request

URL = 'https://files.pythonhosted.org/packages/87/62/9773de14fe6c45c23649e98b83231fffd7b9892b6cf863251dc2afa73643/einops-0.8.1-py3-none-any.whl'
SHA = '919387eb55330f5757c6bea9165c5ff5cfe63a642682ea788a6d472576d81737'
SIZE = 64359


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--output', type=Path, required=True)
    p.add_argument('--via-readonly-cpu-pod', action='store_true')
    a = p.parse_args()
    if a.output.exists():
        p.error('output directory must be new')
    a.output.mkdir(parents=True)
    receipt = {'schema': 'wla.deploy.public_dependency_fetch.v1', 'name': 'einops', 'version': '0.8.1',
               'metadata_url': 'https://pypi.org/pypi/einops/0.8.1/json', 'url': URL,
               'expected_sha256': SHA, 'expected_bytes': SIZE, 'passed': False,
               'reason': 'observed missing required FLA dependency in runtime-probe-attempt3.json',
               'training_einops_version_verified': False, 'GPU_used': False,
               'remote_files_modified': False, 'started_at': datetime.datetime.now(datetime.timezone.utc).isoformat()}
    try:
        if a.via_readonly_cpu_pod:
            payload = f'import sys,urllib.request; r=urllib.request.urlopen({URL!r}, timeout=30); sys.stdout.buffer.write(r.read({SIZE + 1}))'
            command = ['ssh', '-F', '/home/sia_luo/.ssh/config', '-o', 'BatchMode=yes',
                       '-o', 'StrictHostKeyChecking=yes', '-o', 'ConnectTimeout=15',
                       'mondo-aliyun-h100', '/opt/miniforge/envs/isaacray/bin/python3 -I -B -']
            result = subprocess.run(command, input=payload.encode(), capture_output=True, timeout=60)
            if result.returncode:
                raise RuntimeError(result.stderr.decode(errors='replace')[-2000:])
            data = result.stdout
            receipt['transport'] = 'public_HTTPS_via_existing_readonly_CPU_pod'
        else:
            with urllib.request.urlopen(URL, timeout=30) as r:
                data = r.read(SIZE + 1)
            receipt['transport'] = 'public_HTTPS_local'
        actual = hashlib.sha256(data).hexdigest()
        receipt.update(observed_sha256=actual, observed_bytes=len(data))
        if len(data) != SIZE or actual != SHA:
            raise ValueError('Wheel bytes do not match the pinned PyPI artifact')
        wheel = a.output / 'einops-0.8.1-py3-none-any.whl'
        with wheel.open('xb') as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        receipt.update(passed=True, wheel=str(wheel.resolve()))
    except BaseException as exc:
        receipt['error'] = f'{type(exc).__name__}: {exc}'
    receipt['finished_at'] = datetime.datetime.now(datetime.timezone.utc).isoformat()
    with (a.output / 'fetch-receipt.json').open('x') as handle:
        json.dump(receipt, handle, indent=2)
        handle.write('\n')
    print(json.dumps(receipt), flush=True)
    return 0 if receipt['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
