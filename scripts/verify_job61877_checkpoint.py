"""Read-only verification of a pinned Job61877 checkpoint over SSH.

Only the trusted stdlib verifier is sent to the CPU NAS-access pod. No model,
CUDA, unrestricted pickle loader, or cluster job is used. Results are published
locally once, and input hashes must match the original observation.
"""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys

from md_wla_deploy.io import atomic_json, read_json


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--observation', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--host', default='mondo-aliyun-h100')
    parser.add_argument('--step', type=int, required=True)
    parser.add_argument('--metadata-only', action='store_true')
    args = parser.parse_args()
    if args.output.exists():
        parser.error('Output already exists; choose a new attempt path')
    observation = read_json(args.observation)
    candidates = [c for c in observation['checkpoints'] if c['step'] == args.step]
    if len(candidates) != 1 or not candidates[0]['publication_marker_valid']:
        parser.error('Step was not a published candidate in the pinned observation')
    candidate = candidates[0]
    verifier = Path(__file__).resolve().parents[1] / 'src/md_wla_deploy/dcp.py'
    code = verifier.read_text()
    expected = {'.metadata': candidate['metadata']['sha256'],
                'checkpoint.json': candidate['checkpoint']['sha256']}
    payload = code + '\n' + '\n'.join([
        'import platform, sys',
        f'report = verify_checkpoint({candidate["path"]!r}, expected_step={args.step}, hash_shards={not args.metadata_only!r})',
        f'expected = {expected!r}',
        'for name, digest in expected.items():',
        '    if report["files"].get(name, {}).get("sha256") != digest:',
        '        report.update(passed=False, status="blocked", error="Pinned input changed: " + name)',
        'report["host"] = platform.node()',
        'report["python"] = sys.executable',
        f'report["verifier_sha256"] = {hashlib.sha256(code.encode()).hexdigest()!r}',
        f'report["observation_sha256"] = {hashlib.sha256(args.observation.read_bytes()).hexdigest()!r}',
        'report["finished_at"] = datetime.now(timezone.utc).isoformat()',
        'print(json.dumps(report, sort_keys=True, allow_nan=False))',
    ])
    command = ['ssh', '-F', '/home/sia_luo/.ssh/config', '-o', 'BatchMode=yes',
               '-o', 'ConnectTimeout=15', '-o', 'StrictHostKeyChecking=yes',
               '--', args.host, 'python3 -']
    print(f'Verifying fixed step-{args.step}; full shard hashing={not args.metadata_only}', flush=True)
    result = subprocess.run(command, input=payload, text=True, capture_output=True, timeout=7200)
    if result.returncode:
        print(result.stderr, file=sys.stderr)
        return result.returncode
    report = json.loads(result.stdout)
    atomic_json(args.output, report, exclusive=True)
    print(json.dumps({k: report.get(k) for k in ('passed', 'step', 'referenced_shard_count',
        'referenced_shard_bytes', 'full_hashes', 'source_provenance_verified', 'error')}), flush=True)
    return 0 if report['passed'] else 1


if __name__ == '__main__':
    sys.exit(main())
