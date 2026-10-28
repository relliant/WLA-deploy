#!/usr/bin/env python3
"""Build a generated md_wla native candidate on G1 under /tmp.

Uses the previously exercised build-only workflow, never launches G1Deploy.
Requires a new local generated candidate and a not-yet-existing remote directory.
All transmitted code, logs and the returned receipt are retained with the candidate.
"""
from __future__ import annotations
import argparse
import base64
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]

# Self-contained robot-side build program. It copies the baseline source into an
# isolated experiment tree, applies the transmitted patched files, and runs the
# existing configure/build workflow. No hash or SHA evidence chain is used.
REMOTE = r'''
import base64, datetime, json, os, shutil, subprocess, sys, time
from pathlib import Path

ROOT = Path('/home/unitree/lsy/md_wla_deploy')
BASE = ROOT / 'sonic-controller'
OUT = Path('/tmp') / PAYLOAD['run_name']
SOURCE = OUT / 'sonic-controller'
G1 = Path('src/g1/g1_deploy_onnx_ref')

def utc():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()

if OUT.exists():
    raise RuntimeError('Refusing to overwrite existing experiment: ' + str(OUT))
manifest = PAYLOAD['manifest']
if shutil.disk_usage(OUT.parent).free < 8 * 1024 ** 3:
    raise RuntimeError('Less than 8 GiB free for isolated build')
config = json.loads((BASE / 'configure-command.json').read_text())
if config['argv'][0] != 'cmake':
    raise RuntimeError('Unexpected build configuration entry')
OUT.mkdir(parents=True)
report = {
    'schema': 'md_wla.full_controller_build.v1', 'started_at': utc(),
    'passed': False, 'controller_built': False, 'controller_started': False,
    'controller_constructed': False, 'hardware_io': False,
    'physical_control_ready': False, 'physical_stop_verified': False,
    'robot_commands_sent': 0, 'source': str(SOURCE),
    'decoder_rebuilt': False, 'planner_downloaded': False,
    'manifest': manifest, 'commands': [],
}

def save():
    (OUT / 'build-receipt.json').write_text(json.dumps(report, indent=2) + '\n')

def run(name, argv, env=None, timeout=1200):
    print('COMMAND ' + name + ': ' + repr(argv), flush=True)
    started = time.monotonic()
    logfile = OUT / (name + '.log')
    with logfile.open('w') as log:
        # CMake/build output is inherited by a bounded timeout process. No
        # controller executable is ever included in an executed command here.
        p = subprocess.Popen(['/usr/bin/timeout', '--signal=TERM', '--kill-after=10s',
                              str(timeout) + 's'] + argv, cwd=str(SOURCE),
                             env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             universal_newlines=True, bufsize=1)
        for line in p.stdout:
            log.write(line)
            log.flush()
            print(line, end='', flush=True)
        rc = p.wait()
    report['commands'].append({'name': name, 'argv': argv, 'returncode': rc,
                               'duration_seconds': time.monotonic() - started,
                               'log': str(logfile)})
    save()
    if rc:
        raise RuntimeError(name + ' failed: ' + str(rc))
    return logfile.read_text()

try:
    save()
    print('Preparing isolated source tree: ' + str(SOURCE), flush=True)
    shutil.copytree(BASE, SOURCE, symlinks=True, ignore=shutil.ignore_patterns(
        '.git', 'build', 'target', 'port-baseline', '__pycache__',
        '*.onnx', '*.trt', '*.engine', '*.mp4', '*.bag'))
    for name, encoded in PAYLOAD['files'].items():
        rel = Path(name)
        if rel.is_absolute() or '..' in rel.parts:
            raise RuntimeError('Invalid candidate path')
        path = SOURCE / G1 / rel
        if path.is_symlink() or not str(path.resolve()).startswith(str(SOURCE.resolve()) + '/'):
            raise RuntimeError('Candidate patch escapes isolated source tree')
        raw = base64.b64decode(encoded, validate=True)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
    # Preserve original build configuration; only relocate source/build/cache.
    argv = [part.replace(str(BASE), str(SOURCE)) for part in config['argv']]
    env = os.environ.copy()
    env.update(config['env'])
    cache = OUT / 'cache'
    (cache / 'tmp').mkdir(parents=True)
    env.update(TMPDIR=str(cache / 'tmp'), TMP=str(cache / 'tmp'), TEMP=str(cache / 'tmp'),
               XDG_CACHE_HOME=str(cache))
    if env.get('HAS_ROS2') != '0':
        raise RuntimeError('Unexpected ROS build mode')
    relocated = {'argv': argv, 'env': {k: env[k] for k in config['env']}}
    (OUT / 'configure-command.json').write_text(json.dumps(relocated, indent=2) + '\n')
    (SOURCE / 'configure-command.json').write_text(json.dumps(relocated, indent=2) + '\n')
    (OUT / 'candidate-manifest.json').write_text(json.dumps(manifest, indent=2) + '\n')
    report['build_configuration'] = relocated
    run('configure', argv, env, timeout=180)
    run('build', ['cmake', '--build', str(SOURCE / 'build'), '--target',
                  'g1_deploy_onnx_ref', '-j4'], env, timeout=1200)
    binary = SOURCE / 'target/release/g1_deploy_onnx_ref'
    if not binary.is_file() or binary.is_symlink():
        raise RuntimeError('Expected isolated controller binary missing')
    report.update(controller_built=True, binary=str(binary),
                  binary_size=binary.stat().st_size)
    run('file', ['file', str(binary)], env, timeout=15)
    dependencies = run('ldd', ['ldd', str(binary)], env, timeout=15)
    if 'not found' in dependencies or '/mnt/data/' in dependencies:
        raise RuntimeError('Unresolved or AGX-dependent runtime library')
    run('elf-header', ['readelf', '-h', str(binary)], env, timeout=15)
    report['passed'] = True
except Exception as exc:
    report['error'] = str(exc)
finally:
    report['finished_at'] = utc()
    save()
    print('@@BUILD_RECEIPT@@' + json.dumps(report), flush=True)
sys.exit(0 if report['passed'] else 1)
'''


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--candidate', type=Path, required=True)
    parser.add_argument('--output', type=Path, help='new build experiment retaining an exact copy of the candidate')
    parser.add_argument('--ssh-alias', default='unitree@192.168.123.164',
                        help='robot SSH destination; defaults to the wired G1 address')
    parser.add_argument('--jump', default='mondo-thor', help='SSH jump host')
    args = parser.parse_args()
    candidate = args.candidate.resolve()
    out = args.output.resolve() if args.output else candidate
    for directory in (candidate, out):
        # The candidate may live anywhere (one-off work belongs under /tmp), but it
        # must be a directory named md_wla-native-*: the remote build experiment is
        # created under that same name on the robot.
        if not re.fullmatch(r'md_wla-native-[a-zA-Z0-9-]+', directory.name):
            parser.error('candidate/output must be named md_wla-native-*')
    if args.output:
        if out.exists():
            parser.error('output already exists; preserve it and select a new directory')
        manifest_bytes = (candidate / 'manifest.json').read_bytes()
        out.mkdir()
        shutil.copytree(candidate / 'g1_deploy_onnx_ref', out / 'g1_deploy_onnx_ref')
        (out / 'manifest.json').write_bytes(manifest_bytes)
        (out / 'source-candidate.json').write_text(json.dumps({
            'candidate': str(candidate), 'regenerated': False,
        }, indent=2) + '\n')
    if (out / 'deployment-transcript.log').exists():
        parser.error('build attempt already exists; use a new candidate directory')
    manifest = json.loads((out / 'manifest.json').read_text())
    files = {}
    for name in manifest.get('patched_files', []):
        raw = (out / 'g1_deploy_onnx_ref' / name).read_bytes()
        files[name] = base64.b64encode(raw).decode()
    # Include all native helper headers from the generated tree itself.
    for path in (out / 'g1_deploy_onnx_ref/include/md_wla').glob('*.hpp'):
        name = str(path.relative_to(out / 'g1_deploy_onnx_ref'))
        files[name] = base64.b64encode(path.read_bytes()).decode()
    compile(REMOTE, 'build_remote.py', 'exec')
    payload = {'manifest': manifest, 'files': files, 'run_name': out.name}
    encoded = base64.b64encode(json.dumps(payload).encode()).decode()
    program = 'import base64,json\nPAYLOAD=json.loads(base64.b64decode(' + repr(encoded) + '))\n' + REMOTE
    (out / 'build_remote.py').write_text(REMOTE)
    (out / 'build-inputs.json').write_text(json.dumps({
        'files': sorted(files),
    }, indent=2) + '\n')
    ssh = ['ssh', '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=yes',
           '-o', 'ConnectTimeout=8', '-o', 'ConnectionAttempts=1',
           '-o', 'ServerAliveInterval=15', '-o', 'ServerAliveCountMax=2',
           '-J', args.jump, args.ssh_alias, '/usr/bin/python3 -I -B -']
    receipt = None
    with (out / 'deployment-transcript.log').open('x') as log:
        p = subprocess.Popen(ssh, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, text=True, bufsize=1)
        try:
            p.stdin.write(program)
            p.stdin.close()
        except BrokenPipeError:
            # Preserve SSH diagnostics and a failed result instead of losing
            # the actual connection error behind a Python pipe traceback.
            try:
                p.stdin.close()
            except BrokenPipeError:
                pass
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
