#!/usr/bin/env python3
"""Uploading half of the OSS model relay: runs on a host inside the OSS region.

The Aliyun VPC host reads the exported bundle from its own CPFS/NAS mount and
uploads it over the internal endpoint, which is an order of magnitude faster
than any public leg. Only this host needs ``oss2``; the Thor side verifies the
result with the standard library.

Request (one JSON object on stdin)::

    {"bundle_dir": "/root/md_wla_relay/<stamp>/<release>/bundle",
     "release": "md_wla-revo2-job76639-step540",
     "bucket": "md-ai-kit-train-sh",
     "endpoint": "https://oss-cn-shanghai-internal.aliyuncs.com",
     "prefix": "models/thor_relay",
     "auth_file": "/data/nas_ray/home/sia.luo/.oss-genrobot/auth.json",
     "checkpoint": "/data/nas_ray/.../checkpoints/step-540",
     "model_config": "/data/nas_ray/.../configs/model/qwen35_4b.yaml",
     "code": {"commit": "...", "dirty": false},
     "export_command": ["..."],
     "training_revisions": {"source": "...", "backbone": "...", "source_dirty": false}}

Report (one JSON object on stdout). File progress goes to stderr.

The manifest object is written last: its presence is what tells Thor that the
upload finished. Every local file is re-hashed against the bundle's own
``bundle.json`` before it is uploaded, so a corrupted export never reaches OSS.
An object whose size already matches is skipped, which makes a rerun resume.
"""
from __future__ import annotations

import datetime
import hashlib
import json
from pathlib import Path
import sys
import time

MANIFEST_SCHEMA = 'wla.deploy.relay_manifest.v1'
MANIFEST_NAME = 'relay-manifest.json'
BUNDLE_DIRECTORY = 'bundle'
CHUNK_BYTES = 8 * 1024 * 1024
PART_BYTES = 16 * 1024 * 1024
UPLOAD_THREADS = 4
LARGE_OBJECT_BYTES = 10 * 1024 * 1024


def load_auth(auth_file):
    """Read the shared credential file; the values are never printed."""
    location = str(auth_file)
    payload = json.loads(Path(location).read_text(encoding='utf-8'))
    access_key_id = payload.get('access_key_id')
    access_key_secret = payload.get('access_key_secret')
    if not isinstance(access_key_id, str) or not access_key_id:
        raise ValueError('auth file has no access_key_id: ' + location)
    if not isinstance(access_key_secret, str) or not access_key_secret:
        raise ValueError('auth file has no access_key_secret: ' + location)
    return {'access_key_id': access_key_id, 'access_key_secret': access_key_secret}


