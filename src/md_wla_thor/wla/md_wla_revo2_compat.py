"""Explicit, identity-scoped approvals for the installed Revo2 deployment loader.

Two independent exceptions live here, and both are opt-in per process:

* missing episode provenance in a legacy normalization descriptor, bound to that
  descriptor's statistics hash;
* a checkpoint whose training working tree was dirty, bound to the complete
  deployment asset identity (revisions, codec, normalization and fingerprints).

Neither exception rewrites a checkpoint file, a hash, a statistic, a model
identity or a tensor. Both are refused unless the operator supplies the exact
identity in the environment variable, so an approval cannot silently transfer to
another checkpoint, data blend or codec.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import warnings

APPROVAL_ENVIRONMENT = 'MD_WLA_ALLOW_MISSING_REVO2_EPISODES'
SOURCE_APPROVAL_ENVIRONMENT = 'MD_WLA_ALLOW_DIRTY_REVO2_SOURCE'
SOURCE_ASSET_NAMES = ('resolved_config', 'revisions', 'codec', 'normalization', 'fingerprints')
METHOD = 'body_train_zscore_clip10_sdk_fixed_2x_minus1_fsq_identity'
LEGACY_KEYS = frozenset({
    'schema', 'mapping_id', 'method', 'split_hash', 'statistics_hash',
    'body_mean', 'body_std', 'train_rows', 'train_capture_sessions',
})


def revo2_source_identity(assets):
    """Hash five checkpoint asset documents exactly as md_wla identifies a contract.

    ``md_wla.deploy.revo2.contract.BundleContract.from_assets`` hashes
    ``canonical_json(assets)``; reproducing that value here means one 64-hex token
    covers the training source, backbone, codec, data blend and normalization
    together, so the approval applies to this checkpoint and to nothing else.
    """
    payload = json.dumps(assets, sort_keys=True, separators=(',', ':'), allow_nan=False)
    return hashlib.sha256(payload.encode()).hexdigest()


def dirty_source_approved(assets):
    """An approval applies to exactly one reviewed dirty-source asset identity."""
    approved_identity = os.environ.get(SOURCE_APPROVAL_ENVIRONMENT, '')
    if re.fullmatch(r'[0-9a-f]{64}', approved_identity) is None:
        return False
    revisions = assets.get('revisions') if type(assets) is dict else None
    if type(revisions) is not dict or revisions.get('source_dirty') is False:
        return False
    return revo2_source_identity(assets) == approved_identity


def enable_dirty_revo2_source():
    """Let the installed loader accept one reviewed dirty-source Revo2 checkpoint.

    Installed md_wla refuses ``revisions.source_dirty`` before it builds a
    contract, and the bundled revisions keep reporting the dirty training source:
    only the refusal for the approved identity is lifted, every other check
    (configuration, codec, fingerprints, statistics, bundle checksums, strict
    tensor loading) still runs unchanged.
    """
    if not os.environ.get(SOURCE_APPROVAL_ENVIRONMENT):
        return
    from md_wla.deploy.revo2 import contract

    original = contract.BundleContract.from_assets.__func__
    if getattr(original, '_dirty_revo2_source_compatibility', False):
        return

    def from_assets(cls, assets, *, bundle_id=None):
        if dirty_source_approved(assets):
            # Validate the same assets with the reviewed flag cleared. The stored
            # contract identity comes from bundle_id during bundle loads; nothing
            # on disk is rewritten.
            assets = dict(assets, revisions=dict(assets['revisions'], source_dirty=False))
        return original(cls, assets, bundle_id=bundle_id)

    from_assets._dirty_revo2_source_compatibility = True
    from_assets.__doc__ = original.__doc__
    contract.BundleContract.from_assets = classmethod(from_assets)
    warnings.warn('User-approved dirty Revo2 training source for asset identity '
                  + os.environ[SOURCE_APPROVAL_ENVIRONMENT], RuntimeWarning, stacklevel=2)


def legacy_descriptor_approved(descriptor):
    """An approval applies to exactly one unchanged normalization descriptor."""
    approved_hash = os.environ.get(APPROVAL_ENVIRONMENT, '')
    return (type(descriptor) is dict
            and 'train_source_episode_ids' not in descriptor
            and re.fullmatch(r'[0-9a-f]{64}', approved_hash) is not None
            and descriptor.get('statistics_hash') == approved_hash)


def validate_legacy_descriptor(descriptor, *, mapping_id, split_hash,
                               statistics_hash_expected, method=METHOD):
    if not legacy_descriptor_approved(descriptor):
        raise ValueError('Legacy Revo2 metadata requires explicit statistics-hash approval')
    if set(descriptor) != LEGACY_KEYS:
        raise ValueError('Unsupported legacy Revo2 normalization fields')
    expected = {
        'schema': 'md_wla.revo2.normalization.v1', 'mapping_id': mapping_id,
        'method': method, 'split_hash': split_hash,
        'statistics_hash': statistics_hash_expected,
    }
    for field, expected_value in expected.items():
        if descriptor[field] != expected_value:
            raise ValueError('Legacy Revo2 normalization mismatch: ' + field)
    for field in ('split_hash', 'statistics_hash'):
        if re.fullmatch(r'[0-9a-f]{64}', str(descriptor[field])) is None:
            raise ValueError('Invalid legacy Revo2 hash: ' + field)
    unsigned = {field: value for field, value in descriptor.items() if field != 'statistics_hash'}
    payload = json.dumps(unsigned, sort_keys=True, separators=(',', ':'),
                         ensure_ascii=False, allow_nan=False).encode()
    if hashlib.sha256(payload).hexdigest() != statistics_hash_expected:
        raise ValueError('Legacy Revo2 statistics payload hash mismatch')
    for field in ('body_mean', 'body_std'):
        values = descriptor[field]
        if not (type(values) is list and len(values) == 29 and all(
                type(value) in (int, float) and math.isfinite(value)
                and (field != 'body_std' or value > 0) for value in values)):
            raise ValueError('Invalid legacy Revo2 ' + field)
    if (all(value == 0 for value in descriptor['body_mean'])
            and all(value == 1 for value in descriptor['body_std'])):
        raise ValueError('Legacy Revo2 body statistics must not be identity defaults')
    if type(descriptor['train_rows']) is not int or descriptor['train_rows'] <= 0:
        raise ValueError('Invalid legacy Revo2 train_rows')
    sessions = descriptor['train_capture_sessions']
    if not (type(sessions) is list and sessions
            and all(isinstance(session, str) and session for session in sessions)):
        raise ValueError('Invalid legacy Revo2 train_capture_sessions')
    return descriptor


def validate_legacy_selection(config, descriptor, fingerprints, contract):
    validate_legacy_descriptor(
        descriptor, mapping_id=contract.codec, split_hash=config['split_hash'],
        statistics_hash_expected=config['statistics_hash'],
        method=config['normalization_method'])
    for field in ('split_hash', 'statistics_hash', 'view_hash', 'decoder_sha256'):
        if re.fullmatch(r'[0-9a-f]{64}', str(config.get(field))) is None:
            raise ValueError('Invalid legacy Revo2 config hash: ' + field)
    expected = {
        'mapping': contract.codec, 'split': config['split_hash'],
        'statistics': config['statistics_hash'], 'view': config['view_hash'],
        'decoder': config['decoder_sha256'],
    }
    if any(fingerprints.get(field) != value for field, value in expected.items()):
        raise ValueError('Legacy Revo2 fingerprint mismatch')


def enable_legacy_revo2_normalization():
    """Adapt the installed loader without editing its code or weakening other bundles."""
    if not os.environ.get(APPROVAL_ENVIRONMENT):
        return
    from md_wla.deploy.revo2 import contract, normalization

    original_validator = normalization.validate_revo2_descriptor
    if getattr(original_validator, '_legacy_revo2_compatibility', False):
        return

    def validate_descriptor(descriptor, **arguments):
        if legacy_descriptor_approved(descriptor):
            return validate_legacy_descriptor(descriptor, **arguments)
        return original_validator(descriptor, **arguments)

    validate_descriptor._legacy_revo2_compatibility = True
    normalization.validate_revo2_descriptor = validate_descriptor
    contract.validate_revo2_descriptor = validate_descriptor
    warnings.warn('User-approved missing Revo2 episode metadata for statistics hash '
                  + os.environ[APPROVAL_ENVIRONMENT], RuntimeWarning, stacklevel=2)
