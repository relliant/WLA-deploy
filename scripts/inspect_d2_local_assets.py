"""Read-only local artifact and pickle-opcode inventory; no model imports."""
import argparse
import hashlib
import importlib.metadata
import json
from pathlib import Path
import pickletools


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--root', type=Path, required=True)
    p.add_argument('--output', type=Path, required=True)
    args = p.parse_args()
    root = args.root
    metadata = root / 'experiments/job61877-d2-local-20261009-r1/inputs/copied/checkpoint/step-55000/.metadata'
    data = metadata.read_bytes()
    count = 0
    max_memo = 0
    globals_ = set()
    for opcode, arg, pos in pickletools.genops(data):
        count += 1
        if opcode.name in {'BINPUT','LONG_BINPUT','PUT','BINGET','LONG_BINGET','GET'}:
            max_memo = max(max_memo, int(arg))
        if opcode.name == 'GLOBAL':
            globals_.add(arg)
    wheel = root / 'releases/brainco-kit-32d4d52871/wheels/md_wla-0.1.0-py3-none-any.whl'
    result = {'metadata': {'bytes':len(data), 'sha256':hashlib.sha256(data).hexdigest(),
              'opcode_count':count, 'max_explicit_memo':max_memo, 'globals':sorted(globals_),
              'deserialized':False}, 'runtime_wheel_exists':wheel.is_file()}
    if wheel.is_file():
        result['runtime_wheel'] = {'bytes':wheel.stat().st_size, 'sha256':hashlib.sha256(wheel.read_bytes()).hexdigest()}
    packages = {}
    for name in ('torch','transformers','safetensors','torchvision','numpy','av','pyarrow'):
        try:
            packages[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            packages[name] = None
    result['packages'] = packages
    with args.output.open('x') as handle:
        json.dump(result, handle, indent=2, sort_keys=True)
    print(json.dumps(result, sort_keys=True))


if __name__ == '__main__':
    main()
