"""Local-only fixtures for the two deployment contracts this repository accepts.

Stdlib only, no host, no bundle weights and no installed md_wla package: these tests
pin the contract table and the Revo2 descriptor validation that the client chain and
the ops tool rely on.
"""
import copy
import json
from pathlib import Path
import subprocess
import sys

import pytest

import importlib.util

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "wla_model_selection.py"
sys.path.insert(0, str(SCRIPT.parent))
spec = importlib.util.spec_from_file_location("wla_model_selection", SCRIPT)
selection = importlib.util.module_from_spec(spec)
# dataclasses on Python 3.14 resolves annotations through sys.modules.
sys.modules["wla_model_selection"] = selection
spec.loader.exec_module(selection)

Contract = selection.Contract
CONTRACTS = selection.CONTRACTS
CONTRACT_BY_SCHEMA = selection.CONTRACT_BY_SCHEMA


def brainco_contract():
    return CONTRACT_BY_SCHEMA["brainco.g1.bundle.v1"]


def revo2_contract():
    return CONTRACT_BY_SCHEMA["g1.revo2.bundle.v1"]


def revo2_descriptor(**overrides):
    payload = {
        "schema": "md_wla.revo2.normalization.v1",
        "mapping_id": "g1-revo2-native-action128-v1",
        "method": "body_train_zscore_clip10_sdk_fixed_2x_minus1_fsq_identity",
        "split_hash": "11" * 32,
        "body_mean": [float(i) / 10 for i in range(29)],
        "body_std": [1.0 + i / 100 for i in range(29)],
        "train_rows": 8324,
        "train_capture_sessions": ["physical-20261013T110055.724745Z--6d85db48dc7c"],
        "train_source_episode_ids": ["episode-000000"],
    }
    payload.update(overrides)
    payload["statistics_hash"] = selection._validate_revo2_normalization.__globals__[
        "hashlib"].sha256(
            json.dumps({k: v for k, v in payload.items() if k != "statistics_hash"},
                       sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                       allow_nan=False).encode()).hexdigest()
    return payload


def revo2_config(**overrides):
    config = {key: value for key, value in revo2_contract().expected_config.items()}
    config.update(overrides)
    return config


def test_both_contracts_are_registered_with_distinct_wire_identity():
    assert {contract.name for contract in CONTRACTS} == {"brainco", "revo2"}
    assert brainco_contract().state_field == "raw_state43"
    assert revo2_contract().state_field == "raw_state41"
    assert brainco_contract().request_schema == "brainco.g1.request.v1"
    assert revo2_contract().request_schema == "g1.revo2.request.v1"
    assert revo2_contract().response_schema == "g1.revo2.response.v1"
    assert revo2_contract().hand_mapping_module is None
    assert brainco_contract().hand_mapping_module == "md_wla.deploy.brainco.hand_mapping"


def test_revo2_architecture_environment_enables_the_masked_action_forward():
    brainco = selection.BRAINCO_ARCHITECTURE_ENVIRONMENT
    revo2 = selection.REVO2_ARCHITECTURE_ENVIRONMENT
    assert brainco["MD_WLA_DIAGNOSTIC_ACTION_EXPERT_MASK"] == "0"
    assert revo2["MD_WLA_DIAGNOSTIC_ACTION_EXPERT_MASK"] == "1"
    assert revo2["MD_WLA_DIAGNOSTIC_ACTION_INPUT_MASK_ONLY"] == "0"
    assert set(revo2) - set(brainco) == {"MD_WLA_DIAGNOSTIC_ACTION_INPUT_MASK_ONLY"}
    assert {key for key in brainco if brainco[key] != revo2.get(key)} == {
        "MD_WLA_DIAGNOSTIC_ACTION_EXPERT_MASK"}


def test_unknown_bundle_schema_is_refused():
    with pytest.raises(ValueError, match="Unsupported bundle schema"):
        selection.contract_for_schema("unknown.bundle.v1")


def test_revo2_codec_and_config_are_pinned():
    contract = revo2_contract()
    assert contract.codec == "g1-revo2-native-action128-v1"
    assert contract.expected_config["motion_column"] == "action.motion_token"
    assert contract.expected_config["mode"] == "revo2-action"
    assert contract.codec_expectation == {
        "name": "g1-revo2-native-action128-v1", "action_width": 128, "horizon": 50,
        "active_slots": selection.ACTION_SLOTS, "state_layout": "canonical-state64-v1",
        "hand_units": "sdk_normalized_0_to_1", "control_mode": "sonic-motion64-revo2-sdk12"}