def file_sha256(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as stream:
        while True:
            block = stream.read(CHUNK_BYTES)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


def bundle_files(bundle_dir):
    """Return every file of the bundle, including ``bundle.json`` itself.

    ``bundle.json`` lists the other files but is not listed by itself, and every
    consumer refuses a bundle without it, so the relay has to carry it too.
    """
    manifest_path = bundle_dir / 'bundle.json'
    raw_manifest = manifest_path.read_bytes()
    manifest = json.loads(raw_manifest)
    files = manifest.get('files')
    if not isinstance(files, dict) or not files:
        raise ValueError('bundle.json lists no files')
    records = {}
    for name, record in sorted(files.items()):
        if not isinstance(record, dict) or set(record) != {'bytes', 'sha256'}:
            raise ValueError('unsupported bundle asset record: ' + name)
        if type(record['bytes']) is not int or record['bytes'] <= 0:
            raise ValueError('invalid bundle asset size: ' + name)
        records[name] = {'bytes': record['bytes'], 'sha256': record['sha256']}
    present = {item.relative_to(bundle_dir).as_posix()
               for item in bundle_dir.rglob('*') if item.is_file()}
    expected = set(records) | {'bundle.json'}
    if present != expected:
        raise ValueError('bundle directory does not match bundle.json: missing=%s unlisted=%s'
                         % (sorted(expected - present), sorted(present - expected)))
    records['bundle.json'] = {'bytes': len(raw_manifest),
                              'sha256': hashlib.sha256(raw_manifest).hexdigest()}
    return manifest, records


def build_manifest(request, bundle_manifest, records):
    return {
        'schema': MANIFEST_SCHEMA,
        'release': request['release'],
        'created_at': datetime.datetime.now(datetime.timezone.utc).isoformat(),
        'bundle_schema': bundle_manifest.get('schema'),
        'bundle_id_source': 'bundle/bundle.json',
        'checkpoint': request['checkpoint'],
        'model_config': request['model_config'],
        'code_commit': request['code']['commit'],
        'code_dirty': request['code']['dirty'],
        'adapter_source': bundle_manifest.get('adapter_source'),
        'adapter_dirty': bundle_manifest.get('adapter_dirty'),
        'training_revisions': request.get('training_revisions'),
        'export_command': request.get('export_command'),
        'storage': {'bucket': request['bucket'], 'endpoint': request['endpoint'],
                    'prefix': request['prefix'], 'release': request['release']},
        'files': [{'path': name, 'bytes': record['bytes'], 'sha256': record['sha256']}
                  for name, record in sorted(records.items())],
    }


def object_key(prefix, release, relative):
    return '%s/%s/%s/%s' % (prefix.strip('/'), release, BUNDLE_DIRECTORY, relative)


def manifest_key(prefix, release):
    return '%s/%s/%s' % (prefix.strip('/'), release, MANIFEST_NAME)


def upload(bucket, local_path, key, size):
    import oss2

    try:
        head = bucket.head_object(key)
    except oss2.exceptions.NoSuchKey:
        head = None
    except oss2.exceptions.NotFound:
        head = None
    if head is not None and head.content_length == size:
        return 'skipped'

    name = str(local_path).rsplit('/', 1)[-1]
    reported = [0]

    def report_progress(consumed_bytes, total_bytes):
        # One 22 GB object uploads in silence for minutes; report every 2 GB.
        if consumed_bytes - reported[0] >= 2 * 1024 * 1024 * 1024 or consumed_bytes >= total_bytes:
            reported[0] = consumed_bytes
            print('  %s %.1f/%.1f GB' % (name, consumed_bytes / 1e9, total_bytes / 1e9),
                  file=sys.stderr, flush=True)

    if size >= LARGE_OBJECT_BYTES:
        oss2.resumable_upload(bucket, key, str(local_path),
                              num_threads=UPLOAD_THREADS, part_size=PART_BYTES,
                              progress_callback=report_progress)
    else:
        bucket.put_object_from_file(key, str(local_path))
    return 'uploaded'


def run(request):
    import oss2

    bundle_dir = Path(request['bundle_dir'])
    if not bundle_dir.is_dir():
        raise ValueError('bundle directory does not exist: ' + str(bundle_dir))
    credentials = load_auth(request['auth_file'])
    bundle_manifest, records = bundle_files(bundle_dir)
    service = oss2.Auth(credentials['access_key_id'], credentials['access_key_secret'])
    bucket = oss2.Bucket(service, request['endpoint'], request['bucket'])

    started = time.time()
    uploaded = skipped = 0
    uploaded_bytes = 0
    for name, record in sorted(records.items(), key=lambda item: -item[1]['bytes']):
        local_path = bundle_dir / name
        observed = file_sha256(local_path)
        if observed != record['sha256']:
            raise ValueError('exported file does not match bundle.json: ' + name)
        outcome = upload(bucket, local_path, object_key(request['prefix'], request['release'], name),
                         record['bytes'])
        uploaded += outcome == 'uploaded'
        skipped += outcome == 'skipped'
        uploaded_bytes += record['bytes'] if outcome == 'uploaded' else 0
        print('%s %s (%d bytes)' % (outcome, name, record['bytes']), file=sys.stderr, flush=True)

    manifest = build_manifest(request, bundle_manifest, records)
    payload = (json.dumps(manifest, indent=2, sort_keys=True, allow_nan=False) + '\n').encode('utf-8')
    target = manifest_key(request['prefix'], request['release'])
    bucket.put_object(target, payload)
    print('uploaded %s (manifest, %d bytes)' % (target, len(payload)),
          file=sys.stderr, flush=True)
    return {'ok': True, 'release': request['release'],
            'manifest_key': target, 'manifest_bytes': len(payload),
            'files': len(records), 'uploaded': uploaded, 'skipped': skipped,
            'uploaded_bytes': uploaded_bytes,
            'total_bytes': sum(record['bytes'] for record in records.values()),
            'bucket': request['bucket'], 'endpoint': request['endpoint'],
            'prefix': request['prefix'],
            'seconds': round(time.time() - started, 3),
            'bundle_schema': bundle_manifest.get('schema'),
            'adapter_source': bundle_manifest.get('adapter_source')}


def main():
    try:
        request = json.load(sys.stdin)
        if not isinstance(request, dict):
            raise ValueError('request must be a JSON object')
        for field in ('bundle_dir', 'release', 'bucket', 'endpoint', 'prefix', 'auth_file',
                      'checkpoint', 'model_config'):
            if not isinstance(request.get(field), str) or not request[field]:
                raise ValueError('request requires a non-empty ' + field)
        if not isinstance(request.get('code'), dict):
            raise ValueError('request requires a code record')
        report = run(request)
    except Exception as error:  # noqa: BLE001 - the caller parses one JSON report
        print(json.dumps({'ok': False, 'error': type(error).__name__ + ': ' + str(error)}))
        return 1
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
