#!/usr/bin/env python3
"""Authenticate copied Qwen bytes against fixed public HTTPS revision metadata.

Publishes the runtime's local tree metadata only AFTER all copied payloads match
upstream Git blob/LFS content identities. No model, torch, GPU or remote write.
"""
import argparse
import datetime
import hashlib
import json
from pathlib import Path, PurePosixPath
import urllib.request

REPO = 'Qwen/Qwen3.5-4B'
REVISION = '851bf6e806efd8d0a36b00ddf55e13ccb7b8cd0a'
URL = f'https://huggingface.co/api/models/{REPO}/revision/{REVISION}?blobs=true'


def checked_path(base, name):
    relative = PurePosixPath(name)
    if not isinstance(name, str) or not name or relative.is_absolute() or '..' in relative.parts or '\\' in name:
        raise ValueError('Unsafe upstream path')
    path = base / relative
    if path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to(base.resolve()):
        raise ValueError(f'Missing/unsafe local payload: {name}')
    return path


def content_ids(path):
    before = path.stat()
    digest = hashlib.sha256()
    blob = hashlib.sha1(f'blob {before.st_size}\0'.encode())
    with path.open('rb') as handle:
        while chunk := handle.read(8 * 1024 * 1024):
            digest.update(chunk)
            blob.update(chunk)
    after = path.stat()
    if (before.st_size, before.st_mtime_ns, before.st_ino) != (after.st_size, after.st_mtime_ns, after.st_ino):
        raise ValueError('Payload changed during authentication')
    return {'bytes': before.st_size, 'sha256': digest.hexdigest(), 'git_blob_sha1': blob.hexdigest()}


def verify_public_metadata(metadata, transfer, base):
    if metadata.get('sha') != REVISION or metadata.get('id') != REPO:
        raise ValueError('Upstream repository/revision mismatch')
    if transfer.get('all_files_match_pinned_hashes') is not True:
        raise ValueError('Pinned transfer receipt did not pass')
    entries = {}
    for row in metadata.get('siblings', []):
        name = row['rfilename']
        if name in entries:
            raise ValueError('Duplicate upstream file')
        entries[name] = row
    files, verified = {}, {}
    for name, pinned in transfer['files'].items():
        path = checked_path(base, name)
        upstream = entries.get(name)
        if not upstream or type(upstream.get('size')) is not int:
            raise ValueError(f'Missing upstream file metadata: {name}')
        blob = upstream.get('blobId')
        if not isinstance(blob, str) or len(blob) != 40 or any(c not in '0123456789abcdef' for c in blob):
            raise ValueError(f'Missing/invalid upstream blob identity: {name}')
        actual = content_ids(path)
        if actual['bytes'] != pinned['bytes'] or actual['sha256'] != pinned['sha256']:
            raise ValueError(f'Pinned transfer bytes changed: {name}')
        record = {'size': upstream['size'], 'blob_id': blob}
        lfs = upstream.get('lfs')
        if lfs:
            if actual['sha256'] != lfs.get('sha256') or actual['bytes'] != lfs.get('size'):
                raise ValueError(f'Upstream LFS identity mismatch: {name}')
            record.update(lfs_sha256=lfs['sha256'], lfs_size=lfs['size'])
            method = 'upstream_LFS_sha256'
        else:
            if actual['git_blob_sha1'] != blob or actual['bytes'] != upstream['size']:
                raise ValueError(f'Upstream Git blob identity mismatch: {name}')
            method = 'upstream_Git_blob_sha1'
        files[name] = record
        verified[name] = {**actual, 'method': method, 'passed': True}
    return {'format_version': 1, 'repo_id': REPO, 'revision': REVISION, 'files': files}, verified


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--backbone', type=Path, required=True)
    p.add_argument('--transfer', type=Path, required=True)
    p.add_argument('--output', type=Path, required=True)
    a = p.parse_args()
    a.output.mkdir(parents=True, exist_ok=False)
    receipt = {'schema': 'wla.deploy.backbone_upstream_authentication.v1', 'passed': False,
               'repository': REPO, 'revision': REVISION, 'metadata_url': URL,
               'started_at': datetime.datetime.now(datetime.timezone.utc).isoformat(),
               'robot_control': False, 'GPU_used': False, 'remote_files_modified': False,
               'scope': 'public_HF_HTTPS_API_revision_and_all_copied_payload_content_ids; not_signed_publisher_attestation'}
    try:
        with urllib.request.urlopen(URL, timeout=45) as response:
            raw = response.read(4 * 1024 * 1024 + 1)
        if len(raw) > 4 * 1024 * 1024:
            raise ValueError('Upstream metadata exceeds 4 MiB limit')
        with (a.output / 'upstream-response.json').open('xb') as handle:
            handle.write(raw)
        transfer_bytes = a.transfer.read_bytes()
        tree, verified = verify_public_metadata(json.loads(raw), json.loads(transfer_bytes), a.backbone)
        tree_path = a.backbone / '.cache/huggingface/trees' / (REVISION + '.json')
        payload = (json.dumps(tree, indent=2, sort_keys=True) + '\n').encode()
        # Existing evidence is never replaced. A retry may reuse only identical
        # authenticated metadata; changing backbone content requires a new run.
        tree_path.parent.mkdir(parents=True, exist_ok=True)
        if tree_path.exists():
            if tree_path.is_symlink() or tree_path.read_bytes() != payload:
                raise ValueError('Existing runtime tree metadata differs')
        else:
            with tree_path.open('xb') as handle:
                handle.write(payload)
        receipt.update(passed=True, files=verified, files_verified=len(verified),
                       upstream_response_sha256=hashlib.sha256(raw).hexdigest(),
                       transfer_receipt_sha256=hashlib.sha256(transfer_bytes).hexdigest(),
                       runtime_tree=str(tree_path.resolve()), runtime_tree_sha256=hashlib.sha256(payload).hexdigest())
    except BaseException as exc:
        receipt['error'] = f'{type(exc).__name__}: {exc}'
    receipt['finished_at'] = datetime.datetime.now(datetime.timezone.utc).isoformat()
    with (a.output / 'receipt.json').open('x') as handle:
        json.dump(receipt, handle, indent=2)
        handle.write('\n')
    print(json.dumps(receipt), flush=True)
    return 0 if receipt['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
