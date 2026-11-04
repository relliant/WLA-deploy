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
LOCAL_DIR = REPO / 'scripts'
ASSET_DIR = REPO / 'deploy'
SCHEMA = 'md_wla.deployment.sync_receipt.v1'
DIRECTORY = 'tools'

# Standard-library modules shared by both hosts: address validation and site settings.
SHARED_FILES = ('md_wla_addresses.py', 'md_wla_site.py')

# Entry scripts for the Thor model/bridge hosts. Order is significant only for
# reading the receipt; every file is verified independently.
THOR_FILES = (
    'run_entry.py',
    'md_wla_thor_live.sh',
    'md_wla_addresses.py',
    'md_wla_site.py',
    'md_wla_thor_start.py',
    'md_wla_body_control.py',
    'md_wla_continuous_control.py',
    'md_wla_stream_runtime.py',
    'md_wla_revo2_live.py',
    'md_wla_observations.py',
    'md_wla_brainco_confirmed_mapping.py',
    'md_wla_clock_probe.py',
    'md_wla_live_control.py',
    'md_wla_plan_bridge.py',
    'md_wla_thor_ops.py',
    'md_wla_passive_sensors_r1.py',
    'build_revo2_recorded_request.py',
    'launch_thor_model_service.py',
    # Referenced by md_wla-thor.service.example's ExecStart. It was missing from
    # this list, so the template shipped but the launcher it points at never did.
    'launch_md_wla_thor_service.py',
    # Optional read-only monitoring page. Only the module ships here: its static
    # files and the generated assets/viewer payload are copied by hand, because
    # this tool deliberately transfers flat .py files only.
    'md_wla_viewer.py',
    'md_wla_viewer_telemetry.py',
    'md_wla_viewer_recorded.py',
    # Dataset replay: validated dataset plan loader and the replay runtime that
    # publishes recorded or model-predicted actions through the same v4 wire.
    'md_wla_dataset_source.py',
    'md_wla_dataset_replay.py',
    # Runs on the data host as well, but Thor has the training package installed
    # so a single copied episode can be prepared there without another round trip.
    'prepare_revo2_replay.py',
    'thor_model_service.py',
    'md_wla_revo2_compat.py',
    'md_wla_revo2_prompt.py',
    'md_wla_canonical_diagnostics.py',
    'wla_model_selection.py',
    # Optional current live branch selected by md_wla_thor_start.py and explicitly
    # admitted by run_entry.py. Keep its dirty/untracked bytes in the same receipt.
    'gr00t_official_client.py',
)
ROBOT_FILES = ('md_wla_addresses.py', 'md_wla_site.py', 'md_wla_controller.py', 'md_wla_robot_start.py', 'md_wla_robot_session.py',
               'stop_native.py', 'revo2_physical_agent_launcher.py', 'md_wla_robot_mode.py',
               'md_wla_local_stand.py', 'md_wla_thor_follow.py',
               'md_wla_hand_source.py', 'md_wla_hand_health.py')
# Templates are copied as inert tools assets, never installed into systemd here.
SERVICE_TEMPLATES = ('revo2-physical-agent.service', 'revo2-physical-agent.user.service')
# Deployment assets are data, not code, but they are still exactly one copy per
# host and are verified the same way.
ASSETS = {'thor': ('md_wla_brainco_hand_mapping.json',), 'robot': ()}


# The remote half runs on the target with the same interpreter contract as the
# entries themselves: no imports beyond the standard library, no writes outside
# the tools directory, no deletion, and an explicit refusal instead of a guess.
REMOTE_PROGRAM = r'''
import base64, datetime, hashlib, json, os, pathlib, sys

payload = json.load(sys.stdin)
tools = pathlib.Path(payload['tools'])
mode = 0o644
replace_files = set(payload.get('replace_files') or ())
report = {'tools': str(tools), 'check': payload['check'], 'replace': payload['replace'],
          'replace_files': sorted(replace_files),
          'files': {}, 'refused': [], 'receipt': None}
if tools.name != 'tools':
    raise SystemExit('target directory must be named tools')
state = {}
for name, entry in payload['files'].items():
    if pathlib.Path(name).name != name or name.startswith('.'):
        raise SystemExit('unsafe filename: ' + name)
    raw = base64.b64decode(entry['data'], validate=True)
    if hashlib.sha256(raw).hexdigest() != entry['sha256']:
        raise SystemExit('payload hash mismatch: ' + name)
    target = tools / name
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
if not report['refused']:
    tools.mkdir(mode=0o755, exist_ok=True)
for name, entry in payload['files'].items():
    if report['refused'] and name in report['refused']:
        continue
    if state[name] == 'match':
        continue
    raw = base64.b64decode(entry['data'], validate=True)
    temporary = tools / ('.' + name + '.sync-tmp')
    if temporary.exists() or temporary.is_symlink():
        raise SystemExit('stale temporary file: ' + temporary.name)
    temporary.write_bytes(raw)
    os.chmod(temporary, mode)
    os.replace(temporary, tools / name)
    observed = hashlib.sha256((tools / name).read_bytes()).hexdigest()
    if observed != entry['sha256']:
        raise SystemExit('write verification failed: ' + name)
    report['files'][name]['state'] = 'written'
if report['refused']:
    report['receipt'] = None
    print(json.dumps(report, indent=2))
    raise SystemExit(1)
receipt = dict(payload['receipt'])
receipt['created_at'] = datetime.datetime.now(datetime.timezone.utc).isoformat()
receipt['remote_output'] = str(tools)
receipt_path = tools / 'source-receipt.json'
temporary = tools / '.source-receipt.json.sync-tmp'
temporary.write_text(json.dumps(receipt, indent=2, sort_keys=True) + '\n')
os.chmod(temporary, mode)
os.replace(temporary, receipt_path)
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
    names = tuple(THOR_FILES if host == 'thor' else ROBOT_FILES)
    sources = {name: LOCAL_DIR / name for name in names}
    sources.update({name: ASSET_DIR / name for name in ASSETS[host]})
    if host == 'robot':
        sources.update({name: Path(__file__).parent / name for name in SERVICE_TEMPLATES})
    missing = sorted(str(p) for p in sources.values() if not p.is_file())
    if missing:
        raise SystemExit('missing local source: ' + ', '.join(missing))
    return sources


def build_sources(host):
    sources = local_files(host)
    raw = {}
    for name, path in sources.items():
        data = path.read_bytes()
        raw[name] = {'data': base64.b64encode(data).decode(), 'sha256': hashlib.sha256(data).hexdigest()}
    commit, dirty = git_revision([str(p.relative_to(REPO)) for p in sources.values()])
    receipt = {'schema': SCHEMA, 'host': host, 'repository': str(REPO), 'git_commit': commit,
               'synced_paths_dirty': dirty, 'directory': DIRECTORY,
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
    parser.add_argument('--target-root', required=True,
                        help='absolute deployment root; only <root>/tools is written')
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

    root = Path(args.target_root)
    if not root.is_absolute() or '..' in root.parts:
        raise SystemExit('--target-root must be an absolute path without traversal')
    sources, receipt = build_sources(args.host)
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
