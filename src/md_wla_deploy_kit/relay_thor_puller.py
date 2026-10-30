#!/usr/bin/env python3
"""Thor half of the OSS model relay: Python standard library only.

The Thor deployment hosts carry a frozen runtime without an OSS SDK, so this
program signs OSS V1 requests itself, resumes partial downloads with HTTP range
requests and verifies every object against the checksum manifest that the
uploading host wrote last. It never writes outside
``<root>/releases/<release>`` and never overwrites an existing release.

Request (one JSON object on stdin)::

    {"mode": "preflight" | "pull",
     "root": "/abs/deployment/root",
     "release": "md_wla-revo2-job76639-step540",
     "bucket": "md-ai-kit-train-sh",
     "endpoint": "https://oss-cn-shanghai.aliyuncs.com",
     "prefix": "models/thor_relay",
     "credentials": {"access_key_id": "...", "access_key_secret": "..."},
     "expected_bytes": 22042529000}

Report (one JSON object on stdout). Progress and retries go to stderr.

``preflight`` performs no network access and no writes: it validates the target
path and compares free space against ``expected_bytes``. ``manifest`` only proves
credentials, addressing and the manifest itself (no writes, no payload).
``repair`` completes an existing release that is missing or has a corrupted file
(only the affected files are transferred). ``pull`` fetches the manifest, downloads into
``<root>/releases/.relay-partial/<release>`` (so an interrupted run resumes),
verifies size and SHA-256 per file, then renames the staging directory into
place atomically.
"""
from __future__ import annotations

import base64
import email.utils
import hashlib
import hmac
import http.client
import json
import os
from pathlib import Path
import sys
import time
import urllib.parse

MANIFEST_SCHEMA = 'wla.deploy.relay_manifest.v1'
MANIFEST_NAME = 'relay-manifest.json'
BUNDLE_DIRECTORY = 'bundle'
PARTIAL_DIRECTORY = '.relay-partial'
CHUNK_BYTES = 4 * 1024 * 1024
PROGRESS_STEP_BYTES = 1024 * 1024 * 1024
RESUME_ATTEMPTS = 5
FREE_SPACE_HEADROOM = 1.02
MINIMUM_HEADROOM_BYTES = 512 * 1024 * 1024
CONNECTION_TIMEOUT_SECONDS = 120


def endpoint_parts(endpoint):
    """Split an OSS endpoint URL into (scheme, host, port)."""
    parts = urllib.parse.urlsplit(endpoint)
    if parts.scheme not in ('https', 'http') or not parts.hostname:
        raise ValueError('endpoint must be an http(s) URL with a host: ' + repr(endpoint))
    default_port = 443 if parts.scheme == 'https' else 80
    return parts.scheme, parts.hostname, parts.port or default_port


def canonical_string(verb, bucket, key, date):
    """OSS V1 string-to-sign: VERB, Content-MD5, Content-Type, Date, resource."""
    return '\n'.join((verb, '', '', date, '/' + bucket + '/' + key))


def sign_headers(credentials, verb, bucket, key):
    date = email.utils.formatdate(usegmt=True)
    digest = hmac.new(credentials['access_key_secret'].encode('utf-8'),
                      canonical_string(verb, bucket, key, date).encode('utf-8'),
                      hashlib.sha1).digest()
    return {'Date': date,
            'Authorization': 'OSS ' + credentials['access_key_id'] + ':' +
                             base64.b64encode(digest).decode('ascii')}


def object_url_path(key):
    return '/' + key.lstrip('/')


def object_host(endpoint, bucket):
    """Address the bucket by its third-level domain.

    Aliyun refuses path-style requests on a bucket endpoint
    (``SecondLevelDomainForbidden``), so ``<bucket>.<endpoint-host>`` is required
    even though the V1 signature still canonicalises to ``/bucket/key``.
    """
    scheme, host, port = endpoint_parts(endpoint)
    if host.startswith(bucket + '.'):
        return scheme, host, port
    return scheme, bucket + '.' + host, port


