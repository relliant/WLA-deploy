#!/usr/bin/env python3
"""One canonical copy of the deployment entry code per target host.

Deployment targets must not accumulate per-revision code snapshots: every entry
script, tool and deployment asset lives in exactly one directory per host and is
reproduced from this repository by SHA-256. A target file whose content differs
is refused unless --replace is explicit. A single source-receipt.json in the
target directory records the repository revision and every file hash, so "which
code is running" is answerable without creating another directory.

Usage (host and root are always explicit; nothing is inferred):

    src/md_wla_deploy_kit/sync_deployment.py --host thor --target-root /deployment/root --check
    src/md_wla_deploy_kit/sync_deployment.py --host thor --target-root /deployment/root
    src/md_wla_deploy_kit/sync_deployment.py --host robot --target-root /robot/root --jump mondo-thor

Only <target-root>/tools/ is written. This tool never creates an experiment
directory, never installs or touches a systemd unit, never starts or stops a
service, and never deletes a target file. --check writes nothing at all.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
from pathlib import Path
import shlex
import subprocess
import sys

REPO = Path(__file__).resolve().parents[2]
MANIFEST_DIR = REPO / 'deploy' / 'manifests'
SCHEMA = 'md_wla.deployment.sync_receipt.v1'
DIRECTORY = 'tools'


def _manifest(host):
    manifest_host = 'g1' if host == 'robot' else host
    path = MANIFEST_DIR / (manifest_host + '.json')
    data = json.loads(path.read_text())
    if data.get('schema') != 'md_wla.deployment.manifest.v1':
        raise SystemExit('unsupported deployment manifest: ' + str(path))
    if data.get('output_directory') != DIRECTORY or not isinstance(data.get('entries'), list):
        raise SystemExit('invalid deployment manifest: ' + str(path))
    return data


def _destinations(host, role=None):
    return tuple(entry['destination'] for entry in _manifest(host)['entries']
                 if role is None or entry['role'] == role)


# Compatibility constants remain derived views; the JSON manifests are authoritative.
THOR_FILES = _destinations('thor')
ROBOT_FILES = _destinations('robot')
SHARED_FILES = tuple(sorted(set(THOR_FILES) & set(ROBOT_FILES)))
SERVICE_TEMPLATES = _destinations('robot', 'service-template')
ASSETS = {'thor': _destinations('thor', 'runtime-data'), 'robot': ()}
LOCAL_DIR = REPO / 'entrypoints' / 'thor'  # deprecated compatibility view


# The remote half runs on the target with the same interpreter contract as the
# entries themselves: no imports beyond the standard library, no writes outside
# the tools directory, no deletion, and an explicit refusal instead of a guess.
REMOTE_PROGRAM = r'''
import base64, datetime, hashlib, json, os, pathlib, sys

payload = json.load(sys.stdin)
tools = pathlib.Path(payload['tools'])
# The deployment root and tools directory themselves are security boundaries.
# Refuse an existing symlink at either level before reading target state or writing.
for boundary in (tools.parent, tools):
    if boundary.is_symlink():
        raise SystemExit('refusing symlinked deployment boundary: ' + str(boundary))
    if boundary.exists() and not boundary.is_dir():
        raise SystemExit('refusing non-directory deployment boundary: ' + str(boundary))
mode = 0o644
replace_files = set(payload.get('replace_files') or ())
report = {'tools': str(tools), 'check': payload['check'], 'replace': payload['replace'],
          'replace_files': sorted(replace_files),
          'files': {}, 'refused': [], 'receipt': None}
if tools.name != 'tools':
    raise SystemExit('target directory must be named tools')
state = {}
for name, entry in payload['files'].items():
    relative = pathlib.PurePosixPath(name)
    if (not name or relative.is_absolute() or '..' in relative.parts or '.' in relative.parts
            or any(part.startswith('.') for part in relative.parts)):
        raise SystemExit('unsafe filename: ' + name)
    raw = base64.b64decode(entry['data'], validate=True)
    if hashlib.sha256(raw).hexdigest() != entry['sha256']:
        raise SystemExit('payload hash mismatch: ' + name)
    target = tools.joinpath(*relative.parts)
    if target.is_symlink():
        raise SystemExit('refusing symlinked target: ' + name)
    if target.exists():
        current = hashlib.sha256(target.read_bytes()).hexdigest()
        state[name] = 'match' if current == entry['sha256'] else 'differs'
    else:
        state[name] = 'missing'
        current = None
    report['files'][name] = {'state': state[name], 'expected_sha256': entry['sha256'],
                             'observed_sha256': current}
    # A blanket --replace is the operator saying "every divergence is mine". The
    # narrower grant is per file, so a proven-superset update does not have to
    # overwrite unrelated host copies that came from a deployment patch.
    if state[name] == 'differs' and not payload['replace'] and name not in replace_files:
        report['refused'].append(name)
if payload['check']:
    report['changed'] = sorted(n for n, s in state.items() if s != 'match')
    print(json.dumps(report, indent=2))
    raise SystemExit(1 if report['changed'] else 0)
# Preflight the complete generation before the first write. A refused divergence,
# symlinked ancestor, or stale temporary must leave both files and receipt untouched.
for name, entry in payload['files'].items():
    if state[name] == 'match':
        continue
    target = tools.joinpath(*pathlib.PurePosixPath(name).parts)
    current = tools
    for part in pathlib.PurePosixPath(name).parts[:-1]:
        current = current / part
        if current.is_symlink():
            raise SystemExit('refusing symlinked target ancestor: ' + name)
        if current.exists() and not current.is_dir():
            raise SystemExit('refusing non-directory target ancestor: ' + name)
    temporary = target.with_name('.' + target.name + '.sync-tmp')
    if temporary.exists() or temporary.is_symlink():
        raise SystemExit('stale temporary file: ' + temporary.name)
receipt_path = tools / 'source-receipt.json'
receipt_temporary = tools / '.source-receipt.json.sync-tmp'
if receipt_path.is_symlink():
    raise SystemExit('refusing symlinked receipt')
if receipt_temporary.exists() or receipt_temporary.is_symlink():
    raise SystemExit('stale receipt temporary')
if report['refused']:
    report['receipt'] = None
    print(json.dumps(report, indent=2))
    raise SystemExit(1)
tools.mkdir(mode=0o755, exist_ok=True)
for name, entry in payload['files'].items():
    if state[name] == 'match':
        continue
    raw = base64.b64decode(entry['data'], validate=True)
    target = tools.joinpath(*pathlib.PurePosixPath(name).parts)
    target.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
    temporary = target.with_name('.' + target.name + '.sync-tmp')
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, 'O_NOFOLLOW'):
        flags |= os.O_NOFOLLOW
    descriptor = os.open(temporary, flags, mode)
    with os.fdopen(descriptor, 'wb') as stream:
        stream.write(raw)
    os.replace(temporary, target)
    observed = hashlib.sha256(target.read_bytes()).hexdigest()
    if observed != entry['sha256']:
        raise SystemExit('write verification failed: ' + name)
    report['files'][name]['state'] = 'written'
receipt = dict(payload['receipt'])
receipt['created_at'] = datetime.datetime.now(datetime.timezone.utc).isoformat()
receipt['remote_output'] = str(tools)
receipt_bytes = (json.dumps(receipt, indent=2, sort_keys=True) + '\n').encode()
flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
if hasattr(os, 'O_NOFOLLOW'):
    flags |= os.O_NOFOLLOW
descriptor = os.open(receipt_temporary, flags, mode)
with os.fdopen(descriptor, 'wb') as stream:
    stream.write(receipt_bytes)
os.replace(receipt_temporary, receipt_path)
report['receipt'] = {'path': str(receipt_path), 'sha256': hashlib.sha256(receipt_path.read_bytes()).hexdigest()}
print(json.dumps(report, indent=2))
'''


def git_revision(paths):
    def run(*argv):
        result = subprocess.run(('git', '-C', str(REPO)) + argv, capture_output=True, text=True)
        return result.stdout.strip() if result.returncode == 0 else None
    commit = run('rev-parse', 'HEAD')
    dirty = run('status', '--porcelain', '--', *paths)
    return commit, bool(dirty)


def local_files(host):
    sources = {}
    for entry in _manifest(host)['entries']:
        source = Path(entry['source'])
        if source.is_absolute() or '..' in source.parts:
            raise SystemExit('unsafe manifest source: ' + str(source))
        destination = entry['destination']
        relative = Path(destination)
        if relative.is_absolute() or '..' in relative.parts or destination in sources:
            raise SystemExit('unsafe or duplicate manifest destination: ' + destination)
        sources[destination] = REPO / source
    missing = sorted(str(path) for path in sources.values() if not path.is_file())
    if missing:
        raise SystemExit('missing local source: ' + ', '.join(missing))
    return sources


def build_sources(host):
    sources = local_files(host)
    raw = {}
    for name, path in sources.items():
        data = path.read_bytes()
        raw[name] = {'data': base64.b64encode(data).decode(), 'sha256': hashlib.sha256(data).hexdigest()}
    manifest_path = MANIFEST_DIR / (('g1' if host == 'robot' else host) + '.json')
    manifest_data = manifest_path.read_bytes()
    tracked_paths = [str(p.relative_to(REPO)) for p in sources.values()]
    tracked_paths.append(str(manifest_path.relative_to(REPO)))
    commit, dirty = git_revision(tracked_paths)
    receipt = {'schema': SCHEMA, 'host': host, 'repository': str(REPO), 'git_commit': commit,
               'synced_paths_dirty': dirty, 'directory': DIRECTORY,
               'manifest': str(manifest_path.relative_to(REPO)),
               'manifest_sha256': hashlib.sha256(manifest_data).hexdigest(),
               'files': {name: entry['sha256'] for name, entry in sorted(raw.items())}}
    return raw, receipt


def ssh_command(args):
    command = ['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10',
               '-o', 'ServerAliveInterval=15', '-o', 'ServerAliveCountMax=8',
               '-o', 'StrictHostKeyChecking=yes']
    if args.ssh_config:
        command += ['-F', args.ssh_config]
    if args.identity:
        command += ['-i', args.identity]
    if args.known_hosts:
        command += ['-o', 'UserKnownHostsFile=' + args.known_hosts]
    if args.jump:
        command += ['-J', args.jump]
    if args.host == 'thor':
        command += [args.ssh_alias or 'mondo-thor']
    else:
        command += [args.ssh_alias or 'unitree@192.168.103.74']
    return command


def remote_command():
    """Quote the program for the remote login shell; the program is never re-parsed.

    SSH joins its arguments and hands the result to the remote shell, so the
    program is transferred as one base64 argument and decoded by a fixed
    bootstrap instead of being embedded in a command line.
    """
    program = base64.b64encode(REMOTE_PROGRAM.encode()).decode()
    bootstrap = 'import base64,sys;exec(base64.b64decode(sys.argv[1]).decode())'
    return f'/usr/bin/python3 -I -B -c {shlex.quote(bootstrap)} {shlex.quote(program)}'


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--host', choices=('thor', 'robot'), required=True)
    parser.add_argument('--target-root',
                        help='absolute deployment root; only <root>/tools is written')
    parser.add_argument('--list', action='store_true',
                        help='list manifest-selected local sources; no SSH or writes')
    parser.add_argument('--export', type=Path, metavar='NEW_DIRECTORY',
                        help='build and verify a portable offline code package; refuses overwrite')
    parser.add_argument('--check', action='store_true',
                        help='report per-file state and write nothing; exit 1 on any difference')
    parser.add_argument('--replace', action='store_true',
                        help='overwrite target files whose content differs (otherwise refused)')
    parser.add_argument('--replace-file', action='append', default=[], metavar='NAME',
                        help='overwrite only this differing target file (repeatable); '
                             'use after diffing the host copy and proving it is a subset')
    parser.add_argument('--dry-run', action='store_true', help='print the payload summary only')
    parser.add_argument('--jump', help='SSH jump host; explicit, never inferred')
    parser.add_argument('--ssh-alias', help='SSH destination alias or user@host')
    parser.add_argument('--ssh-config')
    parser.add_argument('--identity')
    parser.add_argument('--known-hosts')
    parser.add_argument('--timeout', type=float, default=180.0)
    args = parser.parse_args(argv)

    sources, receipt = build_sources(args.host)
    if args.list:
        print(json.dumps({'host': args.host, 'manifest': receipt['manifest'],
                          'manifest_sha256': receipt['manifest_sha256'],
                          'files': {name: str(path.relative_to(REPO))
                                    for name, path in sorted(local_files(args.host).items())}}, indent=2))
        return 0
    if args.export is not None:
        from md_wla_deploy_kit import portable_deployment
        output = args.export.resolve()
        if output.exists() or output.is_symlink():
            raise SystemExit('--export must name a new directory')
        spec_path = output.with_name('.' + output.name + '.spec.json')
        if spec_path.exists() or spec_path.is_symlink():
            raise SystemExit('stale export spec: ' + str(spec_path))
        entries = [{'source': str(path.resolve()), 'destination': DIRECTORY + '/' + name}
                   for name, path in sorted(local_files(args.host).items())]
        spec = {'name': 'md-wla-' + args.host + '-code',
                'platform': {'role': args.host, 'code_only': True},
                'entries': entries, 'components': [],
                'requirements': {'scope': 'code delivery candidate, not a complete recovery package'},
                'site_config': {}}
        spec_path.write_text(json.dumps(spec, indent=2, sort_keys=True) + '\n')
        try:
            portable_deployment.build(spec_path, output)
            result = portable_deployment.verify(output)
        finally:
            spec_path.unlink(missing_ok=True)
        print(json.dumps({'host': args.host, 'package': str(output),
                          'manifest_sha256': receipt['manifest_sha256'],
                          'portable_manifest': result}, indent=2, default=str))
        return 0
    if not args.target_root:
        raise SystemExit('--target-root is required unless --list or --export is used')
    root = Path(args.target_root)
    if not root.is_absolute() or '..' in root.parts:
        raise SystemExit('--target-root must be an absolute path without traversal')
    payload = {'tools': str(root / DIRECTORY), 'files': sources, 'check': args.check,
               'replace': args.replace, 'receipt': receipt,
               'replace_files': list(args.replace_file)}
    if args.dry_run:
        print(json.dumps({'host': args.host, 'tools': payload['tools'],
                          'files': sorted(sources), 'git_commit': receipt['git_commit'],
                          'synced_paths_dirty': receipt['synced_paths_dirty']}, indent=2))
        return 0
    command = ssh_command(args) + [remote_command()]
    result = subprocess.run(command, input=json.dumps(payload).encode(),
                            capture_output=True, timeout=args.timeout)
    sys.stderr.write(result.stderr.decode(errors='replace'))
    if result.stdout:
        report = json.loads(result.stdout.decode())
        print(json.dumps(report, indent=2))
        if result.returncode == 0 and report.get('refused'):
            return 1
    return result.returncode


if __name__ == '__main__':
    raise SystemExit(main())
