"""Synthetic upstream backbone metadata tests; never network or GPU."""
import copy
import hashlib
import importlib.util
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / 'scripts/authenticate_job61877_backbone.py'
spec = importlib.util.spec_from_file_location('authenticate_job61877_backbone', SCRIPT)
backbone = importlib.util.module_from_spec(spec)
spec.loader.exec_module(backbone)


@pytest.fixture
def assets(tmp_path):
    data = b'synthetic only'
    (tmp_path / 'config.json').write_bytes(data)
    sha = hashlib.sha256(data).hexdigest()
    blob = hashlib.sha1(f'blob {len(data)}\0'.encode() + data).hexdigest()
    transfer = {'all_files_match_pinned_hashes': True,
                'files': {'config.json': {'bytes': len(data), 'sha256': sha}}}
    metadata = {'sha': backbone.REVISION, 'id': backbone.REPO,
                'siblings': [{'rfilename': 'config.json', 'size': len(data), 'blobId': blob}]}
    return tmp_path, transfer, metadata


def test_git_content_identity_verified(assets):
    base, transfer, metadata = assets
    tree, verified = backbone.verify_public_metadata(metadata, transfer, base)
    assert tree['revision'] == backbone.REVISION
    assert verified['config.json']['method'] == 'upstream_Git_blob_sha1'


def test_lfs_content_identity_verified(assets):
    base, transfer, metadata = assets
    row = metadata['siblings'][0]
    row['lfs'] = {'sha256': transfer['files']['config.json']['sha256'], 'size': row['size']}
    tree, verified = backbone.verify_public_metadata(metadata, transfer, base)
    assert verified['config.json']['method'] == 'upstream_LFS_sha256'
    assert tree['files']['config.json']['lfs_sha256'] == row['lfs']['sha256']


@pytest.mark.parametrize('mutation', ['revision', 'repo', 'missing', 'duplicate', 'blob', 'size', 'local', 'transfer', 'lfs'])
def test_upstream_or_local_mismatch_rejected(assets, mutation):
    base, transfer, metadata = assets
    if mutation == 'revision':
        metadata['sha'] = 'f' * 40
    elif mutation == 'repo':
        metadata['id'] = 'other/repo'
    elif mutation == 'missing':
        metadata['siblings'] = []
    elif mutation == 'duplicate':
        metadata['siblings'].append(copy.deepcopy(metadata['siblings'][0]))
    elif mutation == 'blob':
        metadata['siblings'][0]['blobId'] = 'f' * 40
    elif mutation == 'size':
        metadata['siblings'][0]['size'] += 1
    elif mutation == 'local':
        (base / 'config.json').write_bytes(b'changed')
    elif mutation == 'transfer':
        transfer['all_files_match_pinned_hashes'] = False
    elif mutation == 'lfs':
        metadata['siblings'][0]['lfs'] = {'sha256': 'f' * 64, 'size': 14}
    with pytest.raises(ValueError):
        backbone.verify_public_metadata(metadata, transfer, base)
    assert not (base / '.cache').exists()


@pytest.mark.parametrize('name', ['../escape', '/absolute', 'a\\b'])
def test_unsafe_path_rejected(tmp_path, name):
    with pytest.raises(ValueError):
        backbone.checked_path(tmp_path, name)


def test_symlink_rejected(tmp_path):
    (tmp_path / 'real').write_bytes(b'x')
    (tmp_path / 'config.json').symlink_to(tmp_path / 'real')
    with pytest.raises(ValueError):
        backbone.checked_path(tmp_path, 'config.json')
