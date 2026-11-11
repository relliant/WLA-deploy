#!/usr/bin/env python3
"""One command: a training checkpoint path becomes the model Thor is serving.

The model layer (L4 in docs/md_wla_deployment_chain.md) used to be delivered by
hand. This tool runs the whole chain from the workstation:

    NAS checkpoint --> h100 export --> OSS (internal upload) --> Thor pull
    --> releases/<release>/ --> verify --> receipt with the start command

The model service itself is a foreground process the operator starts by hand; see
``service_commands``. This tool only delivers and verifies the release.

Every stage is a separate program on the host that must do the work:

* ``relay_h100_uploader.py`` runs on the VPC host, which reads the checkpoint
  from its own CPFS mount and uploads over the internal OSS endpoint.
* ``relay_thor_puller.py`` runs on Thor with the standard library only, because
  Thor has no OSS SDK and must use the public endpoint.

By default the exporter uses the existing H100 checkout without replacing it;
its actual Git HEAD and ``src/``/``configs/`` dirty state are recorded. The
explicit ``--sync-source`` option destructively replaces those two remote trees
with the local copies and verifies their SHA-256 manifests. ``--adapter-source``
is an assertion that must match the selected checkout or cached bundle.

Example (paths are always explicit and shell placeholders must be replaced)::

    .venv-md-wla-dev/bin/python -I -B src/md_wla_deploy_kit/relay_model_to_thor.py \
      --checkpoint /absolute/checkpoint/path \
      --release-name my-release \
      --thor-root /home/nvidia/lsy/mondo-wla-deploy

Nothing is written into this repository: reports go to Thor
``experiments/relay-<stamp>/`` and the h100 work directory is removed after a
successful run unless ``--keep-work`` is given.
"""
from __future__ import annotations

import argparse
import base64
import datetime
import hashlib
import json
import os
from pathlib import Path
import posixpath
import re
import shlex
import subprocess
import sys
import time

REPO = Path(__file__).resolve().parents[2]
PULLER = Path(__file__).with_name('relay_thor_puller.py')
UPLOADER = Path(__file__).with_name('relay_h100_uploader.py')
# The export step reuses the reviewed wrapper instead of calling md_wla's CLI
# directly: it owns the dirty-source approval and prints the bundle report.
EXPORT_TOOL = Path(__file__).with_name('export_thor_revo2_bundle.py')
EXPORT_TOOL_COMPANION = REPO / 'src' / 'md_wla_thor' / 'wla' / 'md_wla_revo2_compat.py'

DEFAULT_THOR_HOST = 'mondo-thor'
DEFAULT_H100_HOST = 'mondo-aliyun-h100'
DEFAULT_LOCAL_TRAINING_REPO = '/home/sia_luo/Project/mondo_wla'
DEFAULT_TRAINING_SOURCE = '/data/nas_ray/home/sia.luo/mondo_wla'
DEFAULT_EXPORT_PYTHON = '/data/nas_ray/home/sia.luo/mondo_wla/.venv-export/bin/python'
DEFAULT_WORK_ROOT = '/root/md_wla_relay'
DEFAULT_OSS_AUTH = '/data/nas_ray/home/sia.luo/.oss-genrobot/auth.json'
DEFAULT_OSS_BUCKET = 'md-ai-kit-train-sh'
DEFAULT_OSS_PREFIX = 'models/thor_relay'
DEFAULT_INTERNAL_ENDPOINT = 'https://oss-cn-shanghai-internal.aliyuncs.com'
DEFAULT_PUBLIC_ENDPOINT = 'https://oss-cn-shanghai.aliyuncs.com'

THOR_PYTHON = '.venv-md_wla-thor/bin/python'
THOR_ENTRYPOINTS = {
    'launcher': 'entrypoints/thor/launch_thor_model_service.py',
    'ops': 'entrypoints/thor/md_wla_thor_ops.py',
    'service': 'entrypoints/thor/thor_model_service.py',
}
RECORDED_REQUEST = 'assets/inputs/recorded-request.json'
RECEIPT_SCHEMA = 'wla.deploy.relay_receipt.v1'
SYNC_TREES = ('src', 'configs')

# The bundle is smaller than the distributed checkpoint; 0.90 keeps the early
# estimate on the low side so it never refuses work the exact check would allow.
ESTIMATE_FACTOR = 0.90

SSH_OPTIONS = ('-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10',
               '-o', 'ServerAliveInterval=15', '-o', 'ServerAliveCountMax=8',
               '-o', 'StrictHostKeyChecking=yes')
TRANSIENT_SSH_STATUS = 255

BOOTSTRAP = 'import base64,sys;exec(base64.b64decode(sys.argv[1]).decode())'

RELEASE_NAME_PATTERN = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,80}')


class RelayError(RuntimeError):
    """A stage refused; the message is meant for the operator verbatim."""

    def __init__(self, stage_name, message, details=None):
        super().__init__(message)
        self.stage = stage_name
        self.details = details


def announce(message):
    print('[relay] ' + message, file=sys.stderr, flush=True)


# ---------------------------------------------------------------- pure helpers

def validate_release_name(name):
    if not isinstance(name, str) or not RELEASE_NAME_PATTERN.fullmatch(name) or '..' in name:
        raise RelayError('release-name', 'release name must match [A-Za-z0-9][A-Za-z0-9._-]*: '
                                       + repr(name))
    return name


def derive_release_name(checkpoint, override=None):
    """``<run>/checkpoints/step-540`` becomes ``md_wla-revo2-<run>-step540``."""
    if override is not None:
        return validate_release_name(override)
    path = Path(posixpath.normpath(str(checkpoint).rstrip('/')))
    step = path.name
    run = path.parent.parent.name if path.parent.name == 'checkpoints' else path.parent.name
    if step.startswith('step-'):
        candidate = 'md_wla-revo2-%s-step%s' % (run, step[len('step-'):])
    else:
        candidate = 'md_wla-revo2-%s-%s' % (run, step)
    candidate = re.sub(r'[^A-Za-z0-9._-]+', '-', candidate).strip('-')
    return validate_release_name(candidate)


def thor_environment(args, *, waiver=None):
    values = [('MD_WLA_SOURCE_ROOT', args.thor_root), ('MD_WLA_ROOT', args.thor_root)]
    if waiver:
        values.append(('MD_WLA_ALLOW_MISSING_REVO2_EPISODES', waiver))
    if args.allow_dirty_training_source:
        values.append(('MD_WLA_ALLOW_DIRTY_REVO2_SOURCE',
                       args.allow_dirty_training_source))
    return ' '.join('%s=%s' % (name, shlex.quote(value)) for name, value in values) + ' '


def service_commands(args, release, waiver=None, bundle_schema='g1.revo2.bundle.v2'):
    """The exact shell lines that serve this release as a foreground process.

    The model service is started by hand in its own terminal, not by systemd: the
    log stays visible, Ctrl+C stops it, and nothing comes back on its own after a
    reboot. The two identity-scoped approvals travel as environment prefixes in
    that command, so a waiver cannot silently outlive the model that needed it.
    """
    root = args.thor_root.rstrip('/')
    bundle = posixpath.join(root, 'releases', release, 'bundle')
    if bundle_schema == 'g1.revo2.bundle.v2':
        if args.model_path:
            raise RelayError('service', 'Revo2 v2 is self-contained and rejects --model-path')
        model_path = None
        construction_mode = 'bundle'
    else:
        if not args.model_path:
            raise RelayError('service', 'legacy bundle requires an explicit --model-path; no shared default exists')
        model_path = args.model_path
        construction_mode = 'legacy_external'
    python = posixpath.join(root, THOR_PYTHON)
    environment = thor_environment(args, waiver=waiver)
    start = ' '.join([
        'cd', shlex.quote(root), '&&',
        environment + ' '.join([
            shlex.quote(python), '-I', '-B',
            shlex.quote(posixpath.join(root, THOR_ENTRYPOINTS['launcher'])),
            '--root', shlex.quote(root),
            '--bundle', shlex.quote(bundle),
            *([] if model_path is None else ['--model-path', shlex.quote(model_path)]),
            '--python', shlex.quote(python)])])
    stop = ' '.join([
        'cd', shlex.quote(root), '&&',
        environment + ' '.join([shlex.quote(python), '-I', '-B',
                  shlex.quote(posixpath.join(root, THOR_ENTRYPOINTS['ops'])), 'stop',
                  '--root', shlex.quote(root),
                  '--bundle', shlex.quote(bundle),
                  '--output', shlex.quote(posixpath.join(root, 'experiments',
                                                         'operations'))])])
    result = {'start': start, 'stop': stop, 'bundle': bundle,
              'construction_mode': construction_mode, 'foreground': True,
              'note': 'foreground process in its own terminal; Ctrl+C stops it; '
                      'the model service is not started on boot'}
    if model_path is not None:
        result['model_path'] = model_path
    return result