def open_object(credentials, endpoint, bucket, key, *, verb='GET', range_start=None):
    """Open a signed request; the caller owns the connection and the response."""
    scheme, host, port = object_host(endpoint, bucket)
    connection_class = http.client.HTTPSConnection if scheme == 'https' else http.client.HTTPConnection
    connection = connection_class(host, port, timeout=CONNECTION_TIMEOUT_SECONDS)
    headers = sign_headers(credentials, verb, bucket, key)
    if range_start is not None:
        headers['Range'] = 'bytes=%d-' % range_start
    try:
        connection.request(verb, object_url_path(key), headers=headers)
        response = connection.getresponse()
    except BaseException:
        connection.close()
        raise
    if response.status not in (200, 206):
        detail = response.read(2048).decode('utf-8', 'replace')
        connection.close()
        raise ValueError('OSS %s %s/%s answered %d: %s'
                         % (verb, bucket, key, response.status, detail.strip()))
    return connection, response


def fetch_bytes(credentials, endpoint, bucket, key):
    connection, response = open_object(credentials, endpoint, bucket, key)
    try:
        return response.read()
    finally:
        connection.close()


def file_sha256(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as stream:
        while True:
            block = stream.read(CHUNK_BYTES)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


def free_bytes(path):
    info = os.statvfs(str(path))
    return info.f_bavail * info.f_frsize


def required_bytes(expected_bytes):
    return int(expected_bytes * FREE_SPACE_HEADROOM) + MINIMUM_HEADROOM_BYTES


def safe_relative_path(name):
    """Accept only a plain relative path that stays inside the release root."""
    if not isinstance(name, str) or not name:
        raise ValueError('manifest path must be a non-empty string')
    if '\\' in name or name.startswith('/'):
        raise ValueError('manifest path must be relative with forward slashes: ' + name)
    parts = name.split('/')
    if any(part in ('', '.', '..') for part in parts):
        raise ValueError('manifest path escapes the release root: ' + name)
    return Path(*parts)


def validate_root(root):
    path = Path(root)
    if not path.is_absolute() or '..' in path.parts or str(path) != os.path.normpath(str(path)):
        raise ValueError('root must be an absolute normalized path: ' + repr(root))
    if not path.is_dir():
        raise ValueError('root does not exist: ' + str(path))
    return path


def validate_release(release):
    if not isinstance(release, str) or not release:
        raise ValueError('release must be a non-empty string')
    if release.startswith('.') or '/' in release or '\\' in release or release.strip() != release:
        raise ValueError('release must be a plain directory name: ' + repr(release))
    return release


def validate_request(request):
    if not isinstance(request, dict):
        raise ValueError('request must be a JSON object')
    mode = request.get('mode')
    if mode not in ('preflight', 'manifest', 'pull', 'repair'):
        raise ValueError('mode must be preflight, manifest, pull or repair')
    expected = request.get('expected_bytes')
    if type(expected) is not int or expected <= 0:
        raise ValueError('expected_bytes must be a positive integer')
    context = {'mode': mode, 'root': validate_root(request['root']),
               'release': validate_release(request['release']),
               'expected_bytes': expected}
    if mode in ('manifest', 'pull', 'repair'):
        credentials = request.get('credentials')
        if (not isinstance(credentials, dict)
                or not isinstance(credentials.get('access_key_id'), str)
                or not isinstance(credentials.get('access_key_secret'), str)
                or not credentials['access_key_id'] or not credentials['access_key_secret']):
            raise ValueError('credentials with access_key_id and access_key_secret are required')
        for field in ('bucket', 'endpoint', 'prefix'):
            if not isinstance(request.get(field), str) or not request[field]:
                raise ValueError('pull requires a non-empty ' + field)
        context.update({'credentials': credentials, 'bucket': request['bucket'],
                        'endpoint': request['endpoint'],
                        'prefix': request['prefix'].strip('/')})
    context['releases'] = context['root'] / 'releases'
    context['target'] = context['releases'] / context['release']
    return context


def preflight(context):
    if not context['releases'].is_dir():
        raise ValueError('releases directory is missing: ' + str(context['releases']))
    if context['target'].exists() or context['target'].is_symlink():
        raise ValueError('release already exists and is never overwritten: ' + str(context['target']))
    available = free_bytes(context['releases'])
    needed = required_bytes(context['expected_bytes'])
    report = {'ok': available >= needed, 'mode': 'preflight',
              'release': context['release'], 'target': str(context['target']),
              'free_bytes': available, 'required_bytes': needed,
              'expected_bytes': context['expected_bytes']}
    if available < needed:
        report['refusal'] = ('insufficient free space: %d bytes available, %d bytes required; '
                             'remove an unused release first' % (available, needed))
    return report


def load_manifest(context):
    key = '%s/%s/%s' % (context['prefix'], context['release'], MANIFEST_NAME)
    raw = fetch_bytes(context['credentials'], context['endpoint'], context['bucket'], key)
    manifest = json.loads(raw.decode('utf-8'))
    if manifest.get('schema') != MANIFEST_SCHEMA:
        raise ValueError('unexpected manifest schema: %r' % (manifest.get('schema'),))
    if manifest.get('release') != context['release']:
        raise ValueError('manifest release %r does not match %r'
                         % (manifest.get('release'), context['release']))
    entries = manifest.get('files')
    if not isinstance(entries, list) or not entries:
        raise ValueError('manifest lists no files')
    total = 0
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError('manifest entry must be an object')
        safe_relative_path(entry.get('path'))
        if type(entry.get('bytes')) is not int or entry['bytes'] <= 0:
            raise ValueError('manifest entry has an invalid size: %r' % (entry.get('path'),))
        digest = entry.get('sha256')
        if not isinstance(digest, str) or len(digest) != 64:
            raise ValueError('manifest entry has an invalid sha256: %r' % (entry.get('path'),))
        total += entry['bytes']
    return manifest, total, key


def stream_object(context, key, destination, offset, expected_bytes):
    connection, response = open_object(context['credentials'], context['endpoint'],
                                       context['bucket'], key, range_start=offset or None)
    try:
        mode = 'ab' if offset and response.status == 206 else 'wb'
        if mode == 'wb':
            offset = 0
        written = offset
        reported = offset
        name = key.rsplit('/', 1)[-1]
        with open(destination, mode) as stream:
            while True:
                block = response.read(CHUNK_BYTES)
                if not block:
                    break
                stream.write(block)
                written += len(block)
                # One 22 GB object would otherwise look frozen for half an hour.
                if written - reported >= PROGRESS_STEP_BYTES:
                    reported = written
                    print('  %s %.1f/%.1f GB' % (name, written / 1e9, expected_bytes / 1e9),
                          file=sys.stderr, flush=True)
        if written != expected_bytes:
            raise ValueError('short read for %s: %d of %d bytes'
                             % (key, written, expected_bytes))
    finally:
        connection.close()


def download_object(context, key, destination, expected_bytes, expected_sha256):
    destination.parent.mkdir(parents=True, exist_ok=True)
    last_error = None
    for attempt in range(1, RESUME_ATTEMPTS + 1):
        offset = destination.stat().st_size if destination.exists() else 0
        if offset > expected_bytes:
            destination.unlink()
            offset = 0
        if offset == expected_bytes:
            break
        try:
            stream_object(context, key, destination, offset, expected_bytes)
            last_error = None
            break
        except (OSError, http.client.HTTPException, ValueError) as error:
            last_error = error
            print('retry %d/%d %s: %s' % (attempt, RESUME_ATTEMPTS, key, error),
                  file=sys.stderr, flush=True)
            time.sleep(min(2 ** attempt, 30))
    if last_error is not None:
        raise ValueError('download failed for %s: %s' % (key, last_error))
    observed = file_sha256(destination)
    if observed != expected_sha256:
        destination.unlink()
        raise ValueError('checksum mismatch for %s: expected %s observed %s'
                         % (key, expected_sha256, observed))


def pull(context):
    report = preflight(context)
    if not report['ok']:
        return report
    manifest, total, manifest_key = load_manifest(context)
    report['expected_bytes'] = total
    report['required_bytes'] = required_bytes(total)
    report['free_bytes'] = free_bytes(context['releases'])
    if report['free_bytes'] < report['required_bytes']:
        report['ok'] = False
        report['refusal'] = ('insufficient free space: %d bytes available, %d bytes required; '
                             'remove an unused release first'
                             % (report['free_bytes'], report['required_bytes']))
        return report

    staging = context['releases'] / PARTIAL_DIRECTORY / context['release']
    staging.mkdir(parents=True, exist_ok=True)
    started = time.time()
    downloaded = 0
    for entry in sorted(manifest['files'], key=lambda item: -item['bytes']):
        relative = safe_relative_path(entry['path'])
        key = '%s/%s/%s/%s' % (context['prefix'], context['release'],
                               BUNDLE_DIRECTORY, relative.as_posix())
        destination = staging / BUNDLE_DIRECTORY / relative
        already = destination.stat().st_size if destination.exists() else 0
        print('%s %s (%d bytes)%s' % ('verify' if already == entry['bytes'] else 'pull',
                                      relative.as_posix(), entry['bytes'],
                                      '' if not already else ' resumed_from=%d' % already),
              file=sys.stderr, flush=True)
        download_object(context, key, destination, entry['bytes'], entry['sha256'])
        downloaded += entry['bytes']

    (staging / MANIFEST_NAME).write_text(
        json.dumps(manifest, indent=2, sort_keys=True, allow_nan=False) + '\n', encoding='utf-8')
    if context['target'].exists() or context['target'].is_symlink():
        raise ValueError('release appeared during download and is never overwritten: '
                         + str(context['target']))
    os.rename(staging, context['target'])
    try:
        (context['releases'] / PARTIAL_DIRECTORY).rmdir()
    except OSError:
        pass
    report.update({'ok': True, 'mode': 'pull', 'target': str(context['target']),
                   'files': len(manifest['files']), 'bytes': downloaded,
                   'manifest_key': manifest_key,
                   'seconds': round(time.time() - started, 3),
                   'bundle_id_source': 'bundle/bundle.json'})
    return report


def describe_manifest(context):
    """Prove credentials, addressing and the manifest without touching the disk."""
    manifest, total, manifest_key = load_manifest(context)
    return {'ok': True, 'mode': 'manifest', 'release': context['release'],
            'manifest_key': manifest_key, 'files': len(manifest['files']),
            'bytes': total, 'bundle_schema': manifest.get('bundle_schema'),
            'checkpoint': manifest.get('checkpoint'),
            'adapter_source': manifest.get('adapter_source'),
            'created_at': manifest.get('created_at')}


def repair(context):
    """Complete an existing release by fetching only what is missing or corrupt."""
    target = context['target']
    if not target.is_dir():
        raise ValueError('repair needs an existing release directory: ' + str(target))
    manifest, total, manifest_key = load_manifest(context)
    bundle_root = target / BUNDLE_DIRECTORY
    started = time.time()
    fetched = 0
    verified = 0
    for entry in sorted(manifest['files'], key=lambda item: -item['bytes']):
        relative = safe_relative_path(entry['path'])
        destination = bundle_root / relative
        if destination.is_file() and destination.stat().st_size == entry['bytes']:
            if file_sha256(destination) == entry['sha256']:
                verified += 1
                continue
            destination.unlink()
        elif destination.exists():
            destination.unlink()
        key = '%s/%s/%s/%s' % (context['prefix'], context['release'],
                               BUNDLE_DIRECTORY, relative.as_posix())
        print('repair %s (%d bytes)' % (relative.as_posix(), entry['bytes']),
              file=sys.stderr, flush=True)
        download_object(context, key, destination, entry['bytes'], entry['sha256'])
        fetched += 1
    (target / MANIFEST_NAME).write_text(
        json.dumps(manifest, indent=2, sort_keys=True, allow_nan=False) + '\n', encoding='utf-8')
    return {'ok': True, 'mode': 'repair', 'release': context['release'],
            'target': str(target), 'files': len(manifest['files']),
            'verified': verified, 'fetched': fetched,
            'manifest_key': manifest_key,
            'seconds': round(time.time() - started, 3)}


def main():
    try:
        request = json.load(sys.stdin)
        context = validate_request(request)
        if context['mode'] == 'pull':
            report = pull(context)
        elif context['mode'] == 'repair':
            report = repair(context)
        elif context['mode'] == 'manifest':
            report = describe_manifest(context)
        else:
            report = preflight(context)
    except Exception as error:  # noqa: BLE001 - the caller parses one JSON report
        print(json.dumps({'ok': False, 'error': type(error).__name__ + ': ' + str(error)}))
        return 1
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0 if report.get('ok') else 1


if __name__ == '__main__':
    raise SystemExit(main())
