#!/usr/bin/env python3
"""Explicit local CUDA/fast-kernel probe, with exclusive evidence and no model load."""
import argparse
import datetime
import hashlib
import importlib.metadata as metadata
import json
import os
from pathlib import Path
import platform
import sys
import traceback
import zipfile


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--output', type=Path, required=True)
    p.add_argument('--runtime-wheel', type=Path, required=True)
    a = p.parse_args()
    a.output.parent.mkdir(parents=True, exist_ok=True)
    # Reserve evidence before imports/GPU allocation; previous attempts survive.
    with a.output.open('x') as evidence:
        result = {'schema': 'wla.deploy.local_runtime_probe.v1',
                  'started_at': datetime.datetime.now(datetime.timezone.utc).isoformat(),
                  'python': sys.version, 'executable': sys.executable,
                  'platform': platform.platform(), 'sys_path': sys.path,
                  'behavior_environment': {k:v for k,v in os.environ.items() if k.startswith(('MD_WLA_', 'CUDA_', 'TORCH_', 'NVIDIA_'))},
                  'robot_control': False, 'model_loaded': False, 'passed': False}
        try:
            names = ['torch', 'torchvision', 'transformers', 'numpy', 'sympy', 'mpmath',
                     'causal-conv1d', 'fla-core', 'flash-linear-attention', 'triton', 'einops', 'scipy', 'md-wla']
            result['versions'] = {n: metadata.version(n) for n in names}
            result['runtime_wheel_sha256'] = hashlib.sha256(a.runtime_wheel.read_bytes()).hexdigest()
            distribution = metadata.distribution('md-wla')
            hashes = {}
            with zipfile.ZipFile(a.runtime_wheel) as wheel:
                for name in wheel.namelist():
                    if name.startswith('md_wla/') and not name.endswith('/'):
                        expected = wheel.read(name)
                        actual = Path(distribution.locate_file(name)).read_bytes()
                        if actual != expected:
                            raise RuntimeError(f'Installed runtime differs from authenticated wheel: {name}')
                        hashes[name] = hashlib.sha256(actual).hexdigest()
            result['installed_runtime_payload_hashes'] = hashes
            import torch
            result['torch_file'] = torch.__file__
            result['torch_version'] = torch.__version__
            result['torch_cuda'] = torch.version.cuda
            result['cuda_available'] = torch.cuda.is_available()
            if not result['cuda_available']:
                raise RuntimeError('CUDA is unavailable in the isolated interpreter')
            result['device_name'] = torch.cuda.get_device_name(0)
            result['cuda_memory_before'] = torch.cuda.mem_get_info(0)
            x = torch.arange(1024, dtype=torch.float32, device='cuda').reshape(32, 32).to(torch.bfloat16)
            y = x @ x.T
            torch.cuda.synchronize()
            result['bf16_matmul'] = {'finite': bool(torch.isfinite(y).all().item()), 'shape': list(y.shape), 'dtype': str(y.dtype)}
            if not result['bf16_matmul']['finite']:
                raise RuntimeError('BF16 matmul contains non-finite values')
            import causal_conv1d
            import fla
            from md_wla.qwen35_fast_kernels import inspect_qwen35_fast_kernels
            result['fast_kernels'] = inspect_qwen35_fast_kernels().to_dict()
            if not result['fast_kernels']['ready']:
                raise RuntimeError('Fast-kernel preflight failed')
            # Exercise the authenticated builder's import closure before a costly
            # checkpoint load. This checks dependencies without constructing a model.
            from md_wla.cli.train import _build_unsharded_model
            result['builder_import'] = {'passed': True, 'module': _build_unsharded_model.__module__}
            result['passed'] = True
        except BaseException as exc:
            result['error'] = {'type': type(exc).__name__, 'message': str(exc), 'traceback': traceback.format_exc()}
        result['finished_at'] = datetime.datetime.now(datetime.timezone.utc).isoformat()
        json.dump(result, evidence, indent=2, sort_keys=True)
        evidence.write('\n')
        evidence.flush()
        os.fsync(evidence.fileno())
    print(json.dumps({k: result.get(k) for k in ['passed', 'versions', 'device_name', 'fast_kernels', 'error']}), flush=True)
    return 0 if result['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