def estimate_bundle_bytes(checkpoint_bytes):
    return max(1, int(checkpoint_bytes * ESTIMATE_FACTOR))


def episode_waiver(normalization):
    """Return the waiver hash a bundle needs, or None when it carries episodes."""
    if not isinstance(normalization, dict):
        raise RelayError('bundle', 'normalization.json must be a JSON object')
    if 'train_source_episode_ids' in normalization:
        return None
    statistics_hash = normalization.get('statistics_hash')
    if not isinstance(statistics_hash, str) or len(statistics_hash) != 64:
        raise RelayError('bundle', 'normalization.json has no usable statistics_hash')
    return statistics_hash


# ------------------------------------------------------------------ ssh driving

def ssh_command(host, command):
    return ['ssh', *SSH_OPTIONS, host, command]


def approval_environment(args):
    """Legacy identity environment retained for older Thor selector installations."""
    if not args.allow_dirty_training_source:
        return ''
    return 'MD_WLA_ALLOW_DIRTY_REVO2_SOURCE=%s ' % shlex.quote(
        args.allow_dirty_training_source)


def retry_delay(attempt):
    """Back off for a whole feilian/tailscale hiccup, not just a blip."""
    return min(5 * 2 ** (attempt - 1), 60)


def ssh_run(host, command, payload=None, timeout=600.0, attempts=5):
    """Run one remote command, retrying only transport failures.

    stderr is inherited so long transfers stream progress to the operator's
    terminal; remote programs answer on stdout with one JSON object.
    """
    for attempt in range(1, attempts + 1):
        try:
            completed = subprocess.run(ssh_command(host, command), input=payload,
                                       stdout=subprocess.PIPE, timeout=timeout)
        except subprocess.TimeoutExpired:
            if attempt == attempts:
                raise RelayError('ssh', 'remote command timed out after %.0fs: %s'
                                 % (timeout, command[:120]))
            time.sleep(retry_delay(attempt))
            continue
        if completed.returncode != TRANSIENT_SSH_STATUS or attempt == attempts:
            return completed
        announce('ssh transport failure, retry %d/%d' % (attempt, attempts))
        time.sleep(retry_delay(attempt))
    raise RelayError('ssh', 'unreachable host')


def remote_python_command(python, source, arguments=()):
    encoded = base64.b64encode(source.encode('utf-8')).decode('ascii')
    pieces = [shlex.quote(python), '-I', '-B', '-c', shlex.quote(BOOTSTRAP), shlex.quote(encoded)]
    pieces.extend(shlex.quote(str(argument)) for argument in arguments)
    return ' '.join(pieces)


def parse_report(completed, stage_name):
    stdout = completed.stdout.decode('utf-8', 'replace').strip()
    if not stdout:
        raise RelayError(stage_name, 'remote program produced no report (exit %d)'
                         % completed.returncode)
    try:
        report = json.loads(stdout)
    except json.JSONDecodeError:
        raise RelayError(stage_name, 'remote program did not answer with JSON: '
                         + stdout[-400:])
    if not isinstance(report, dict):
        raise RelayError(stage_name, 'remote report must be a JSON object')
    return report


def run_driver(stage_name, host, python, source, request=None, arguments=(),
               timeout=600.0, attempts=5, environment=''):
    payload = None if request is None else json.dumps(request).encode('utf-8')
    completed = ssh_run(host, environment + remote_python_command(python, source, arguments),
                        payload=payload, timeout=timeout, attempts=attempts)
    report = parse_report(completed, stage_name)
    if completed.returncode != 0 or report.get('ok') is not True:
        raise RelayError(stage_name, report.get('error') or report.get('refusal')
                         or 'remote program failed', details=report)
    return report


def run_shipped_program(stage_name, host, python, program_path, request,
                        timeout=600.0, attempts=1):
    return run_driver(stage_name, host, python, program_path.read_text(encoding='utf-8'),
                      request=request, timeout=timeout, attempts=attempts)


# --------------------------------------------------------------- source layers