def test_revo2_descriptor_accepts_the_recipe_shape_and_hashes_it():
    descriptor = revo2_descriptor()
    config = revo2_config(split_hash=descriptor["split_hash"],
                          statistics_hash=descriptor["statistics_hash"])
    fingerprints = {"mapping": "g1-revo2-native-action128-v1",
                    "split": descriptor["split_hash"],
                    "statistics": descriptor["statistics_hash"],
                    "view": "33" * 32, "decoder": "44" * 32, "data": "55" * 32}
    config["view_hash"] = fingerprints["view"]
    config["decoder_sha256"] = fingerprints["decoder"]
    revo2_contract().validate_normalization(config, descriptor, fingerprints, revo2_contract())


def test_revo2_descriptor_rejects_brainco_hand_statistics_and_edited_body_stats():
    descriptor = revo2_descriptor()
    config = revo2_config(split_hash=descriptor["split_hash"],
                          statistics_hash=descriptor["statistics_hash"])
    fingerprints = {"mapping": "g1-revo2-native-action128-v1", "split": descriptor["split_hash"],
                    "statistics": descriptor["statistics_hash"], "view": "33" * 32,
                    "decoder": "44" * 32, "data": "55" * 32}
    config["view_hash"] = fingerprints["view"]
    config["decoder_sha256"] = fingerprints["decoder"]

    with_hand_stats = copy.deepcopy(descriptor)
    with_hand_stats["hand"] = {"mean": [0.0] * 12, "std": [1.0] * 12, "canonical_indices": [65],
                               "clip": 5, "count": 1}
    with pytest.raises(ValueError, match="Unsupported Revo2 normalization fields"):
        revo2_contract().validate_normalization(config, with_hand_stats, fingerprints, revo2_contract())

    tampered = copy.deepcopy(descriptor)
    tampered["body_std"][0] = tampered["body_std"][0] + 0.5
    with pytest.raises(ValueError, match="statistics payload hash mismatch"):
        revo2_contract().validate_normalization(config, tampered, fingerprints, revo2_contract())


def test_revo2_semantics_reject_a_brainco_shaped_configuration():
    contract = revo2_contract()
    manifest = {"training_source": "78a690d74d2d4cb7c5f3e5b67c00af16fd4795be",
                "backbone_revision": "851bf6e806efd8d0a36b00ddf55e13ccb7b8cd0a"}
    descriptor = revo2_descriptor()
    config = revo2_config(split_hash=descriptor["split_hash"],
                          statistics_hash=descriptor["statistics_hash"],
                          view_hash="33" * 32, decoder_sha256="44" * 32,
                          motion_column="action.body_token")
    assets = {"resolved_config": config,
              "revisions": {"source": manifest["training_source"],
                            "backbone": manifest["backbone_revision"], "source_dirty": False},
              "codec": dict(contract.codec_expectation),
              "normalization": descriptor,
              "fingerprints": {"mapping": contract.codec, "split": descriptor["split_hash"],
                               "statistics": descriptor["statistics_hash"], "view": "33" * 32,
                               "decoder": "44" * 32, "data": "55" * 32}}
    with pytest.raises(ValueError, match="Unsupported revo2 configuration"):
        selection._validate_semantics(manifest, assets, contract)


def test_selection_module_stays_standard_library_only():
    sources = SCRIPT.read_text()
    for forbidden in ("import torch", "import numpy", "import requests", "import zmq"):
        assert forbidden not in sources
    proc = subprocess.run([sys.executable, "-I", "-B", str(SCRIPT)], capture_output=True, text=True)
    assert proc.returncode == 0


def legacy_revo2_assets():
    descriptor = revo2_descriptor()
    del descriptor['train_source_episode_ids']
    unsigned = {field: value for field, value in descriptor.items() if field != 'statistics_hash'}
    descriptor['statistics_hash'] = selection.hashlib.sha256(
        json.dumps(unsigned, sort_keys=True, separators=(',', ':'),
                   ensure_ascii=False, allow_nan=False).encode()).hexdigest()
    config = revo2_config(split_hash=descriptor['split_hash'],
                          statistics_hash=descriptor['statistics_hash'],
                          view_hash='33' * 32, decoder_sha256='44' * 32)
    fingerprints = {'mapping': revo2_contract().codec, 'split': config['split_hash'],
                    'statistics': config['statistics_hash'], 'view': config['view_hash'],
                    'decoder': config['decoder_sha256']}
    return config, descriptor, fingerprints


