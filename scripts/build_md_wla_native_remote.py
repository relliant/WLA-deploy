#!/usr/bin/env python3
"""Build a generated Job61877 native candidate on G1 in its own experiment.

Uses the previously exercised build-only workflow, never launches G1Deploy.
Requires a new local generated candidate and a not-yet-existing remote directory.
All transmitted code, logs and the returned receipt are retained with the candidate.
"""
from __future__ import annotations
import argparse
import base64
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / 'experiments/job61877-native-fullbuild-20261013-r1/build_remote.py'


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--candidate', type=Path, required=True)
    parser.add_argument('--output', type=Path, help='new build experiment retaining an exact copy of the candidate')
    args = parser.parse_args()
    candidate = args.candidate.resolve()
    out = args.output.resolve() if args.output else candidate
    for directory in (candidate, out):
        if directory.parent != ROOT / 'experiments' or not re.fullmatch(r'job61877-native-[a-zA-Z0-9-]+', directory.name):
            parser.error('candidate/output must be direct experiments/job61877-native-* directories')
    if args.output:
        if out.exists():
            parser.error('output already exists; preserve it and select a new directory')
        manifest_bytes = (candidate / 'manifest.json').read_bytes()
        out.mkdir()
        shutil.copytree(candidate / 'g1_deploy_onnx_ref', out / 'g1_deploy_onnx_ref')
        (out / 'manifest.json').write_bytes(manifest_bytes)
        (out / 'source-candidate.json').write_text(json.dumps({
            'candidate': str(candidate), 'regenerated': False,
            'manifest_sha256': hashlib.sha256(manifest_bytes).hexdigest(),
        }, indent=2) + '\n')
    if (out / 'deployment-transcript.log').exists():
        parser.error('build attempt already exists; use a new candidate directory')
    manifest = json.loads((out / 'manifest.json').read_text())
    files = {}
    hashes = dict(manifest['candidate_patched_files_sha256'])
    hashes['include/job61877/lease_guard.hpp'] = manifest['lease_guard_sha256']
    hashes.update(manifest.get('helper_files_sha256', {}))
    # Include additional native helper headers using the generated tree itself;
    # their hashes are separately bound into the transmitted build payload.
    for path in (out / 'g1_deploy_onnx_ref/include/job61877').glob('*.hpp'):
        hashes.setdefault(str(path.relative_to(out / 'g1_deploy_onnx_ref')),
                          hashlib.sha256(path.read_bytes()).hexdigest())
    for name, expected in hashes.items():
        raw = (out / 'g1_deploy_onnx_ref' / name).read_bytes()
        if hashlib.sha256(raw).hexdigest() != expected:
            raise RuntimeError('Local candidate changed: ' + name)
        files[name] = base64.b64encode(raw).decode()
    template = TEMPLATE.read_text()
    replacements = {
        "OUT = ROOT / 'experiments' / 'job61877-native-fullbuild-20261013-r1'":
            "OUT = ROOT / 'experiments' / PAYLOAD['run_name']",
        "'.git', 'build', 'target', 'port-baseline', '__pycache__',":
            "'.git', 'build', 'target', 'port-baseline', '__pycache__', 'native-build-receipt.json',",
        "expected = (manifest['lease_guard_sha256'] if name == 'include/job61877/lease_guard.hpp'\n                    else manifest['candidate_patched_files_sha256'][name])":
            "expected = PAYLOAD['files_sha256'][name]",
        "'manifest': manifest, 'commands': [],":
            "'manifest': manifest, 'files_sha256': PAYLOAD['files_sha256'], 'commands': [],",
        "(OUT / 'configure-command.json').write_text(json.dumps(relocated, indent=2) + '\\n')":
            "(OUT / 'configure-command.json').write_text(json.dumps(relocated, indent=2) + '\\n')\n"
            "    (SOURCE / 'configure-command.json').write_text(json.dumps(relocated, indent=2) + '\\n')",
    }
    for before, after in replacements.items():
        if template.count(before) != 1:
            raise RuntimeError('Build template changed at: ' + before)
        template = template.replace(before, after)
    compile(template, 'build_remote.py', 'exec')
    payload = {'manifest': manifest, 'files': files, 'files_sha256': hashes, 'run_name': out.name}
    encoded = base64.b64encode(json.dumps(payload).encode()).decode()
    program = 'import base64,json\nPAYLOAD=json.loads(base64.b64decode(' + repr(encoded) + '))\n' + template
    (out / 'build_remote.py').write_text(template)
    (out / 'build-inputs.json').write_text(json.dumps({
        'files_sha256': hashes, 'template_sha256': hashlib.sha256(TEMPLATE.read_bytes()).hexdigest(),
        'remote_program_sha256': hashlib.sha256(program.encode()).hexdigest(),
    }, indent=2) + '\n')
    ssh = ['ssh', '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=yes',
           '-o', 'ConnectTimeout=8', '-o', 'ConnectionAttempts=1',
           '-o', 'ServerAliveInterval=15', '-o', 'ServerAliveCountMax=2',
           '-J', 'mondo-thor', 'unitree@192.168.103.74', '/usr/bin/python3 -I -B -']
    receipt = None
    with (out / 'deployment-transcript.log').open('x') as log:
        p = subprocess.Popen(ssh, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, text=True, bufsize=1)
        p.stdin.write(program)
        p.stdin.close()
        for line in p.stdout:
            log.write(line)
            log.flush()
            print(line, end='', flush=True)
            if line.startswith('@@BUILD_RECEIPT@@'):
                receipt = json.loads(line[len('@@BUILD_RECEIPT@@'):])
                (out / 'robot-build-receipt.json').write_text(json.dumps(receipt, indent=2) + '\n')
        rc = p.wait()
    passed = rc == 0 and receipt is not None and receipt['passed']
    (out / 'deployment-result.json').write_text(json.dumps({
        'returncode': rc, 'receipt_received': receipt is not None, 'passed': passed,
        'controller_started': False, 'robot_commands_sent': 0,
    }, indent=2) + '\n')
    return 0 if passed else (rc or 1)


if __name__ == '__main__':
    sys.exit(main())
