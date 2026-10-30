#!/usr/bin/env python3
"""One command: a training checkpoint path becomes the model Thor is serving.

The model layer (L4 in docs/md_wla_deployment_chain.md) used to be delivered by
hand. This tool runs the whole chain from the workstation:

    NAS checkpoint --> h100 export --> OSS (internal upload) --> Thor pull
    --> releases/<release>/ --> systemd switch + restart --> status + smoke

Every stage is a separate program on the host that must do the work:

* ``relay_h100_uploader.py`` runs on the VPC host, which reads the checkpoint
  from its own CPFS mount and uploads over the internal OSS endpoint.
* ``relay_thor_puller.py`` runs on Thor with the standard library only, because
  Thor has no OSS SDK and must use the public endpoint.

Training source first: the exporting host only has the checkout the operator
keeps there, so this tool replaces its ``src/`` and ``configs/`` trees with the
local ones (one tar stream over ssh; the host has no rsync) and then compares
SHA-256 manifests on both sides before going on. ``--no-sync-source`` skips
that. ``--adapter-source`` defaults to the local git HEAD of that repository,
which is the code that actually produced the bundle.

Example (paths are always explicit)::

    python3 src/md_wla_deploy_kit/relay_model_to_thor.py \
      --checkpoint /data/nas_ray/home/allen.he/md_wla_revo2_runs/<run>/checkpoints/step-540 \
      --release-name md_wla-revo2-job76639-step540 \
      --thor-root /home/nvidia/lsy/md_wla_depoly/g1_brainco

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
UNIT_TEMPLATE = REPO / 'deploy' / 'md_wla-thor.service'
# The export step reuses the reviewed wrapper instead of calling md_wla's CLI
# directly: it owns the dirty-source approval and prints the bundle report.
EXPORT_TOOL = Path(__file__).with_name('export_thor_revo2_bundle.py')
EXPORT_TOOL_COMPANION = REPO / 'scripts' / 'md_wla_revo2_compat.py'

DEFAULT_THOR_HOST = 'mondo-thor'
DEFAULT_H100_HOST = 'mondo-aliyun-h100'
DEFAULT_LOCAL_TRAINING_REPO = '/home/sia_luo/Project/mondo_wla'
DEFAULT_TRAINING_SOURCE = '/data/nas_ray/home/sia.luo/mondo_wla'
DEFAULT_EXPORT_PYTHON = '/opt/miniforge/envs/isaacray/bin/python3'
DEFAULT_WORK_ROOT = '/root/md_wla_relay'
DEFAULT_OSS_AUTH = '/data/nas_ray/home/sia.luo/.oss-genrobot/auth.json'
DEFAULT_OSS_BUCKET = 'md-ai-kit-train-sh'
DEFAULT_OSS_PREFIX = 'models/thor_relay'
DEFAULT_INTERNAL_ENDPOINT = 'https://oss-cn-shanghai-internal.aliyuncs.com'
DEFAULT_PUBLIC_ENDPOINT = 'https://oss-cn-shanghai.aliyuncs.com'

SERVICE_UNIT = 'md_wla-thor.service'
THOR_PYTHON = '.venv-md_wla-thor/bin/python'
SHARED_BACKBONE = 'releases/md_wla-revo2-job65887-step2200/backbone'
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

UNIT_BUNDLE_PATTERN = re.compile(r'--bundle\s+(\S+)')
UNIT_MODEL_PATH_PATTERN = re.compile(r'--model-path\s+(\S+)')
UNIT_EPISODES_PATTERN = re.compile(r'MD_WLA_ALLOW_MISSING_REVO2_EPISODES=(\S+)')
UNIT_DIRTY_SOURCE_PATTERN = re.compile(r'MD_WLA_ALLOW_DIRTY_REVO2_SOURCE=(\S+)')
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


def unit_paths(text):
    bundles = UNIT_BUNDLE_PATTERN.findall(text)
    model_paths = UNIT_MODEL_PATH_PATTERN.findall(text)
    if len(bundles) != 1 or len(model_paths) != 1:
        raise RelayError('unit',
                         'unit template must mention --bundle and --model-path exactly once each')
    episodes = UNIT_EPISODES_PATTERN.findall(text)
    dirty = UNIT_DIRTY_SOURCE_PATTERN.findall(text)
    return {'bundle': bundles[0], 'model_path': model_paths[0],
            'episodes': episodes[0] if len(episodes) == 1 else None,
            'dirty_source': dirty[0] if len(dirty) == 1 else None}


def render_environment_line(text, pattern, name, value):
    """Set one optional approval line; leave the template's value when none is given.

    Approvals are identity-scoped: a value that names another checkpoint is inert
    for this one, so keeping the template's line is safer than deleting it (it also
    keeps the explanatory comment above it meaningful).
    """
    if not pattern.search(text):
        if value is None:
            return text
        raise RelayError('unit', 'unit template has no %s line to update' % name)
    if value is None:
        return text
    return pattern.sub(lambda match: name + '=' + value, text, count=1)


def render_unit(template, bundle, model_path, allow_missing_episodes=None,
                allow_dirty_source=None):
    """Rewrite the model paths and the two per-model approvals of the template."""
    unit_paths(template)  # rejects a template without exactly one of each flag
    text = UNIT_BUNDLE_PATTERN.sub(lambda match: '--bundle ' + bundle, template, count=1)
    text = UNIT_MODEL_PATH_PATTERN.sub(lambda match: '--model-path ' + model_path, text, count=1)
    text = render_environment_line(text, UNIT_EPISODES_PATTERN,
                                   'MD_WLA_ALLOW_MISSING_REVO2_EPISODES',
                                   allow_missing_episodes)
    text = render_environment_line(text, UNIT_DIRTY_SOURCE_PATTERN,
                                   'MD_WLA_ALLOW_DIRTY_REVO2_SOURCE',
                                   allow_dirty_source)
    return text


UNIT_SELECTION_MARKERS = ('--bundle ', '--model-path ',
                          'MD_WLA_ALLOW_MISSING_REVO2_EPISODES=',
                          'MD_WLA_ALLOW_DIRTY_REVO2_SOURCE=')


def unit_signature(text):
    """The directives a unit carries apart from its model selection.

    Comments and blank lines are ignored: the template documents each approval,
    and a deployed unit that predates those comments is not an operator edit.
    """
    signature = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith('#'):
            continue
        if any(marker in stripped for marker in UNIT_SELECTION_MARKERS):
            continue
        signature.append(stripped)
    return signature


def unit_drift(installed, template):
    """Return why the host unit is not this template, or None when only the model differs."""
    try:
        unit_paths(installed)
    except RelayError as error:
        return str(error)
    if unit_signature(installed) == unit_signature(template):
        return None
    return ('installed unit differs from deploy/md_wla-thor.service beyond the model selection; '
            'diff it before replacing (--replace-unit overrides)')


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


def require_servable_bundle(bundle_report, bundle_dir):
    """Refuse a dirty-exporter bundle before uploading gigabytes Thor would reject."""
    if not bundle_report.get('adapter_dirty'):
        return
    raise RelayError(
        'bundle',
        'the bundle records adapter_dirty=true and Thor refuses such bundles '
        '(wla_model_selection requires adapter_dirty=false); commit src/ and configs/ '
        'in the training repository and export again. The exported bundle is left in '
        + bundle_dir)


# ------------------------------------------------------------------ ssh driving

def ssh_command(host, command):
    return ['ssh', *SSH_OPTIONS, host, command]


def approval_environment(args):
    """Environment the Thor-side readers need for a dirty-source checkpoint.

    ``tools/wla_model_selection.py`` refuses ``revisions.source_dirty`` unless the
    process carries the per-checkpoint asset identity. The unit carries it for the
    service itself; the operators this tool shells out to (selection probe and
    ``md_wla_thor_ops.py``) are separate processes and must be given the same value
    or they refuse the very bundle the service is serving.
    """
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
import json, sys
from pathlib import Path

request = json.load(sys.stdin)
bundle = Path(request['bundle'])
manifest_path = bundle / 'bundle.json'
if not manifest_path.is_file():
    raise SystemExit('bundle has no bundle.json: ' + str(bundle))
manifest = json.loads(manifest_path.read_text())
normalization = json.loads((bundle / 'normalization.json').read_text())
files = manifest.get('files')
if not isinstance(files, dict) or not files:
    raise SystemExit('bundle.json lists no files')
print(json.dumps({'ok': True, 'bundle': str(bundle), 'schema': manifest.get('schema'),
                  'bytes': sum(record['bytes'] for record in files.values()),
                  'files': len(files), 'adapter_source': manifest.get('adapter_source'),
                  'adapter_dirty': manifest.get('adapter_dirty'),
                  'training_source': manifest.get('training_source'),
                  'has_episode_ids': 'train_source_episode_ids' in normalization,
                  'statistics_hash': normalization.get('statistics_hash')}))
'''

THOR_BUNDLE_DRIVER = r'''
import json, sys
from pathlib import Path

request = json.load(sys.stdin)
bundle = Path(request['bundle'])
manifest = json.loads((bundle / 'bundle.json').read_text())
normalization = json.loads((bundle / 'normalization.json').read_text())
files = manifest.get('files')
if not isinstance(files, dict) or not files:
    raise SystemExit('bundle.json lists no files')
missing = [name for name in files if not (bundle / name).is_file()]
if missing:
    raise SystemExit('bundle is incomplete, missing: ' + ', '.join(missing[:5]))
print(json.dumps({'ok': True, 'bundle': str(bundle), 'schema': manifest.get('schema'),
                  'bytes': sum(record['bytes'] for record in files.values()),
                  'files': len(files), 'adapter_source': manifest.get('adapter_source'),
                  'adapter_dirty': manifest.get('adapter_dirty'),
                  'training_source': manifest.get('training_source'),
                  'has_episode_ids': 'train_source_episode_ids' in normalization,
                  'statistics_hash': normalization.get('statistics_hash')}))
'''

SELECTION_DRIVER = r'''
import json, pathlib, sys, traceback

request = json.load(sys.stdin)
sys.path.insert(0, request['tools'])
from wla_model_selection import load_selection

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


def thor_read(args, path):
    completed = ssh_run(args.thor_host, 'cat ' + shlex.quote(path), timeout=60)
    if completed.returncode != 0:
        raise RelayError('unit', 'cannot read %s on %s' % (path, args.thor_host))
    return completed.stdout.decode('utf-8', 'replace')


def thor_home(args):
    """Ask Thor for the login home so the user unit path is never guessed."""
    if not hasattr(args, '_thor_home'):
        completed = ssh_run(args.thor_host, 'printf %s "$HOME"', timeout=60)
        home = completed.stdout.decode('utf-8', 'replace').strip()
        if completed.returncode != 0 or not home.startswith('/'):
            raise RelayError('unit', 'cannot resolve $HOME on ' + args.thor_host)
        args._thor_home = home
    return args._thor_home


def thor_unit_path(args):
    return posixpath.join(thor_home(args), '.config', 'systemd', 'user', SERVICE_UNIT)


def thor_operations(args, command, bundle, extra=()):
    output = posixpath.join(args.thor_root, 'experiments', 'operations')
    arguments = [posixpath.join(args.thor_root, THOR_PYTHON), '-B',
                 'tools/md_wla_thor_ops.py', command,
                 '--root', args.thor_root, '--bundle', bundle, '--output', output, *extra]
    line = 'cd %s && %s' % (shlex.quote(args.thor_root),
                            approval_environment(args) +
                            ' '.join(shlex.quote(argument) for argument in arguments))
    completed = ssh_run(args.thor_host, line, timeout=args.operation_timeout, attempts=2)
    report = parse_report(completed, 'thor-ops-' + command)
    return report, completed.returncode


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
        raise RelayError(
            'checkpoint',
            'checkpoint declares a dirty training source; review it and re-run with '
            '--allow-dirty-training-source ' + str(report.get('dirty_source_identity')),
            details={'dirty_source_identity': report.get('dirty_source_identity')})
    announce('checkpoint %d files, %d bytes' % (report['files'], report['bytes']))
    return report


def probe_bundle(args, bundle_dir):
    return run_driver('bundle', args.h100_host, args.export_python, BUNDLE_DRIVER,
                      request={'bundle': bundle_dir})


def export_arguments(args, work_dir, bundle_dir, model_config, code):
    """The exact argv the exported wrapper runs with; recorded in the manifest."""
    arguments = [export_tool_targets(work_dir)['tool'],
                 '--checkpoint', args.checkpoint, '--output', bundle_dir,
                 '--model-config', model_config,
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
               'model_config': model_config, 'adapter_source': code['adapter_source'],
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


def upload_bundle(args, work_dir, release, bundle_dir, model_config, code, checkpoint):
    request = {'bundle_dir': bundle_dir, 'release': release,
               'bucket': args.bucket, 'endpoint': args.endpoint_internal,
               'prefix': args.prefix, 'auth_file': args.oss_auth_file,
               'checkpoint': args.checkpoint, 'model_config': model_config,
               'code': code,
               'export_command': [args.export_python] +
                                 export_arguments(args, work_dir, bundle_dir, model_config, code),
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
    request = {'tools': posixpath.join(args.thor_root, 'tools'),
               'bundle': posixpath.join(args.thor_root, 'releases', release, 'bundle')}
    return run_driver('selection', args.thor_host, posixpath.join(args.thor_root, THOR_PYTHON),
                      SELECTION_DRIVER, request=request, timeout=300,
                      environment=approval_environment(args))


# ------------------------------------------------------------------- activation

def wait_for_service(args, bundle, deadline_seconds):
    started = time.time()
    last_report = None
    while time.time() - started < deadline_seconds:
        try:
            report, _code = thor_operations(args, 'status', bundle)
            last_report = report
            if report.get('passed') and report.get('model_loaded') and report.get('interface_ready'):
                return report
        except RelayError as error:
            last_report = {'error': str(error)}
        time.sleep(5)
    raise RelayError('activate', 'model service did not become ready within %ds'
                     % deadline_seconds, details=last_report)


def activate(args, release, bundle_report, selection_report):
    template = UNIT_TEMPLATE.read_text(encoding='utf-8')
    unit_path = thor_unit_path(args)
    installed = thor_read(args, unit_path)
    drift = unit_drift(installed, template)
    if drift and not args.replace_unit:
        raise RelayError('activate', drift)

    previous = unit_paths(installed)
    bundle_dir = posixpath.join(args.thor_root, 'releases', release, 'bundle')
    model_path = args.model_path or posixpath.join(args.thor_root, SHARED_BACKBONE)

    normalization_view = {'statistics_hash': bundle_report['statistics_hash']}
    if bundle_report['has_episode_ids']:
        normalization_view['train_source_episode_ids'] = True
    waiver = episode_waiver(normalization_view)
    if waiver and waiver != args.allow_missing_episodes:
        raise RelayError(
            'activate',
            'bundle has no train_source_episode_ids; re-run with '
            '--allow-missing-episodes ' + str(waiver),
            details={'statistics_hash': waiver})

    # The service loads the bundle itself, so the unit must carry the dirty-source
    # approval too; without it the loader refuses and the unit would restart-loop.
    rendered = render_unit(template, bundle_dir, model_path, waiver,
                           args.allow_dirty_training_source)
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%S.%fZ')
    evidence = posixpath.join(args.thor_root, 'experiments', 'relay-' + stamp)
    ssh_run(args.thor_host, 'mkdir -p ' + shlex.quote(evidence), timeout=60)
    thor_write(args, posixpath.join(evidence, SERVICE_UNIT + '.prev'), installed.encode('utf-8'))
    thor_write(args, unit_path, rendered.encode('utf-8'))
    announce('installed %s with --bundle %s' % (SERVICE_UNIT, bundle_dir))

    reload_line = 'systemctl --user daemon-reload && systemctl --user restart %s' % SERVICE_UNIT
    completed = ssh_run(args.thor_host, reload_line, timeout=180)
    if completed.returncode != 0:
        raise RelayError('activate', 'systemctl restart failed with exit %d'
                         % completed.returncode)

    ssh_run(args.thor_host,
            'mkdir -p ' + shlex.quote(posixpath.join(args.thor_root, 'experiments', 'operations')),
            timeout=60)
    status_report = wait_for_service(args, bundle_dir, args.activate_timeout)
    announce('service ready: bundle_id=%s' % status_report['selection'].get('bundle_id'))

    smoke_report = None
    if not args.no_smoke:
        request_path = posixpath.join(args.thor_root, RECORDED_REQUEST)
        # The first inference after a restart is cold, so the plan built for the
        # recorded anchor can expire before the response comes back. That is a
        # warm-up artefact, not a model fault, so try once more before failing.
        for attempt in (1, 2):
            smoke_report, _code = thor_operations(args, 'recorded-smoke', bundle_dir,
                                                  extra=('--request', request_path))
            if smoke_report.get('passed'):
                break
            announce('recorded smoke attempt %d did not pass: %s'
                     % (attempt, smoke_report.get('error')))
            if attempt == 1:
                time.sleep(5)

    receipt = {
        'schema': RECEIPT_SCHEMA,
        'created_at': datetime.datetime.now(datetime.timezone.utc).isoformat(),
        'release': release,
        'bundle': bundle_dir,
        'model_path': model_path,
        'previous': previous,
        'bundle_schema': bundle_report['schema'],
        'bundle_id': status_report['selection'].get('bundle_id'),
        'checkpoint': args.checkpoint,
        'oss': {'bucket': args.bucket, 'prefix': args.prefix,
                'endpoint_public': args.endpoint_public,
                'endpoint_internal': args.endpoint_internal},
        'bundle_id_observed': selection_report['selection'].get('bundle_id'),
        'adapter_source': bundle_report.get('adapter_source'),
        'episode_waiver': waiver,
        'status': {key: status_report.get(key) for key in
                   ('passed', 'model_loaded', 'interface_ready', 'run_id',
                    'recorded_inference_checked', 'robot_commands_sent')},
        'recorded_smoke': None if smoke_report is None else
                          {key: smoke_report.get(key) for key in
                           ('passed', 'error', 'report_path', 'run_id')},
        'evidence': evidence,
        'sender_bundle_environment': {
            'MD_WLA_BUNDLE': posixpath.join('releases', release, 'bundle'),
            'note': 'point the sender at the same release; the service now serves it'},
        'rollback': {'command': 'systemctl --user restart %s after restoring %s'
                                % (SERVICE_UNIT, SERVICE_UNIT + '.prev'),
                     'bundle': previous['bundle'], 'model_path': previous['model_path']},
    }
    thor_write(args, posixpath.join(evidence, 'deployment.json'),
               (json.dumps(receipt, indent=2, sort_keys=True) + '\n').encode('utf-8'))
    # The unit is already switched, so the receipt (and its rollback paths) must
    # exist even when the smoke never passes.
    if smoke_report is not None and not smoke_report.get('passed'):
        raise RelayError('smoke', 'recorded smoke failed after a warm retry: %s'
                         % smoke_report.get('error', 'unknown'), details=receipt)
    return receipt


def rollback(args):
    if not args.bundle or not args.model_path:
        raise RelayError('rollback', '--rollback requires --bundle and --model-path')
    template = UNIT_TEMPLATE.read_text(encoding='utf-8')
    unit_path = thor_unit_path(args)
    installed = thor_read(args, unit_path)
    rendered = render_unit(template, args.bundle, args.model_path,
                           episode_waiver_for_unit(installed))
    thor_write(args, unit_path, rendered.encode('utf-8'))
    ssh_run(args.thor_host, 'systemctl --user daemon-reload', timeout=120)
    ssh_run(args.thor_host, 'systemctl --user restart %s' % SERVICE_UNIT, timeout=180)
    ssh_run(args.thor_host,
            'mkdir -p ' + shlex.quote(posixpath.join(args.thor_root, 'experiments', 'operations')),
            timeout=60)
    status_report = wait_for_service(args, args.bundle, args.activate_timeout)
    return {'ok': True, 'rolled_back_to': {'bundle': args.bundle, 'model_path': args.model_path},
            'bundle_id': status_report['selection'].get('bundle_id')}


def episode_waiver_for_unit(installed):
    try:
        return unit_paths(installed)['episodes']
    except RelayError:
        return None


def remove_work_dir(args, work_dir):
    request = {'path': work_dir, 'allowed_prefix': args.work_root.rstrip('/')}
    return run_driver('cleanup', args.h100_host, args.export_python, REMOVE_DRIVER,
                      request=request, timeout=600)


# ------------------------------------------------------------------------ deploy

def deploy(args):
    release = derive_release_name(args.checkpoint, args.release_name)
    work_dir = work_dir_for(args, release)
    bundle_dir = posixpath.join(work_dir, 'bundle')
    announce('release %s' % release)

    if args.activate_only:
        return activate_existing_release(args, release)
    if args.repair_release:
        return repair_release(args, release)

    code = git_state(args.local_training_repo)
    if code['dirty'] and not args.allow_dirty_exporter:
        raise RelayError('source-sync',
                         'local src/ or configs/ has uncommitted changes; commit them first '
                         '(the bundle would declare a revision it was not built from). '
                         '--allow-dirty-exporter records them as --adapter-dirty')
    code['adapter_source'] = args.adapter_source or code['commit']
    if code['dirty']:
        announce('exporter tree is dirty; the bundle declares %s with adapter_dirty'
                 % code['adapter_source'])
    if args.sync_source:
        sync_training_source(args)
    else:
        announce('source sync skipped (--no-sync-source)')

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

    if bundle_manifest_exists(args, bundle_dir):
        announce('reusing exported bundle at %s' % bundle_dir)
        bundle_report = probe_bundle(args, bundle_dir)
    else:
        export_bundle(args, work_dir, bundle_dir, model_config, code)
        bundle_report = probe_bundle(args, bundle_dir)
    announce('bundle %s, %d files, %d bytes'
             % (bundle_report['schema'], bundle_report['files'], bundle_report['bytes']))
    require_servable_bundle(bundle_report, bundle_dir)

    thor_preflight(args, release, bundle_report['bytes'], stage_name='thor-space')
    upload_report = upload_bundle(args, work_dir, release, bundle_dir, model_config, code,
                                  checkpoint)
    credentials = open_ssh_credentials(args)
    pull_report = pull_release(args, release, bundle_report['bytes'], credentials)
    selection_report = probe_selection(args, release)
    announce('Thor sees %s bundle_id=%s'
             % (selection_report['selection']['schema'],
                selection_report['selection']['bundle_id']))

    receipt = None
    if args.stage_only:
        announce('stage-only: service left untouched')
    else:
        receipt = activate(args, release, bundle_report, selection_report)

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
        'upload': {key: upload_report.get(key) for key in
                   ('files', 'uploaded', 'skipped', 'total_bytes', 'manifest_key',
                    'seconds', 'endpoint')},
        'pull': {key: pull_report.get(key) for key in
                 ('files', 'bytes', 'seconds', 'target', 'release')},
        'selection': selection_report['selection'],
        'activated': receipt is not None,
        'receipt': receipt,
        'work_directory_removed': cleanup is not None,
    }


def activate_existing_release(args, release):
    """Verify a release already on Thor and switch the service to it.

    A release directory is immutable, so a run that failed during activation
    cannot be repeated by pulling again. This path reads the bundle that is
    already installed, re-checks it, and only touches the unit and the service.
    """
    thor_bundle = posixpath.join(args.thor_root, 'releases', release, 'bundle')
    bundle_report = run_driver('thor-bundle', args.thor_host, '/usr/bin/python3',
                               THOR_BUNDLE_DRIVER, request={'bundle': thor_bundle})
    announce('existing bundle %s, %d files, %d bytes'
             % (bundle_report['schema'], bundle_report['files'], bundle_report['bytes']))
    require_servable_bundle(bundle_report, thor_bundle)
    selection_report = probe_selection(args, release)
    receipt = None
    if args.stage_only:
        # Verification without a restart: only Thor is contacted on this path,
        # so it still works when the exporting host is unreachable.
        announce('stage-only: service left untouched')
    else:
        receipt = activate(args, release, bundle_report, selection_report)
    return {'ok': True, 'release': release, 'activate_only': True,
            'bundle': bundle_report, 'selection': selection_report['selection'],
            'activated': receipt is not None, 'receipt': receipt}


def repair_release(args, release):
    """Finish an existing Thor release by fetching only missing or corrupt files.

    A release directory is immutable, but a relay run can die between the pull and
    the activation, and an earlier uploader version could leave the bundle without
    its own ``bundle.json``. Re-pulling 22 GB to fix a few kilobytes is wasteful,
    so this path first makes OSS complete (the uploader skips objects that already
    match), then verifies every file against that manifest and transfers only the
    ones that are absent or fail their checksum.
    """
    work_dir = work_dir_for(args, release)
    source_bundle = posixpath.join(work_dir, 'bundle')
    code = git_state(args.local_training_repo)
    code['adapter_source'] = args.adapter_source or code['commit']
    checkpoint = probe_checkpoint(args, work_dir)
    declared_config = checkpoint.get('model_config')
    if args.model_config:
        model_config = args.model_config
    elif isinstance(declared_config, str) and declared_config:
        model_config = posixpath.join(args.training_source, declared_config)
    else:
        raise RelayError('checkpoint',
                         'checkpoint does not declare a model config; pass --model-config')
    source_report = probe_bundle(args, source_bundle)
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
    require_servable_bundle(thor_report, source_bundle)
    selection_report = probe_selection(args, release)
    receipt = None
    if args.stage_only:
        announce('stage-only: service left untouched')
    else:
        receipt = activate(args, release, thor_report, selection_report)
    return {'ok': True, 'release': release, 'repaired': True,
            'repair': {'verified': report['verified'], 'fetched': report['fetched'],
                       'files': report['files'], 'seconds': report['seconds']},
            'bundle': thor_report, 'selection': selection_report['selection'],
            'activated': receipt is not None, 'receipt': receipt}


# ----------------------------------------------------------------------- cli

def parse_arguments(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--checkpoint',
                        help='absolute checkpoint directory on the exporting host')
    parser.add_argument('--release-name', help='release directory name; derived from the path')
    parser.add_argument('--thor-root', required=True,
                        help='absolute Thor deployment root (contains releases/ and tools/)')
    parser.add_argument('--thor-host', default=DEFAULT_THOR_HOST)
    parser.add_argument('--h100-host', default=DEFAULT_H100_HOST)
    parser.add_argument('--local-training-repo', default=DEFAULT_LOCAL_TRAINING_REPO)
    parser.add_argument('--training-source', default=DEFAULT_TRAINING_SOURCE,
                        help='training checkout on the exporting host (exported from here)')
    parser.add_argument('--no-sync-source', dest='sync_source', action='store_false',
                        help='skip the rsync of src/ and configs/ to the exporting host')
    parser.add_argument('--export-python', default=DEFAULT_EXPORT_PYTHON,
                        help='interpreter on the exporting host that has torch and oss2')
    parser.add_argument('--work-root', default=DEFAULT_WORK_ROOT,
                        help='scratch root on the exporting host; removed after success')
    parser.add_argument('--keep-work', action='store_true',
                        help='keep the exported bundle on the exporting host')
    parser.add_argument('--model-config', help='model config yaml; default from the checkpoint')
    parser.add_argument('--adapter-source', help='exporter revision; default is local git HEAD')
    parser.add_argument('--allow-dirty-exporter', action='store_true',
                        help='allow uncommitted src/ or configs/ and record --adapter-dirty')
    parser.add_argument('--allow-dirty-training-source',
                        help='asset identity (SHA-256) approving a dirty training checkpoint')
    parser.add_argument('--oss-auth-file', default=DEFAULT_OSS_AUTH,
                        help='credential file on the exporting host (values are never printed)')
    parser.add_argument('--bucket', default=DEFAULT_OSS_BUCKET)
    parser.add_argument('--prefix', default=DEFAULT_OSS_PREFIX)
    parser.add_argument('--endpoint-internal', default=DEFAULT_INTERNAL_ENDPOINT)
    parser.add_argument('--endpoint-public', default=DEFAULT_PUBLIC_ENDPOINT)
    parser.add_argument('--stage-only', action='store_true',
                        help='pull and verify the release but leave systemd untouched')
    parser.add_argument('--activate-only', action='store_true',
                        help='reuse a release already on Thor: verify it and switch the '
                             'service, without exporting, uploading or pulling again')
    parser.add_argument('--repair-release', action='store_true',
                        help='complete an existing Thor release: verify every file against OSS '
                             'and fetch only the missing or corrupted ones, then activate')
    parser.add_argument('--no-smoke', action='store_true',
                        help='skip the recorded-input smoke after activation')
    parser.add_argument('--replace-unit', action='store_true',
                        help='replace a host unit that drifted from deploy/md_wla-thor.service')
    parser.add_argument('--allow-missing-episodes',
                        help='statistics hash that waives missing train_source_episode_ids')
    parser.add_argument('--activate-timeout', type=float, default=300.0)
    parser.add_argument('--operation-timeout', type=float, default=180.0)
    parser.add_argument('--transfer-timeout', type=float, default=7200.0)
    parser.add_argument('--rollback', action='store_true',
                        help='restore --bundle/--model-path and restart the service')
    parser.add_argument('--bundle', help='rollback target bundle')
    parser.add_argument('--model-path', help='backbone directory to serve with the release')
    parser.add_argument('--dry-run', action='store_true',
                        help='print the resolved plan without touching any host')
    args = parser.parse_args(argv)

    if not Path(args.thor_root).is_absolute():
        parser.error('--thor-root must be absolute')
    if not os.path.isabs(args.work_root):
        parser.error('--work-root must be absolute')
    if not args.rollback:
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
    return args


def main(argv=None):
    args = parse_arguments(argv)
    try:
        if args.dry_run:
            release = derive_release_name(args.checkpoint, args.release_name)
            try:
                source = git_state(args.local_training_repo)
            except RelayError as error:
                source = {'commit': None, 'dirty': None, 'error': str(error)}
            print(json.dumps({'release': release,
                              'work_dir': posixpath.join(args.work_root.rstrip('/'), release),
                              'thor_target': posixpath.join(args.thor_root, 'releases', release),
                              'adapter_source': args.adapter_source or source['commit'],
                              'source_dirty': source['dirty'],
                              'sync_source': args.sync_source,
                              'activate': not args.stage_only}, indent=2))
            return 0
        report = rollback(args) if args.rollback else deploy(args)
    except RelayError as error:
        print(json.dumps({'ok': False, 'stage': error.stage, 'error': str(error),
                          'details': error.details}, indent=2, sort_keys=True))
        return 2
    print(json.dumps(report, indent=2, sort_keys=True, default=str))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