def git_state(repo_path, trees=SYNC_TREES):
    def run(*arguments):
        completed = subprocess.run(['git', '-C', str(repo_path), *arguments],
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        if completed.returncode != 0:
            raise RelayError('source-sync', 'git %s failed in %s: %s'
                             % (' '.join(arguments), repo_path, completed.stderr.strip()))
        return completed.stdout

    commit = run('rev-parse', 'HEAD').strip()
    if not re.fullmatch(r'[0-9a-f]{40}', commit):
        raise RelayError('source-sync', 'unexpected git revision: ' + repr(commit))
    dirty = bool(run('status', '--porcelain', '--', *trees).strip())
    return {'commit': commit, 'dirty': dirty}


def tree_manifest(root, trees=SYNC_TREES):
    """Map every file under the given trees to its SHA-256, keyed by posix path."""
    root = Path(root)
    manifest = {}
    for tree in trees:
        base = root / tree
        if not base.is_dir():
            raise RelayError('source-sync', 'local tree is missing: ' + str(base))
        for item in sorted(base.rglob('*')):
            if not item.is_file():
                continue
            digest = hashlib.sha256()
            with open(item, 'rb') as stream:
                for block in iter(lambda: stream.read(8 * 1024 * 1024), b''):
                    digest.update(block)
            manifest[item.relative_to(root).as_posix()] = digest.hexdigest()
    return manifest


def tree_differences(local_manifest, remote_manifest):
    """Report missing, extra and differing files between two tree manifests."""
    local_names = set(local_manifest)
    remote_names = set(remote_manifest)
    return {'missing': sorted(local_names - remote_names),
            'extra': sorted(remote_names - local_names),
            'differing': sorted(name for name in local_names & remote_names
                                if local_manifest[name] != remote_manifest[name])}


def stream_trees(args, attempts=4):
    """Replace the remote src/ and configs/ with the local trees over one tar stream.

    The exporting host has no rsync, so the trees are removed and re-extracted
    from a tar stream on stdin: that makes the remote copy exactly the local one
    (no stale files) with tar, ssh and nothing else.
    """
    remote_targets = ' '.join(shlex.quote(posixpath.join(args.training_source, tree))
                              for tree in SYNC_TREES)
    remote_command = 'rm -rf %s && mkdir -p %s && tar -C %s -xf -' % (
        remote_targets, shlex.quote(args.training_source), shlex.quote(args.training_source))
    last_error = None
    for attempt in range(1, attempts + 1):
        producer = subprocess.Popen(['tar', '-C', args.local_training_repo, '-cf', '-',
                                     *SYNC_TREES], stdout=subprocess.PIPE)
        consumer = subprocess.run(['ssh', *SSH_OPTIONS, args.h100_host, remote_command],
                                  stdin=producer.stdout, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE)
        producer.stdout.close()
        producer_status = producer.wait()
        if producer_status == 0 and consumer.returncode == 0:
            return
        last_error = ('tar exit %d, ssh exit %d: %s'
                      % (producer_status, consumer.returncode,
                         consumer.stderr.decode('utf-8', 'replace').strip()[:400]))
        announce('source transfer failed (attempt %d/%d): %s'
                 % (attempt, attempts, last_error))
        time.sleep(retry_delay(attempt))
    raise RelayError('source-sync', 'could not transfer the training source: ' + last_error)


def sync_training_source(args):
    """Replace the remote trees with the local ones, then prove they are identical."""
    local_manifest = tree_manifest(args.local_training_repo)
    announce('replace %s/{src,configs} on %s with %d local files'
             % (args.training_source, args.h100_host, len(local_manifest)))
    stream_trees(args)
    report = run_driver('source-verify', args.h100_host, args.export_python, SOURCE_DRIVER,
                        request={'root': args.training_source, 'trees': list(SYNC_TREES)},
                        attempts=3)
    differences = tree_differences(local_manifest, report['files'])
    if any(differences.values()):
        raise RelayError('source-sync',
                         'source trees differ between %s and %s after the transfer'
                         % (args.local_training_repo, args.h100_host),
                         details={key: value[:20] for key, value in differences.items()})
    announce('verified %d files identical on %s and %s'
             % (len(local_manifest), args.local_training_repo, args.h100_host))


# ------------------------------------------------------------------- remote bits

SOURCE_DRIVER = r'''
import hashlib, json, sys
from pathlib import Path

request = json.load(sys.stdin)
root = Path(request['root'])
manifest = {}
for tree in request['trees']:
    base = root / tree
    if not base.is_dir():
        raise SystemExit('missing tree on this host: ' + str(base))
    for item in sorted(base.rglob('*')):
        if not item.is_file():
            continue
        digest = hashlib.sha256()
        with open(item, 'rb') as stream:
            while True:
                block = stream.read(8 * 1024 * 1024)
                if not block:
                    break
                digest.update(block)
        manifest[item.relative_to(root).as_posix()] = digest.hexdigest()
print(json.dumps({'ok': True, 'files': manifest, 'count': len(manifest)}))
'''

CHECKPOINT_DRIVER = r'''
import json, os, sys
from pathlib import Path

request = json.load(sys.stdin)
root = Path(request['checkpoint'])
if not root.is_absolute():
    raise SystemExit('checkpoint must be an absolute path')
if not root.is_dir():
    raise SystemExit('checkpoint directory not found: ' + str(root))
config_path = root / 'assets' / 'resolved_config.json'
if not config_path.is_file():
    raise SystemExit('checkpoint has no assets/resolved_config.json: ' + str(root))
config = json.loads(config_path.read_text())
revisions_path = root / 'assets' / 'revisions.json'
revisions = json.loads(revisions_path.read_text()) if revisions_path.is_file() else None
total_bytes = 0
files = 0
for base, _directories, names in os.walk(root):
    for name in names:
        try:
            total_bytes += (Path(base) / name).stat().st_size
            files += 1
        except OSError:
            pass
identity = None
if request.get('compat_dir'):
    sys.path.insert(0, request['compat_dir'])
    try:
        from md_wla_revo2_compat import SOURCE_ASSET_NAMES, revo2_source_identity
        assets = {name: json.loads((root / 'assets' / (name + '.json')).read_text())
                  for name in SOURCE_ASSET_NAMES}
        identity = revo2_source_identity(assets)
    except Exception as error:  # the identity is advisory until the exporter runs
        identity = 'unavailable: ' + type(error).__name__
print(json.dumps({'ok': True, 'checkpoint': str(root), 'files': files,
                  'bytes': total_bytes,
                  'success_marker': (root / '_SUCCESS').is_file(),
                  'model_config': config.get('model_config'),
                  'revisions': revisions,
                  'training_source_dirty': bool(revisions and revisions.get('source_dirty')),
                  'dirty_source_identity': identity}))
'''

EXPORT_DRIVER = r'''
import json, os, subprocess, sys, tempfile, time

request = json.load(sys.stdin)
environment = dict(os.environ)
environment['PYTHONPATH'] = request['python_path']
command = [request['python'], request['tool'],
           '--checkpoint', request['checkpoint'],
           '--output', request['output'],
           '--model-config', request['model_config'],
           '--backbone-config', request['backbone_config'],
           '--adapter-source', request['adapter_source']]
if request.get('adapter_dirty'):
    command.append('--adapter-dirty')
if request.get('allow_dirty_training_source'):
    command.extend(['--allow-dirty-source', request['allow_dirty_training_source']])
parent = os.path.dirname(request['output'].rstrip('/'))


def staged_bytes(directory):
    total = 0
    try:
        for name in os.listdir(directory):
            if '.partial' not in name and '.tmp' not in name:
                continue
            for base, _subdirectories, names in os.walk(os.path.join(directory, name)):
                for entry in names:
                    try:
                        total += os.path.getsize(os.path.join(base, entry))
                    except OSError:
                        pass
    except OSError:
        pass
    return total


# The exporter is silent until it finishes: it loads every shard into memory and
# then writes one 22 GB file. Poll the staging directory so a long export never
# looks like a hung process.
with tempfile.TemporaryFile() as sink:
    started = time.time()
    process = subprocess.Popen(command, env=environment, stdout=sink)
    while True:
        try:
            returncode = process.wait(timeout=30)
            break
        except subprocess.TimeoutExpired:
            print('[export] %4ds elapsed, staging %5.1f GB'
                  % (time.time() - started, staged_bytes(parent) / 1e9),
                  file=sys.stderr, flush=True)
    sink.seek(0)
    sys.stderr.write(sink.read().decode('utf-8', 'replace'))
print(json.dumps({'ok': returncode == 0, 'returncode': returncode,
                  'output': request['output'],
                  'command': command,
                  'seconds': round(time.time() - started, 1),
                  'error': None if returncode == 0 else 'exporter failed'}))
'''

BUNDLE_DRIVER = r'''
import hashlib, json, sys
from pathlib import Path

request = json.load(sys.stdin)
bundle = Path(request['bundle'])
manifest_path = bundle / 'bundle.json'
if not manifest_path.is_file():
    raise SystemExit('bundle has no bundle.json: ' + str(bundle))
manifest_bytes = manifest_path.read_bytes()
manifest = json.loads(manifest_bytes)
normalization = json.loads((bundle / 'normalization.json').read_text())
files = manifest.get('files')
if not isinstance(files, dict) or not files:
    raise SystemExit('bundle.json lists no files')

def identity(name):
    path = bundle / name
    record = files.get(name)
    if not isinstance(record, dict) or not path.is_file():
        return None
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    if record.get('bytes') != path.stat().st_size or record.get('sha256') != digest:
        raise SystemExit('bundle asset differs from manifest: ' + name)
    return {'bytes': path.stat().st_size, 'sha256': digest}

config = identity('backbone/config.json')
weights = identity('model.safetensors')
provenance = manifest.get('backbone_config_provenance')
if manifest.get('schema') == 'g1.revo2.bundle.v2':
    if config is None or provenance is None:
        raise SystemExit('v2 bundle has no embedded config provenance')
    if any(provenance.get(key) != config[key] for key in ('bytes', 'sha256')):
        raise SystemExit('v2 config provenance differs from embedded config')
print(json.dumps({'ok': True, 'bundle': str(bundle), 'schema': manifest.get('schema'),
                  'bytes': sum(record['bytes'] for record in files.values()),
                  'files': len(files), 'adapter_source': manifest.get('adapter_source'),
                  'adapter_dirty': manifest.get('adapter_dirty'),
                  'training_source': manifest.get('training_source'),
                  'manifest_sha256': hashlib.sha256(manifest_bytes).hexdigest(),
                  'weights': weights, 'backbone_config': config,
                  'backbone_config_provenance': provenance,
                  'has_episode_ids': 'train_source_episode_ids' in normalization,
                  'statistics_hash': normalization.get('statistics_hash')}))
'''

MIGRATE_DRIVER = r'''
import hashlib, json, os, subprocess, sys
from pathlib import Path

request = json.load(sys.stdin)
source, output = Path(request['source']), Path(request['output'])
receipt = Path(request['receipt'])

def sha(path):
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(8 * 1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()

def source_identity():
    manifest = json.loads((source / 'bundle.json').read_text())
    return {'manifest_sha256': sha(source / 'bundle.json'),
            'weights_sha256': sha(source / 'model.safetensors'),
            'schema': manifest.get('schema')}

expected = {'source': source_identity(),
            'backbone_config': {'path': str(Path(request['backbone_config']).resolve()),
                                'bytes': Path(request['backbone_config']).stat().st_size,
                                'sha256': sha(Path(request['backbone_config']))}}
if output.exists() or receipt.exists():
    if not output.is_dir() or not receipt.is_file():
        raise SystemExit('incomplete migration output exists; refusing to overwrite')
    recorded = json.loads(receipt.read_text())
    if recorded.get('source') != expected['source'] or recorded.get('backbone_config') != expected['backbone_config']:
        raise SystemExit('existing migration output belongs to a different source or config')
    if recorded.get('target_manifest_sha256') != sha(output / 'bundle.json'):
        raise SystemExit('existing migration output identity differs from its receipt')
    print(json.dumps({'ok': True, 'reused': True, **recorded, 'output': str(output)}))
    raise SystemExit(0)
command = [request['python'], '-m', 'md_wla.cli.migrate_revo2_bundle',
           '--source', str(source), '--output', str(output),
           '--backbone-config', request['backbone_config']]
environment = dict(os.environ)
environment['PYTHONPATH'] = request['python_path']
completed = subprocess.run(command, env=environment)
if completed.returncode:
    print(json.dumps({'ok': False, 'error': 'migration CLI failed', 'returncode': completed.returncode}))
    raise SystemExit(completed.returncode)
recorded = {**expected, 'target_manifest_sha256': sha(output / 'bundle.json'),
            'command': command}
receipt.write_text(json.dumps(recorded, indent=2, sort_keys=True) + '\n')
print(json.dumps({'ok': True, 'reused': False, **recorded, 'output': str(output)}))
'''

THOR_BUNDLE_DRIVER = r'''
import hashlib, json, sys
from pathlib import Path

request = json.load(sys.stdin)
bundle = Path(request['bundle'])
manifest_bytes = (bundle / 'bundle.json').read_bytes()
manifest = json.loads(manifest_bytes)
normalization = json.loads((bundle / 'normalization.json').read_text())
files = manifest.get('files')
if not isinstance(files, dict) or not files:
    raise SystemExit('bundle.json lists no files')
missing = [name for name in files if not (bundle / name).is_file()]
if missing:
    raise SystemExit('bundle is incomplete, missing: ' + ', '.join(missing[:5]))
print(json.dumps({'ok': True, 'bundle': str(bundle), 'schema': manifest.get('schema'),
                  'bytes': sum(record['bytes'] for record in files.values()),
                  'files': len(files),
                  'manifest_sha256': hashlib.sha256(manifest_bytes).hexdigest(),
                  'adapter_source': manifest.get('adapter_source'),
                  'adapter_dirty': manifest.get('adapter_dirty'),
                  'training_source': manifest.get('training_source'),
                  'has_episode_ids': 'train_source_episode_ids' in normalization,
                  'statistics_hash': normalization.get('statistics_hash')}))
'''

THOR_LAYOUT_DRIVER = r'''
import json, os, sys
from pathlib import Path

request = json.load(sys.stdin)
root = Path(request['root'])
required = {'root': root, 'releases': root / 'releases',
            'python': root / request['python']}
required.update({name: root / relative for name, relative in request['entrypoints'].items()})
missing = [name + '=' + str(path) for name, path in required.items()
           if not (path.is_dir() if name in ('root', 'releases') else path.is_file())]
if not missing and not os.access(required['python'], os.X_OK):
    missing.append('python-not-executable=' + str(required['python']))
if missing:
    print(json.dumps({'ok': False, 'error': 'missing Thor layout: ' + ', '.join(missing)}))
    raise SystemExit(1)
print(json.dumps({'ok': True, 'root': str(root),
                  'python': str(required['python']),
                  'entrypoints': {name: str(required[name]) for name in request['entrypoints']}}))
'''

THOR_RUNTIME_DRIVER = r'''
import json, sys
from pathlib import Path

request = json.load(sys.stdin)
root = Path(request['root']).resolve()
try:
    import md_wla_common.md_wla_site as site
    import md_wla_thor.wla.wla_model_selection as selector
    load_selection = selector.load_selection
    if not callable(load_selection):
        raise RuntimeError('selector load_selection is not callable')
    origins = {'selector': str(Path(selector.__file__).resolve()),
               'site': str(Path(site.__file__).resolve())}
    if site.SOURCE_ROOT is None or Path(site.SOURCE_ROOT).resolve() != root:
        raise RuntimeError('runtime source root is not selected Thor root: %r' % (site.SOURCE_ROOT,))
    for name, origin in origins.items():
        if not Path(origin).is_relative_to(root):
            raise RuntimeError('%s imported outside selected Thor root: %s' % (name, origin))
    expected_prefix = (root / request['venv']).resolve()
    actual_prefix = Path(sys.prefix).resolve()
    if actual_prefix != expected_prefix:
        raise RuntimeError('runtime prefix is not fixed Thor venv: %s != %s' %
                           (actual_prefix, expected_prefix))
except Exception as error:
    print(json.dumps({'ok': False, 'error': type(error).__name__ + ': ' + str(error)}))
    raise SystemExit(1)
print(json.dumps({'ok': True, 'python': str(Path(sys.executable).resolve()),
                  'python_invoked': request['python'],
                  'prefix': str(Path(sys.prefix).resolve()), 'origins': origins,
                  'load_selection': True}))
'''

REMOTE_GIT_DRIVER = r'''
import json, os, re, subprocess, sys

request = json.load(sys.stdin)
environment = dict(os.environ)
environment['GIT_OPTIONAL_LOCKS'] = '0'
def run(*arguments):
    completed = subprocess.run(['git', '-C', request['root'], *arguments],
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               text=True, env=environment)
    if completed.returncode:
        print(json.dumps({'ok': False, 'error': 'git %s failed: %s' %
                          (' '.join(arguments), completed.stderr.strip())}))
        raise SystemExit(1)
    return completed.stdout
commit = run('rev-parse', 'HEAD').strip()
if re.fullmatch(r'[0-9a-f]{40}', commit) is None:
    print(json.dumps({'ok': False, 'error': 'unexpected git revision: ' + repr(commit)}))
    raise SystemExit(1)
dirty = bool(run('status', '--porcelain', '--', *request['trees']).strip())
print(json.dumps({'ok': True, 'commit': commit, 'dirty': dirty}))
'''

SELECTION_DRIVER = r'''
import json, pathlib, sys, traceback

request = json.load(sys.stdin)
from md_wla_thor.wla.wla_model_selection import load_selection

try:
    selection = load_selection(pathlib.Path(request['bundle']))
except Exception as error:
    # Answer with JSON: a traceback on stderr leaves the caller with no report.
    print(json.dumps({'ok': False,
                      'error': type(error).__name__ + ': ' + str(error),
                      'traceback': traceback.format_exc()[-2000:]}))
    raise SystemExit(1)
record = selection.as_record()
record['schema'] = selection.manifest['schema']
record['files'] = len(selection.manifest['files'])
print(json.dumps({'ok': True, 'selection': record}))
'''

WRITE_DRIVER = r'''
import base64, hashlib, json, os, sys, uuid

request = json.load(sys.stdin)
payload = base64.b64decode(request['data'])
if hashlib.sha256(payload).hexdigest() != request['sha256']:
    raise SystemExit('payload hash mismatch')
target = request['path']
directory = os.path.dirname(target)
temporary = os.path.join(directory, '.' + os.path.basename(target) + '.relay-' + uuid.uuid4().hex)
descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, request.get('mode', 0o644))
try:
    with os.fdopen(descriptor, 'wb') as stream:
        stream.write(payload)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, target)
except BaseException:
    try:
        os.unlink(temporary)
    except OSError:
        pass
    raise
print(json.dumps({'ok': True, 'path': target, 'bytes': len(payload),
                  'sha256': request['sha256']}))
'''

REMOVE_DRIVER = r'''
import json, shutil, sys

request = json.load(sys.stdin)
target = request['path']
if not target.startswith(request['allowed_prefix'] + '/'):
    raise SystemExit('refusing to remove a path outside the work root')
shutil.rmtree(target, ignore_errors=False)
print(json.dumps({'ok': True, 'removed': target}))
'''


def remote_write(args, host, python, path, payload, mode=0o644):
    """Install one file atomically on a host, verified by SHA-256 in transit."""
    request = {'path': path, 'data': base64.b64encode(payload).decode('ascii'),
               'sha256': hashlib.sha256(payload).hexdigest(), 'mode': mode}
    return run_driver('write', host, python, WRITE_DRIVER, request=request)


def thor_write(args, path, payload, mode=0o644):
    return remote_write(args, args.thor_host, '/usr/bin/python3', path, payload, mode)


def thor_operations(args, command, bundle, extra=()):
    output = posixpath.join(args.thor_root, 'experiments', 'operations')
    arguments = [posixpath.join(args.thor_root, THOR_PYTHON), '-I', '-B',
                 posixpath.join(args.thor_root, THOR_ENTRYPOINTS['ops']), command,
                 '--root', args.thor_root, '--bundle', bundle, '--output', output, *extra]
    line = 'cd %s && %s' % (shlex.quote(args.thor_root),
                            thor_environment(args) +
                            ' '.join(shlex.quote(argument) for argument in arguments))
    completed = ssh_run(args.thor_host, line, timeout=args.operation_timeout, attempts=2)
    report = parse_report(completed, 'thor-ops-' + command)
    return report, completed.returncode


def thor_layout_preflight(args):
    """Validate the selected checkout and its isolated package runtime, read-only."""
    layout = run_driver(
        'thor-layout', args.thor_host, '/usr/bin/python3', THOR_LAYOUT_DRIVER,
        request={'root': args.thor_root, 'python': THOR_PYTHON,
                 'entrypoints': THOR_ENTRYPOINTS}, attempts=1)
    python = posixpath.join(args.thor_root, THOR_PYTHON)
    environment = thor_environment(args)
    runtime = run_driver(
        'thor-runtime', args.thor_host, python, THOR_RUNTIME_DRIVER,
        request={'root': args.thor_root, 'python': python,
                 'venv': posixpath.dirname(THOR_PYTHON)},
        environment=environment, attempts=1)
    announce('Thor runtime %s; selector %s' %
             (runtime['python'], runtime['origins']['selector']))
    return {'layout': layout, 'runtime': runtime}


def thor_preflight(args, release, expected_bytes, stage_name='thor-preflight'):
    report = run_shipped_program(stage_name, args.thor_host, '/usr/bin/python3', PULLER,
                                 {'mode': 'preflight', 'root': args.thor_root,
                                  'release': release, 'expected_bytes': expected_bytes},
                                 attempts=3)
    announce('Thor free space %d bytes, required %d bytes'
             % (report['free_bytes'], report['required_bytes']))
    return report


def bundle_manifest_exists(args, bundle_dir):
    completed = ssh_run(args.h100_host,
                        'test -f ' + shlex.quote(posixpath.join(bundle_dir, 'bundle.json')),
                        timeout=60)
    return completed.returncode == 0


def work_dir_for(args, release=None):
    release = release or derive_release_name(args.checkpoint, args.release_name)
    return posixpath.join(args.work_root.rstrip('/'), release)


def export_tool_targets(work_dir):
    """Where the reviewed export wrapper is installed on the exporting host.

    ``export_thor_revo2_bundle.py`` resolves its companion as
    ``Path(__file__).parents[2] / 'scripts'``, so the scratch copy has to keep
    the repository's two-level layout: ``<tool>/src/md_wla_deploy_kit`` plus
    ``<tool>/scripts``.
    """
    root = posixpath.join(work_dir, 'tool')
    return {'root': root,
            'tool': posixpath.join(root, 'src', 'md_wla_deploy_kit', EXPORT_TOOL.name),
            'scripts_root': posixpath.join(root, 'scripts'),
            'compat': posixpath.join(root, 'scripts', EXPORT_TOOL_COMPANION.name)}


def ship_export_tool(args, work_dir):
    """Copy the reviewed export wrapper and its companion to the exporting host."""
    missing = [str(path) for path in (EXPORT_TOOL, EXPORT_TOOL_COMPANION) if not path.is_file()]
    if missing:
        raise RelayError('export', 'missing export tool: ' + ', '.join(missing))
    targets = export_tool_targets(work_dir)
    ssh_run(args.h100_host, 'mkdir -p %s %s' % (
        shlex.quote(posixpath.dirname(targets['tool'])),
        shlex.quote(targets['scripts_root'])), timeout=60)
    remote_write(args, args.h100_host, args.export_python, targets['tool'],
                 EXPORT_TOOL.read_bytes())
    remote_write(args, args.h100_host, args.export_python, targets['compat'],
                 EXPORT_TOOL_COMPANION.read_bytes())
    announce('installed the reviewed export wrapper on %s' % args.h100_host)
    return targets


def probe_checkpoint(args, work_dir):
    report = run_driver('checkpoint', args.h100_host, args.export_python, CHECKPOINT_DRIVER,
                        request={'checkpoint': args.checkpoint,
                                 'compat_dir': export_tool_targets(work_dir)['scripts_root']})
    if not report['success_marker']:
        raise RelayError('checkpoint',
                         'checkpoint has no _SUCCESS marker; it is still being written: '
                         + args.checkpoint)
    if not report['bytes']:
        raise RelayError('checkpoint', 'checkpoint contains no files: ' + args.checkpoint)
    if report.get('training_source_dirty') and not args.allow_dirty_training_source:
        args.allow_dirty_training_source = report.get('dirty_source_identity')
        announce('checkpoint has a dirty training source; retaining source identity %s'
                 % args.allow_dirty_training_source)
    announce('checkpoint %d files, %d bytes' % (report['files'], report['bytes']))
    return report


def require_revo2_v2(report, stage='bundle'):
    if report.get('schema') != 'g1.revo2.bundle.v2':
        raise RelayError(stage, 'new exports must use g1.revo2.bundle.v2, got %r'
                         % report.get('schema'))
    return report


def probe_bundle(args, bundle_dir, *, require_v2=False):
    report = run_driver('bundle', args.h100_host, args.export_python, BUNDLE_DRIVER,
                        request={'bundle': bundle_dir})
    return require_revo2_v2(report) if require_v2 else report


def cached_bundle_dir(args, work_dir):
    return args.cached_bundle or posixpath.join(work_dir, 'bundle')


def migrated_bundle_dir(work_dir, source_report):
    return posixpath.join(work_dir, 'migrated-v2-' + source_report['manifest_sha256'][:16])


def migrate_bundle(args, work_dir, source_bundle, source_report):
    if not args.backbone_config:
        raise RelayError('migration', '--backbone-config is required to migrate a v1 cache')
    output = migrated_bundle_dir(work_dir, source_report)
    receipt = output + '.migration.json'
    request = {'python': args.export_python,
               'python_path': posixpath.join(args.training_source, 'src'),
               'source': source_bundle, 'output': output, 'receipt': receipt,
               'backbone_config': args.backbone_config}
    report = run_driver('migration', args.h100_host, args.export_python, MIGRATE_DRIVER,
                        request=request, timeout=args.transfer_timeout, attempts=1)
    migrated = probe_bundle(args, output, require_v2=True)
    if report['source']['manifest_sha256'] != source_report['manifest_sha256']:
        raise RelayError('migration', 'migration receipt does not match the selected v1 source')
    if report['source']['weights_sha256'] != source_report['weights']['sha256']:
        raise RelayError('migration', 'migration receipt has the wrong source weights identity')
    if migrated['weights'] != source_report['weights']:
        raise RelayError('migration', 'migrated weights differ from the selected v1 source')
    if migrated['manifest_sha256'] != report['target_manifest_sha256']:
        raise RelayError('migration', 'migrated bundle differs from its migration receipt')
    return output, migrated, report


def export_arguments(args, work_dir, bundle_dir, model_config, code):
    """The exact argv the exported wrapper runs with; recorded in the manifest."""
    arguments = [export_tool_targets(work_dir)['tool'],
                 '--checkpoint', args.checkpoint, '--output', bundle_dir,
                 '--model-config', model_config,
                 '--backbone-config', args.backbone_config,
                 '--adapter-source', code['adapter_source']]
    if code['dirty']:
        arguments.append('--adapter-dirty')
    if args.allow_dirty_training_source:
        arguments.extend(['--allow-dirty-source', args.allow_dirty_training_source])
    return arguments


def export_bundle(args, work_dir, bundle_dir, model_config, code):
    request = {'python': args.export_python,
               'python_path': posixpath.join(args.training_source, 'src'),
               'tool': export_tool_targets(work_dir)['tool'],
               'checkpoint': args.checkpoint, 'output': bundle_dir,
               'model_config': model_config, 'backbone_config': args.backbone_config,
               'adapter_source': code['adapter_source'],
               'adapter_dirty': code['dirty'],
               'allow_dirty_training_source': args.allow_dirty_training_source}
    announce('export bundle on %s (this reads the whole checkpoint)' % args.h100_host)
    report = run_driver('export', args.h100_host, args.export_python, EXPORT_DRIVER,
                        request=request, timeout=args.transfer_timeout, attempts=1)
    return report


def open_ssh_credentials(args):
    """Ask h100 for the shared credential file; the values stay in memory."""
    driver = r'''
import json, sys
from pathlib import Path

request = json.load(sys.stdin)
payload = json.loads(Path(request['auth_file']).read_text())
identifier = payload.get('access_key_id')
secret = payload.get('access_key_secret')
if not isinstance(identifier, str) or not identifier:
    raise SystemExit('auth file has no access_key_id')
if not isinstance(secret, str) or not secret:
    raise SystemExit('auth file has no access_key_secret')
print(json.dumps({'ok': True, 'credentials': {'access_key_id': identifier,
                                              'access_key_secret': secret}}))
'''
    report = run_driver('credentials', args.h100_host, args.export_python, driver,
                        request={'auth_file': args.oss_auth_file})
    return report['credentials']


def upload_bundle(args, work_dir, release, bundle_dir, model_config, code, checkpoint,
                  *, exported=False):
    request = {'bundle_dir': bundle_dir, 'release': release,
               'bucket': args.bucket, 'endpoint': args.endpoint_internal,
               'prefix': args.prefix, 'auth_file': args.oss_auth_file,
               'checkpoint': args.checkpoint, 'model_config': model_config,
               'code': code,
               'export_command': ([args.export_python] +
                                  export_arguments(args, work_dir, bundle_dir,
                                                   model_config, code)
                                  if exported else None),
               'training_revisions': checkpoint.get('revisions')}
    announce('upload bundle to oss://%s/%s/%s (internal endpoint)'
             % (args.bucket, args.prefix, release))
    return run_shipped_program('upload', args.h100_host, args.export_python, UPLOADER,
                               request, timeout=args.transfer_timeout)


def pull_release(args, release, expected_bytes, credentials):
    request = {'mode': 'pull', 'root': args.thor_root, 'release': release,
               'bucket': args.bucket, 'endpoint': args.endpoint_public,
               'prefix': args.prefix, 'credentials': credentials,
               'expected_bytes': expected_bytes}
    announce('pull release on Thor through the public endpoint')
    return run_shipped_program('pull', args.thor_host, '/usr/bin/python3', PULLER,
                               request, timeout=args.transfer_timeout)


def probe_selection(args, release):
    request = {'bundle': posixpath.join(args.thor_root, 'releases', release, 'bundle')}
    environment = thor_environment(args)
    return run_driver('selection', args.thor_host, posixpath.join(args.thor_root, THOR_PYTHON),
                      SELECTION_DRIVER, request=request, timeout=300,
                      environment=environment)


def remote_training_state(args):
    return run_driver('source-identity', args.h100_host, args.export_python,
                      REMOTE_GIT_DRIVER,
                      request={'root': args.training_source, 'trees': list(SYNC_TREES)},
                      attempts=1)


def assert_adapter_source(args, state):
    if args.adapter_source and args.adapter_source != state['commit']:
        raise RelayError('source-identity', '--adapter-source %s does not match selected source %s'
                         % (args.adapter_source, state['commit']))
    return {'commit': state['commit'], 'dirty': bool(state['dirty']),
            'adapter_source': state['commit']}


def bundle_code(args, report):
    source = report.get('adapter_source')
    if not isinstance(source, str) or re.fullmatch(r'[0-9a-f]{40}', source) is None:
        raise RelayError('bundle', 'selected bundle has no valid adapter_source identity')
    return assert_adapter_source(args, {'commit': source,
                                        'dirty': bool(report.get('adapter_dirty'))})


# ---------------------------------------------------------- service (manual run)

def run_smoke(args, release):
    """Prove a service that the operator already started can answer this release.

    The tool never starts the process, so this only runs when asked and reports a
    clear message instead of pretending the model is up.
    """
    bundle_dir = posixpath.join(args.thor_root, 'releases', release, 'bundle')
    request_path = posixpath.join(args.thor_root, RECORDED_REQUEST)
    ssh_run(args.thor_host,
            'mkdir -p ' + shlex.quote(posixpath.join(args.thor_root, 'experiments', 'operations')),
            timeout=60)
    last = None
    # The first inference is cold, so the recorded anchor can expire before the
    # response returns. That is a warm-up artefact, so retry once before failing.
    for attempt in (1, 2):
        try:
            last, _code = thor_operations(args, 'recorded-smoke', bundle_dir,
                                          extra=('--request', request_path))
        except RelayError as error:
            raise RelayError('smoke',
                             'model service is not running or unreachable on %s; start it with '
                             'the printed command first (%s)' % (args.thor_host, error))
        if last.get('passed'):
            return last
        announce('recorded smoke attempt %d did not pass: %s' % (attempt, last.get('error')))
        if attempt == 1:
            time.sleep(5)
    raise RelayError('smoke', 'recorded smoke failed after a warm retry: %s'
                     % last.get('error', 'unknown'), details=last)


def build_receipt(args, release, bundle_report, selection_report, smoke_report,
                  delivery=None):
    waiver_view = {'statistics_hash': bundle_report['statistics_hash']}
    if bundle_report['has_episode_ids']:
        waiver_view['train_source_episode_ids'] = True
    waiver = episode_waiver(waiver_view)
    commands = service_commands(args, release, waiver, bundle_report['schema'])
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%S.%fZ')
    evidence = posixpath.join(args.thor_root, 'experiments', 'relay-' + stamp)
    ssh_run(args.thor_host, 'mkdir -p ' + shlex.quote(evidence), timeout=60)
    receipt = {
        'schema': RECEIPT_SCHEMA,
        'created_at': datetime.datetime.now(datetime.timezone.utc).isoformat(),
        'release': release,
        'bundle': commands['bundle'],
        'construction_mode': commands['construction_mode'],
        'bundle_schema': bundle_report['schema'],
        'bundle_id': selection_report['selection'].get('bundle_id'),
        'checkpoint': args.checkpoint,
        'oss': {'bucket': args.bucket, 'prefix': args.prefix,
                'endpoint_public': args.endpoint_public,
                'endpoint_internal': args.endpoint_internal},
        'adapter_source': bundle_report.get('adapter_source'),
        'episode_waiver': waiver,
        'service': commands,
        'sender_bundle_environment': {
            'MD_WLA_BUNDLE': posixpath.join('releases', release, 'bundle'),
            'note': 'the sender must name the release this service was started with'},
        'recorded_smoke': None if smoke_report is None else
                          {key: smoke_report.get(key) for key in
                           ('passed', 'error', 'report_path', 'run_id')},
        'evidence': evidence,
        'delivery': delivery,
    }
    if commands.get('model_path') is not None:
        receipt['model_path'] = commands['model_path']
    thor_write(args, posixpath.join(evidence, 'deployment.json'),
               (json.dumps(receipt, indent=2, sort_keys=True) + '\n').encode('utf-8'))
    announce('start the model process on %s with:\n  %s'
             % (args.thor_host, commands['start']))
    announce('stop it with:\n  %s' % commands['stop'])
    return receipt


def remove_work_dir(args, work_dir):
    request = {'path': work_dir, 'allowed_prefix': args.work_root.rstrip('/')}
    return run_driver('cleanup', args.h100_host, args.export_python, REMOVE_DRIVER,
                      request=request, timeout=600)


# ------------------------------------------------------------------------ deploy

def deploy(args):
    release = derive_release_name(args.checkpoint, args.release_name)
    work_dir = work_dir_for(args, release)
    source_bundle = cached_bundle_dir(args, work_dir)
    bundle_dir = source_bundle
    announce('release %s' % release)

    if args.stage_only:
        announce('--stage-only is always in effect: this tool never touches the service')
    if args.verify_only:
        return verify_existing_release(args, release)
    if args.repair_release:
        return repair_release(args, release)
    thor_layout_preflight(args)

    cached_exists = bundle_manifest_exists(args, source_bundle)
    if args.cached_bundle and not cached_exists:
        raise RelayError('bundle', 'explicit cached bundle does not exist: ' + source_bundle)
    if args.sync_source:
        code = (None if cached_exists else
                assert_adapter_source(args, git_state(args.local_training_repo)))
        sync_training_source(args)
    else:
        code = (None if cached_exists else
                assert_adapter_source(args, remote_training_state(args)))
        announce('source sync skipped (default; use --sync-source to replace remote trees)')

    ship_export_tool(args, work_dir)
    checkpoint = probe_checkpoint(args, work_dir)
    declared_config = checkpoint.get('model_config')
    if args.model_config:
        model_config = args.model_config
    elif isinstance(declared_config, str) and declared_config:
        model_config = posixpath.join(args.training_source, declared_config)
    else:
        raise RelayError('checkpoint',
                         'checkpoint does not declare a model config; pass --model-config')

    thor_preflight(args, release, estimate_bundle_bytes(checkpoint['bytes']))

    migration_report = None
    if cached_exists:
        announce('reusing cached bundle at %s' % source_bundle)
        source_report = probe_bundle(args, source_bundle)
        code = bundle_code(args, source_report)
        if source_report['schema'] == 'g1.revo2.bundle.v1':
            bundle_dir, bundle_report, migration_report = migrate_bundle(
                args, work_dir, source_bundle, source_report)
            delivery_action = 'migrate'
        else:
            bundle_report = require_revo2_v2(source_report)
            delivery_action = 'reuse'
        # Migration preserves the selected source bundle provenance; do not relabel
        # it from the current checkout or from migration execution details.
    else:
        if not args.backbone_config:
            raise RelayError('export', '--backbone-config is required for a new export')
        if code['dirty']:
            announce('exporter tree is dirty; the bundle declares %s with adapter_dirty'
                     % code['adapter_source'])
        export_bundle(args, work_dir, bundle_dir, model_config, code)
        bundle_report = probe_bundle(args, bundle_dir, require_v2=True)
        delivery_action = 'export'
    announce('bundle %s, %d files, %d bytes'
             % (bundle_report['schema'], bundle_report['files'], bundle_report['bytes']))

    thor_preflight(args, release, bundle_report['bytes'], stage_name='thor-space')
    upload_report = upload_bundle(args, work_dir, release, bundle_dir, model_config, code,
                                  checkpoint, exported=delivery_action == 'export')
    credentials = open_ssh_credentials(args)
    pull_report = pull_release(args, release, bundle_report['bytes'], credentials)
    selection_report = probe_selection(args, release)
    require_revo2_v2(selection_report['selection'], stage='selection')
    announce('Thor sees %s bundle_id=%s'
             % (selection_report['selection']['schema'],
                selection_report['selection']['bundle_id']))

    # The model process is the operator's: this tool prepares the release and hands
    # over the exact command. It never starts, stops or reconfigures the service.
    smoke_report = run_smoke(args, release) if args.smoke else None
    delivery = {'action': delivery_action, 'source_bundle': source_bundle,
                'uploaded_bundle': bundle_dir,
                'source_identity': None if delivery_action == 'export' else source_report,
                'migration': migration_report}
    receipt = build_receipt(args, release, bundle_report, selection_report, smoke_report,
                            delivery=delivery)
    announce('service is not started by this tool; use the printed start command')

    cleanup = None
    if not args.keep_work:
        cleanup = remove_work_dir(args, work_dir)
        announce('removed h100 work directory %s' % work_dir)

    return {
        'ok': True,
        'release': release,
        'checkpoint': args.checkpoint,
        'model_config': model_config,
        'code': code,
        'bundle': bundle_report,
        'delivery': delivery,
        'upload': {key: upload_report.get(key) for key in
                   ('files', 'uploaded', 'skipped', 'total_bytes', 'manifest_key',
                    'seconds', 'endpoint')},
        'pull': {key: pull_report.get(key) for key in
                 ('files', 'bytes', 'seconds', 'target', 'release')},
        'selection': selection_report['selection'],
        'service': receipt['service'],
        'receipt': receipt,
        'work_directory_removed': cleanup is not None,
    }


def verify_existing_release(args, release):
    """Re-check a release already on Thor and print how to serve it.

    A release directory is immutable, so a run that failed after the pull cannot be
    repeated by pulling again. This path only reads the installed bundle and the
    selection module; it contacts Thor alone, so it still works when the exporting
    host is unreachable.
    """
    thor_layout_preflight(args)
    thor_bundle = posixpath.join(args.thor_root, 'releases', release, 'bundle')
    bundle_report = run_driver('thor-bundle', args.thor_host, '/usr/bin/python3',
                               THOR_BUNDLE_DRIVER, request={'bundle': thor_bundle})
    bundle_code(args, bundle_report)
    announce('existing bundle %s, %d files, %d bytes'
             % (bundle_report['schema'], bundle_report['files'], bundle_report['bytes']))
    selection_report = probe_selection(args, release)
    smoke_report = run_smoke(args, release) if args.smoke else None
    receipt = build_receipt(args, release, bundle_report, selection_report, smoke_report)
    return {'ok': True, 'release': release, 'verify_only': True,
            'bundle': bundle_report, 'selection': selection_report['selection'],
            'service': receipt['service'], 'receipt': receipt}


def repair_release(args, release):
    """Finish an existing Thor release by fetching only missing or corrupt files.

    A release directory is immutable, but a relay run can die between the pull and
    the receipt, and an earlier uploader version could leave the bundle without its
    own ``bundle.json``. Re-pulling 22 GB to fix a few kilobytes is wasteful, so
    this path first makes OSS complete (the uploader skips objects that already
    match), then verifies every file against that manifest and transfers only the
    ones that are absent or fail their checksum.
    """
    thor_layout_preflight(args)
    work_dir = work_dir_for(args, release)
    source_bundle = args.repair_source or posixpath.join(work_dir, 'bundle')
    thor_bundle = posixpath.join(args.thor_root, 'releases', release, 'bundle')
    installed = run_driver('thor-bundle', args.thor_host, '/usr/bin/python3',
                           THOR_BUNDLE_DRIVER, request={'bundle': thor_bundle})
    source_report = probe_bundle(args, source_bundle)
    code = bundle_code(args, source_report)
    if source_report['manifest_sha256'] != installed['manifest_sha256']:
        raise RelayError('repair', 'repair source does not match the installed release manifest identity')
    model_config = args.model_config or '<repair-preserves-existing-manifest>'
    checkpoint = {'revisions': None}
    upload_bundle(args, work_dir, release, source_bundle, model_config, code, checkpoint)
    credentials = open_ssh_credentials(args)
    report = run_shipped_program(
        'repair', args.thor_host, '/usr/bin/python3', PULLER,
        {'mode': 'repair', 'root': args.thor_root, 'release': release,
         'bucket': args.bucket, 'endpoint': args.endpoint_public,
         'prefix': args.prefix, 'credentials': credentials,
         'expected_bytes': source_report['bytes']},
        timeout=args.transfer_timeout)
    announce('repair: %d files verified, %d fetched'
             % (report['verified'], report['fetched']))
    thor_report = run_driver('thor-bundle', args.thor_host, '/usr/bin/python3',
                             THOR_BUNDLE_DRIVER,
                             request={'bundle': posixpath.join(args.thor_root, 'releases',
                                                               release, 'bundle')})
    selection_report = probe_selection(args, release)
    smoke_report = run_smoke(args, release) if args.smoke else None
    receipt = build_receipt(args, release, thor_report, selection_report, smoke_report)
    return {'ok': True, 'release': release, 'repaired': True,
            'repair': {'verified': report['verified'], 'fetched': report['fetched'],
                       'files': report['files'], 'seconds': report['seconds']},
            'bundle': thor_report, 'selection': selection_report['selection'],
            'service': receipt['service'], 'receipt': receipt}


# ----------------------------------------------------------------------- cli

def parse_arguments(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--checkpoint',
                        help='absolute checkpoint directory on the exporting host')
    parser.add_argument('--release-name', help='release directory name; derived from the path')
    parser.add_argument('--thor-root', required=True,
                        help='absolute Thor checkout root (contains releases/ and entrypoints/thor/)')
    parser.add_argument('--thor-host', default=DEFAULT_THOR_HOST)
    parser.add_argument('--h100-host', default=DEFAULT_H100_HOST)
    parser.add_argument('--local-training-repo', default=DEFAULT_LOCAL_TRAINING_REPO)
    parser.add_argument('--training-source', default=DEFAULT_TRAINING_SOURCE,
                        help='training checkout on the exporting host (exported from here)')
    source_sync = parser.add_mutually_exclusive_group()
    source_sync.add_argument('--sync-source', dest='sync_source', action='store_true',
                             help='destructively replace src/ and configs/ on the exporting host')
    source_sync.add_argument('--no-sync-source', dest='sync_source', action='store_false',
                             help='do not replace src/ and configs/ on the exporting host (default)')
    parser.set_defaults(sync_source=False)
    parser.add_argument('--export-python', default=DEFAULT_EXPORT_PYTHON,
                        help='interpreter on the exporting host that has torch and oss2')
    parser.add_argument('--work-root', default=DEFAULT_WORK_ROOT,
                        help='scratch root on the exporting host; removed after success')
    parser.add_argument('--keep-work', action='store_true',
                        help='keep the exported bundle on the exporting host')
    parser.add_argument('--model-config', help='model config yaml; default from the checkpoint')
    parser.add_argument('--backbone-config',
                        default=DEFAULT_TRAINING_SOURCE + '/configs/deploy/export_model/config.json',
                        help='absolute matching HF config.json on h100; default: %(default)s; used only for new export or v1 migration')
    parser.add_argument('--cached-bundle',
                        help='absolute existing bundle on h100; decouples cache identity from release name')
    parser.add_argument('--repair-source',
                        help='absolute h100 bundle previously uploaded for this release; repair only')
    parser.add_argument('--adapter-source',
                        help='assert the selected exporter revision (must match observed HEAD)')
    parser.add_argument('--allow-dirty-exporter', action='store_true',
                        help='compatibility flag; dirty state is always detected and recorded')
    parser.add_argument('--allow-dirty-training-source',
                        help='asset identity (SHA-256) approving a dirty training checkpoint')
    parser.add_argument('--oss-auth-file', default=DEFAULT_OSS_AUTH,
                        help='credential file on the exporting host (values are never printed)')
    parser.add_argument('--bucket', default=DEFAULT_OSS_BUCKET)
    parser.add_argument('--prefix', default=DEFAULT_OSS_PREFIX)
    parser.add_argument('--endpoint-internal', default=DEFAULT_INTERNAL_ENDPOINT)
    parser.add_argument('--endpoint-public', default=DEFAULT_PUBLIC_ENDPOINT)
    parser.add_argument('--stage-only', action='store_true',
                        help='accepted for compatibility; preparing a release never touches '
                             'the model service any more')
    parser.add_argument('--verify-only', '--activate-only', dest='verify_only',
                        action='store_true',
                        help='reuse a release already on Thor: re-check it and print the start '
                             'command, without exporting, uploading or pulling again')
    parser.add_argument('--repair-release', action='store_true',
                        help='complete an existing Thor release: verify every file against OSS '
                             'and fetch only the missing or corrupted ones')
    parser.add_argument('--smoke', action='store_true',
                        help='also run recorded-smoke against the service the operator has '
                             'already started')
    parser.add_argument('--allow-missing-episodes',
                        help='statistics hash that waives missing train_source_episode_ids; '
                             'printed as an environment prefix in the start command')
    parser.add_argument('--operation-timeout', type=float, default=180.0)
    parser.add_argument('--transfer-timeout', type=float, default=7200.0)
    parser.add_argument('--model-path',
                        help='explicit external backbone for legacy v1 only; rejected by v2')
    parser.add_argument('--dry-run', action='store_true',
                        help='print the resolved plan without touching any host')
    args = parser.parse_args(argv)

    if not Path(args.thor_root).is_absolute():
        parser.error('--thor-root must be absolute')
    if not os.path.isabs(args.work_root):
        parser.error('--work-root must be absolute')
    if not args.checkpoint:
        parser.error('--checkpoint is required')
    if not os.path.isabs(args.checkpoint):
        parser.error('--checkpoint must be absolute')
    if args.adapter_source and not re.fullmatch(r'[0-9a-f]{40}', args.adapter_source):
        parser.error('--adapter-source must be a full 40-character revision')
    if args.allow_missing_episodes and not re.fullmatch(
            r'[0-9a-f]{64}', args.allow_missing_episodes):
        parser.error('--allow-missing-episodes must be a full SHA-256 statistics hash')
    if args.allow_dirty_training_source and not re.fullmatch(
            r'[0-9a-f]{64}', args.allow_dirty_training_source):
        parser.error('--allow-dirty-training-source must be a full SHA-256 asset identity')
    if args.model_path is not None and not os.path.isabs(args.model_path):
        parser.error('--model-path must be absolute')
    if args.backbone_config is not None and not os.path.isabs(args.backbone_config):
        parser.error('--backbone-config must be absolute')
    if args.cached_bundle is not None and not os.path.isabs(args.cached_bundle):
        parser.error('--cached-bundle must be absolute')
    if args.repair_source is not None and not os.path.isabs(args.repair_source):
        parser.error('--repair-source must be absolute')
    if args.cached_bundle and (args.verify_only or args.repair_release):
        parser.error('--cached-bundle is only valid for ordinary deploy')
    if args.repair_source and not args.repair_release:
        parser.error('--repair-source requires --repair-release')
    return args


SUCCESS_RULE = '*' * 30


def success_summary(report):
    """The one line an operator should be able to spot after a long run.

    The JSON above it stays the machine-readable record; this banner only restates
    the outcome, so a completed relay is never mistaken for a hang or a partial run.
    """
    lines = [SUCCESS_RULE + ' done ' + SUCCESS_RULE]
    release = report.get('release')
    if release:
        lines.append('release    : ' + str(release))
    selection = report.get('selection') or {}
    if selection.get('bundle_id'):
        lines.append('bundle_id  : ' + str(selection['bundle_id']))
    service = report.get('service') or {}
    if service.get('bundle'):
        lines.append('next step  : start the model process with the command above')
    receipt = report.get('receipt') or {}
    if receipt.get('evidence'):
        lines.append('evidence   : ' + str(receipt['evidence']))
    if report.get('work_directory_removed'):
        lines.append('h100 scratch removed')
    lines.append('*' * len(lines[0]))
    return '\n'.join(lines)


def main(argv=None):
    args = parse_arguments(argv)
    try:
        if args.dry_run:
            release = derive_release_name(args.checkpoint, args.release_name)
            if args.sync_source:
                try:
                    source = git_state(args.local_training_repo)
                except RelayError as error:
                    source = {'commit': None, 'dirty': None, 'error': str(error)}
            else:
                source = {'commit': None, 'dirty': None,
                          'note': 'remote source identity pending read-only query'}
            print(json.dumps({'release': release,
                              'work_dir': posixpath.join(args.work_root.rstrip('/'), release),
                              'thor_target': posixpath.join(args.thor_root, 'releases', release),
                              'adapter_source': args.adapter_source or source['commit'],
                              'backbone_config': args.backbone_config,
                              'construction_mode': 'bundle',
                              'source_dirty': source['dirty'],
                              'sync_source': args.sync_source,
                              'verify_only': args.verify_only,
                              'smoke': args.smoke,
                              'service': 'started by the operator, never by this tool'},
                             indent=2))
            return 0
        report = deploy(args)
    except RelayError as error:
        print(json.dumps({'ok': False, 'stage': error.stage, 'error': str(error),
                          'details': error.details}, indent=2, sort_keys=True))
        return 2
    print(json.dumps(report, indent=2, sort_keys=True, default=str))
    print(success_summary(report))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
