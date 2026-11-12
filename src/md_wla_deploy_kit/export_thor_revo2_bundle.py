#!/usr/bin/env python3
"""Export one reviewed Revo2 DCP checkpoint into a checksummed Thor bundle.

This wraps the installed ``md_wla`` exporter (``md_wla.cli.export_revo2_bundle``)
so the operator has exactly one extra lever: the dirty-training-source approval of
``src/md_wla_thor/wla/md_wla_revo2_compat.py``. Nothing else is relaxed - portable assets are
copied verbatim, sizes and SHA-256 are published by ``finalize_bundle``, and every
contract check still runs before a single tensor is written.

Run it where the checkpoint and roughly 50 GB of RAM live: the exporter
materialises all model tensors in CPU memory before it saves one safetensors file.
``--adapter-source`` must name the committed exporter tree that is actually doing
the export; ``--adapter-dirty`` records an uncommitted exporter honestly instead of
hiding it.

Example (paths are placeholders):

    python src/md_wla_deploy_kit/export_thor_revo2_bundle.py \
        --checkpoint /absolute/checkpoints/job76639/step-540 \
        --output /absolute/releases/md_wla-revo2-job76639-step540/bundle \
        --model-config /absolute/source/configs/model/qwen35_4b.yaml \
        --backbone-config /absolute/qwen35/config.json \
        --adapter-source 37e70143f989ce8a9d46573df2226f935cdf43c0 \
        --allow-dirty-source 5b90d84f5f16f544aae870ded1367194246181f528c9cd87dc784b214869a0e9
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import sys

SCRIPTS_DIR = Path(__file__).resolve().parents[2] / 'scripts'


def read_assets(checkpoint):
    """Load the five deployment asset documents a Revo2 contract is built from."""
    sys.path.insert(0, str(SCRIPTS_DIR))
    from md_wla_revo2_compat import SOURCE_ASSET_NAMES

    assets_dir = Path(checkpoint) / 'assets'
    return {name: json.loads((assets_dir / (name + '.json')).read_text())
            for name in SOURCE_ASSET_NAMES}


def approve_dirty_source(checkpoint, approved_identity):
    """Refuse a mismatched approval before the exporter spends memory on tensors."""
    sys.path.insert(0, str(SCRIPTS_DIR))
    from md_wla_revo2_compat import (
        SOURCE_APPROVAL_ENVIRONMENT, dirty_source_approved, enable_dirty_revo2_source,
        revo2_source_identity,
    )

    assets = read_assets(checkpoint)
    actual_identity = revo2_source_identity(assets)
    if actual_identity != approved_identity:
        raise SystemExit('approval does not match this checkpoint: approved '
                         + approved_identity + ' but assets hash to ' + actual_identity)
    if assets['revisions'].get('source_dirty') is not True:
        raise SystemExit('checkpoint declares a clean training source; '
                         'do not pass --allow-dirty-source')
    os.environ[SOURCE_APPROVAL_ENVIRONMENT] = approved_identity
    enable_dirty_revo2_source()
    if not dirty_source_approved(assets):
        raise SystemExit('dirty-source approval was not active after enabling it')
    return actual_identity


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--checkpoint', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--model-config', type=Path, required=True)
    parser.add_argument('--backbone-config', type=Path, required=True,
                        help='matching complete HF config.json copied into the v2 bundle')
    parser.add_argument('--adapter-source', required=True,
                        help='full Git SHA of the exporter tree that runs this export')
    parser.add_argument('--adapter-dirty', action='store_true',
                        help='the exporter tree has uncommitted modifications')
    parser.add_argument('--allow-dirty-source',
                        help='asset identity (SHA-256) the operator reviewed')
    parser.add_argument('--architecture-environment',
                        help='architecture switches the checkpoint was trained under, as '
                             'KEY=value,KEY=value; omitted records the package default')
    args = parser.parse_args(argv)
    if re.fullmatch(r'[0-9a-f]{40}', args.adapter_source) is None:
        parser.error('--adapter-source must be a full 40-character Git SHA')
    if args.allow_dirty_source is not None and re.fullmatch(
            r'[0-9a-f]{64}', args.allow_dirty_source) is None:
        parser.error('--allow-dirty-source must be a full 64-character SHA-256')
    approved_identity = None
    if args.allow_dirty_source:
        approved_identity = approve_dirty_source(args.checkpoint, args.allow_dirty_source)
    from md_wla.cli.export_revo2_bundle import export_revo2_bundle
    from md_wla.deploy.revo2.bundle import parse_architecture_environment

    manifest = export_revo2_bundle(args.checkpoint, args.output,
                                   adapter_source=args.adapter_source,
                                   adapter_dirty=args.adapter_dirty,
                                   model_config=args.model_config,
                                   backbone_config=args.backbone_config,
                                   architecture_environment=parse_architecture_environment(
                                       args.architecture_environment))
    if manifest.get('schema') != 'g1.revo2.bundle.v2':
        raise SystemExit('exporter did not produce g1.revo2.bundle.v2')
    if 'backbone/config.json' not in manifest.get('files', {}):
        raise SystemExit('v2 export did not include backbone/config.json')
    print(json.dumps({'output': str(args.output),
                      'schema': manifest['schema'],
                      'backbone_config': str(args.backbone_config),
                      'files': len(manifest['files']),
                      'total_bytes': sum(entry['bytes'] for entry in manifest['files'].values()),
                      'training_source': manifest['training_source'],
                      'backbone_revision': manifest['backbone_revision'],
                      'adapter_source': manifest['adapter_source'],
                      'adapter_dirty': manifest['adapter_dirty'],
                      'architecture_environment': manifest['architecture_environment'],
                      'dirty_revo2_training_source_asset_identity': approved_identity},
                     indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