def test_legacy_episode_metadata_requires_approval_for_exact_statistics_hash(monkeypatch):
    from md_wla_revo2_compat import APPROVAL_ENVIRONMENT
    config, descriptor, fingerprints = legacy_revo2_assets()
    monkeypatch.delenv(APPROVAL_ENVIRONMENT, raising=False)
    with pytest.raises(ValueError, match='normalization fields'):
        revo2_contract().validate_normalization(config, descriptor, fingerprints, revo2_contract())
    monkeypatch.setenv(APPROVAL_ENVIRONMENT, '99' * 32)
    with pytest.raises(ValueError, match='normalization fields'):
        revo2_contract().validate_normalization(config, descriptor, fingerprints, revo2_contract())
    monkeypatch.setenv(APPROVAL_ENVIRONMENT, descriptor['statistics_hash'])
    original_descriptor = copy.deepcopy(descriptor)
    revo2_contract().validate_normalization(config, descriptor, fingerprints, revo2_contract())
    assert descriptor == original_descriptor


def test_legacy_approval_still_rejects_edited_statistics_and_wrong_fingerprints(monkeypatch):
    from md_wla_revo2_compat import APPROVAL_ENVIRONMENT
    config, descriptor, fingerprints = legacy_revo2_assets()
    monkeypatch.setenv(APPROVAL_ENVIRONMENT, descriptor['statistics_hash'])
    edited = copy.deepcopy(descriptor)
    edited['body_mean'][0] += 0.5
    with pytest.raises(ValueError, match='statistics payload hash mismatch'):
        revo2_contract().validate_normalization(config, edited, fingerprints, revo2_contract())
    fingerprints['decoder'] = '99' * 32
    with pytest.raises(ValueError, match='fingerprint mismatch'):
        revo2_contract().validate_normalization(config, descriptor, fingerprints, revo2_contract())


def revo2_selection_assets(*, source_dirty):
    contract = revo2_contract()
    descriptor = revo2_descriptor()
    config = revo2_config(split_hash=descriptor["split_hash"],
                          statistics_hash=descriptor["statistics_hash"],
                          view_hash="33" * 32, decoder_sha256="44" * 32)
    fingerprints = {"mapping": contract.codec, "split": descriptor["split_hash"],
                    "statistics": descriptor["statistics_hash"], "view": "33" * 32,
                    "decoder": "44" * 32, "data": "55" * 32}
    manifest = {"training_source": "78a690d74d2d4cb7c5f3e5b67c00af16fd4795be",
                "backbone_revision": "851bf6e806efd8d0a36b00ddf55e13ccb7b8cd0a"}
    assets = {"resolved_config": config,
              "revisions": {"source": manifest["training_source"],
                            "backbone": manifest["backbone_revision"],
                            "source_dirty": source_dirty},
              "codec": dict(contract.codec_expectation),
              "normalization": descriptor,
              "fingerprints": fingerprints}
    return manifest, assets


def test_dirty_source_requires_approval_bound_to_the_exact_asset_identity(monkeypatch):
    from md_wla_revo2_compat import SOURCE_APPROVAL_ENVIRONMENT, revo2_source_identity
    manifest, assets = revo2_selection_assets(source_dirty=True)
    monkeypatch.delenv(SOURCE_APPROVAL_ENVIRONMENT, raising=False)
    with pytest.raises(ValueError, match="Dirty training source"):
        selection._validate_semantics(manifest, assets, revo2_contract())
    assert selection.dirty_source_approved(assets) is False

    identity = revo2_source_identity(assets)
    monkeypatch.setenv(SOURCE_APPROVAL_ENVIRONMENT, identity)
    selection._validate_semantics(manifest, assets, revo2_contract())
    assert selection.dirty_source_approved(assets) is True

    # Any other token - including a truncated or non-hex one - revokes the approval.
    for rejected in ("0" * 64, identity[:63], "not-a-hash"):
        monkeypatch.setenv(SOURCE_APPROVAL_ENVIRONMENT, rejected)
        with pytest.raises(ValueError, match="Dirty training source"):
            selection._validate_semantics(manifest, assets, revo2_contract())

    # The approval covers these assets only: editing one revoked nothing but the
    # identity, so the edited checkpoint must be rejected again.
    monkeypatch.setenv(SOURCE_APPROVAL_ENVIRONMENT, identity)
    edited = copy.deepcopy(assets)
    edited["normalization"]["body_mean"][0] += 0.5
    with pytest.raises(ValueError, match="Dirty training source"):
        selection._validate_semantics(manifest, edited, revo2_contract())


def test_clean_source_needs_no_approval_and_never_reports_one(monkeypatch):
    from md_wla_revo2_compat import SOURCE_APPROVAL_ENVIRONMENT, revo2_source_identity
    manifest, assets = revo2_selection_assets(source_dirty=False)
    monkeypatch.setenv(SOURCE_APPROVAL_ENVIRONMENT, revo2_source_identity(assets))
    selection._validate_semantics(manifest, assets, revo2_contract())
    assert selection.dirty_source_approved(assets) is False
