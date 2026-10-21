"""Verify the local G1 archive without importing any robot runtime."""
import hashlib
import json
from pathlib import Path


def verify(root):
    manifest = json.loads((root / 'archive-manifest.json').read_text())
    for name, expected in manifest['files'].items():
        path = root / name
        path.resolve().relative_to(root.resolve())
        if path.is_symlink() or not path.is_file():
            raise ValueError('missing or linked archive file: ' + name)
        digest = hashlib.sha256()
        with path.open('rb') as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b''):
                digest.update(chunk)
        if path.stat().st_size != expected['bytes'] or digest.hexdigest() != expected['sha256']:
            raise ValueError('archive mismatch: ' + name)
    print('ARCHIVE_VERIFIED files=' + str(len(manifest['files'])))
    return manifest


if __name__ == '__main__':
    verify(Path(__file__).resolve().parent)
