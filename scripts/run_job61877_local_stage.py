#!/usr/bin/env python3
"""Run one explicit Job61877 local tool with clean env and exclusive receipts."""
import argparse
import datetime
import hashlib
import json
import os
from pathlib import Path
import resource
import subprocess
import time

ROOT = Path(__file__).resolve().parents[1]
RUN = ROOT / 'experiments/job61877-d2-local-20261009-r1'
PYTHON = ROOT / '.venv-job61877-reference/bin/python'
SOURCE = RUN / 'authenticated-source'
CHECKPOINT = RUN / 'inputs/dcp/step-55000'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('stage', choices=['export', 'capture', 'compare'])
    parser.add_argument('--probe', type=Path, required=True)
    parser.add_argument('--attempt', required=True)
    parser.add_argument('--backbone-proof', type=Path, default=RUN / 'inputs/backbone-upstream-attempt1/receipt.json')
    a = parser.parse_args()
    if not a.attempt.isalnum():
        parser.error('attempt must contain only letters and digits')
    probe = json.loads(a.probe.read_text())
    if probe.get('passed') is not True:
        parser.error('successful isolated runtime probe required')
    if not (RUN / 'acceptance_protocol.json').is_file() or not (RUN / 'inputs/selection.json').is_file():
        parser.error('selection and pre-result protocol required')
    backbone_proof_hash = None
    if a.stage == 'compare':
        proof = json.loads(a.backbone_proof.read_text())
        tree = RUN / 'inputs/backbone/.cache/huggingface/trees/851bf6e806efd8d0a36b00ddf55e13ccb7b8cd0a.json'
        if (proof.get('passed') is not True or proof.get('revision') != '851bf6e806efd8d0a36b00ddf55e13ccb7b8cd0a'
                or proof.get('runtime_tree') != str(tree) or tree.is_symlink()
                or hashlib.sha256(tree.read_bytes()).hexdigest() != proof.get('runtime_tree_sha256')):
            parser.error('Verified fixed-revision backbone provenance required')
        backbone_proof_hash = hashlib.sha256(a.backbone_proof.read_bytes()).hexdigest()
    base = [str(PYTHON), '-I', '-B', '-m']
    if a.stage == 'export':
        argv = base + ['md_wla.cli.export_brainco_bundle', '--checkpoint', str(CHECKPOINT),
                       '--output', str(RUN / 'bundle'), '--model-config', str(SOURCE / 'configs/model/qwen35_4b.yaml'),
                       '--adapter-source', '95cfdf86194a148684fb8971d4c12a112b26c655']
    elif a.stage == 'capture':
        argv = base + ['md_wla.cli.capture_brainco_deployment', '--bundle', str(RUN / 'bundle'),
                       '--cluster-profile', str(RUN / 'local-data-profile.json'),
                       '--data-profile', str(SOURCE / 'configs/data/brainco_psi_sonic10_v1.yaml'),
                       '--split', 'holdout', '--seed', '20261001', '--output', str(RUN / 'trace')]
    else:
        argv = base + ['md_wla.cli.compare_brainco_deployment', '--bundle', str(RUN / 'bundle'),
                       '--trace', str(RUN / 'trace'), '--model-path', str(RUN / 'inputs/backbone'),
                       '--device', 'cuda', '--checkpoint', str(CHECKPOINT),
                       '--training-source-root', str(SOURCE), '--warm-requests', '20',
                       '--output', str(RUN / ('parity-' + a.attempt))]
    environment = {'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8', 'PYTHONNOUSERSITE': '1',
                   'PYTHONUNBUFFERED': '1', 'HF_HUB_OFFLINE': '1', 'TRANSFORMERS_OFFLINE': '1',
                   'HF_HOME': str(RUN / 'hf-cache'), 'TRITON_CACHE_DIR': str(RUN / 'triton-cache'),
                   'TORCHINDUCTOR_CACHE_DIR': str(RUN / 'torchinductor-cache'),
                   'MD_WLA_REQUIRE_QWEN35_FAST_KERNELS': '1', 'CUDA_VISIBLE_DEVICES': '0'}
    attempt = RUN / 'tool-attempts' / (a.stage + '-' + a.attempt)
    attempt.mkdir(parents=True, exist_ok=False)
    record = {'schema': 'wla.deploy.local_tool_attempt.v1', 'stage': a.stage, 'argv': argv,
              'environment': environment, 'authorization': {'robot': False, 'thor': False, 'local_gpu': a.stage == 'compare'},
              'backbone_proof_sha256': backbone_proof_hash,
              'runtime_probe': str(a.probe.resolve()), 'runtime_probe_sha256': hashlib.sha256(a.probe.read_bytes()).hexdigest(),
              'started_at': datetime.datetime.now(datetime.timezone.utc).isoformat(), 'passed': False}
    (attempt / 'launch.json').write_text(json.dumps(record, indent=2) + '\n')
    start = time.monotonic()
    code = 1
    try:
        with (attempt / 'stdout.log').open('xb') as out, (attempt / 'stderr.log').open('xb') as err:
            child = subprocess.Popen(argv, env=environment, cwd=ROOT, stdin=subprocess.DEVNULL,
                                     stdout=out, stderr=err)
            record['pid'] = child.pid
            print(json.dumps({'stage': a.stage, 'pid': child.pid, 'logs': str(attempt)}), flush=True)
            try:
                code = child.wait()
            finally:
                if child.poll() is None:
                    child.terminate()
                    try:
                        child.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        child.kill()
                        child.wait()
        record['returncode'] = code
        record['passed'] = code == 0
    except BaseException as exc:
        record['error'] = f'{type(exc).__name__}: {exc}'
        raise
    finally:
        record.update(elapsed_seconds=time.monotonic()-start,
                      finished_at=datetime.datetime.now(datetime.timezone.utc).isoformat(),
                      child_peak_rss_kib=resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss)
        with (attempt / 'result.json').open('x') as handle:
            json.dump(record, handle, indent=2)
            handle.write('\n')
        print(json.dumps({'stage': a.stage, 'passed': record['passed'], 'returncode': code,
                          'elapsed_seconds': record['elapsed_seconds'], 'receipt': str(attempt / 'result.json')}), flush=True)
    return code


if __name__ == '__main__':
    raise SystemExit(main())
