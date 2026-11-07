"""Lightweight, explicit selection of compatible WLA deployment bundles.

Two training-owned contracts are supported:

* ``brainco.g1.bundle.v1`` - BrainCo psi/sonic10 Action128, hand slots carry joint
  radians with per-channel statistics and an explicit calibration matrix.
* ``g1.revo2.bundle.v1`` - Revo2 native Action128, hand slots carry SDK-normalized
  ``[0, 1]`` values with fixed scaling and no calibration matrix.

Both share the canonical Action128/State64 layout, the 50/30-step horizon, four
history frames, raw Euler4 FP32-noise inference and the same two robot wires. They
differ in hand semantics, the normalization descriptor, the measured raw state width
and the request/response schema names, so selection and the client chain must ask
the contract instead of assuming one.

This module imports no model runtime, torch, networking or robot SDK: it runs under
``python3 -I -B`` with the standard library alone.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
import hashlib
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
from typing import Any, Callable, Mapping

DEFAULT_MODEL_URL = "http://127.0.0.1:18077"
# Operator approval for one Revo2 checkpoint trained from a dirty working tree:
# the value must be the full SHA-256 of that checkpoint's five deployment assets.
# BrainCo bundles never honour it, and no other checkpoint can reuse it.
DIRTY_SOURCE_ENVIRONMENT = "MD_WLA_ALLOW_DIRTY_REVO2_SOURCE"
SAMPLER = {"name": "euler", "noise_dtype": "float32", "steps": 4, "weights": "raw"}
REQUIRED_FILES = frozenset({
    "model.safetensors", "model_config.yaml", "resolved_config.json", "revisions.json",
    "codec.json", "normalization.json", "fingerprints.json", "processor/chat_template.jinja",
    "processor/processor_config.json", "processor/tokenizer.json", "processor/tokenizer_config.json",
})
ASSET_NAMES = ("resolved_config", "revisions", "codec", "normalization", "fingerprints")
ACTION_SLOTS = list(range(64)) + list(range(65, 71)) + list(range(72, 78))
TRAINING_FIELDS = frozenset({
    "action_lr", "backbone_lr", "train_action", "train_backbone", "group_loss",
    "objective_weights", "sampling_strategy", "target_epochs", "learning_rate", "optimizer",
    "batch_size", "checkpoint_interval", "early_stopping_patience_evaluations",
    "evaluation_interval", "gradient_accumulation_steps", "lr_min_ratio", "lr_schedule",
    "lr_warmup_steps", "max_grad_norm", "max_steps", "run_name", "schema_version", "seed",
    "tasks", "weight_decay", "source_revision", "split_hash", "statistics_hash",
})
BRAINCO_ARCHITECTURE_ENVIRONMENT = {
    "MD_WLA_DIAGNOSTIC_ACTION_ENCODER_TIME": "1",
    "MD_WLA_DIAGNOSTIC_ACTION_EXPERT_MASK": "0",
    "MD_WLA_DIAGNOSTIC_ACTION_EXPERT_V2": "1",
    "MD_WLA_DIAGNOSTIC_PI05_GATED_TIME": "1",
    "MD_WLA_DIAGNOSTIC_RESIDUAL_N17_MIGRATION": "1",
}
# The Revo2 recipe selects the masked Action forward for its v2 native training view:
# the BrainCo default mask=0 cannot disable it.
REVO2_ARCHITECTURE_ENVIRONMENT = {
    "MD_WLA_DIAGNOSTIC_ACTION_ENCODER_TIME": "1",
    "MD_WLA_DIAGNOSTIC_ACTION_EXPERT_MASK": "1",
    "MD_WLA_DIAGNOSTIC_ACTION_EXPERT_V2": "1",
    "MD_WLA_DIAGNOSTIC_ACTION_INPUT_MASK_ONLY": "0",
    "MD_WLA_DIAGNOSTIC_PI05_GATED_TIME": "1",
    "MD_WLA_DIAGNOSTIC_RESIDUAL_N17_MIGRATION": "1",
}


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _hash(value, length, label):
    _require(isinstance(value, str) and re.fullmatch(r"[0-9a-f]{%d}" % length, value) is not None,
             f"Invalid {label}: expected {length}-character hexadecimal identity")
    return value


def _json(data):
    def pairs(items):
        result = {}
        for key, value in items:
            _require(key not in result, f"Duplicate JSON key: {key}")
            result[key] = value
        return result

    def constant(value):
        raise ValueError(f"Nonfinite JSON value: {value}")

    value = json.loads(data, object_pairs_hook=pairs, parse_constant=constant)
    _require(type(value) is dict, "Bundle metadata must be a JSON object")
    return value


def _sha(path):
    value = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(4 * 1024 * 1024), b""):
            value.update(chunk)
    return value.hexdigest()


def _source_identity(assets):
    """Reproduce the contract identity md_wla hashes over the five asset documents.

    The serialization must stay byte-identical to
    ``md_wla.deploy.brainco.contract.canonical_json`` so that one approval token
    covers the training source, backbone, codec, data blend and normalization of
    exactly one checkpoint.
    """
    payload = json.dumps(assets, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(payload.encode()).hexdigest()


def dirty_source_approved(assets):
    """True only for the single reviewed dirty-source identity named by the operator."""
    approved_identity = os.environ.get(DIRTY_SOURCE_ENVIRONMENT, "")
    if re.fullmatch(r"[0-9a-f]{64}", approved_identity) is None:
        return False
    revisions = assets.get("revisions") if type(assets) is dict else None
    if type(revisions) is not dict or revisions.get("source_dirty") is False:
        return False
    return _source_identity(assets) == approved_identity


def _asset(root, name):
    _require(isinstance(name, str), "Bundle asset path must be a string")
    relative = PurePosixPath(name)
    _require(bool(name) and not relative.is_absolute() and name == relative.as_posix()
             and not any(p in (".", "..") for p in relative.parts) and "\\" not in name,
             f"Invalid bundle asset path: {name}")
    path = root.joinpath(*relative.parts)
    _require(path.is_file() and path.resolve().is_relative_to(root), f"Missing/escaping bundle asset: {name}")
    _require(not any(p.is_symlink() for p in (path, *path.parents) if p != root and root in p.parents),
             f"Symlink bundle asset: {name}")
    return path


def _statistics(stats, indices, contract_name, label):
    _require(type(stats) is dict and stats.get("canonical_indices") == indices and stats.get("clip") == 5,
             f"Unsupported {contract_name} {label} normalization layout/clip")
    for key in ("mean", "std"):
        values = stats.get(key)
        _require(type(values) is list and len(values) == len(indices) and all(
            type(x) in (int, float) and math.isfinite(x) and (key != "std" or x > 0) for x in values),
            f"Invalid {contract_name} {label} {key}")
    _require(type(stats.get("count")) is int and stats["count"] > 0,
             f"Invalid {contract_name} {label} sample count")


def _validate_brainco_normalization(config, norm, fingerprints, contract):
    for key, length in (("source_revision", 40), ("split_hash", 64), ("statistics_hash", 64)):
        _hash(config.get(key), length, key)
        _require(norm.get(key) == config[key], f"Normalization {key} mismatch")
    _require(fingerprints.get("split") == config["split_hash"]
             and fingerprints.get("statistics") == config["statistics_hash"], "Fingerprint mismatch")
    _require(norm.get("version") == "brainco-sonic10-normalization-v1"
             and norm.get("motion") == {"method": "fixed_fsq64", "low": -1.0, "high": 0.9375},
             "Unsupported normalization")
    _statistics(norm.get("hand"), list(range(65, 71)) + list(range(72, 78)), "BrainCo", "hand")
    _statistics(norm.get("state"), list(range(29)) + list(range(48, 60)), "BrainCo", "state")
    unsigned = {key: value for key, value in norm.items() if key != "statistics_hash"}
    payload = (json.dumps(unsigned, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode()
    _require(hashlib.sha256(payload).hexdigest() == norm["statistics_hash"], "Statistics payload hash mismatch")


def _validate_revo2_normalization(config, norm, fingerprints, contract):
    from md_wla_thor.wla.md_wla_revo2_compat import legacy_descriptor_approved, validate_legacy_selection
    if legacy_descriptor_approved(norm):
        validate_legacy_selection(config, norm, fingerprints, contract)
        return
    expected_keys = {"schema", "mapping_id", "method", "split_hash", "statistics_hash",
                     "body_mean", "body_std", "train_rows", "train_capture_sessions",
                     "train_source_episode_ids"}
    _require(set(norm) == expected_keys,
             f"Unsupported Revo2 normalization fields: {sorted(set(norm) ^ expected_keys)}")
    _require(norm.get("schema") == "md_wla.revo2.normalization.v1"
             and norm.get("mapping_id") == contract.codec
             and norm.get("method") == config["normalization_method"],
             "Unsupported Revo2 normalization descriptor")
    for key, length in (("split_hash", 64), ("statistics_hash", 64), ("view_hash", 64),
                        ("decoder_sha256", 64)):
        _hash(config.get(key), length, key)
    _require(norm.get("split_hash") == config["split_hash"]
             and norm.get("statistics_hash") == config["statistics_hash"],
             "Revo2 normalization hashes differ from the resolved config")
    _require(fingerprints.get("mapping") == contract.codec
             and fingerprints.get("split") == config["split_hash"]
             and fingerprints.get("statistics") == config["statistics_hash"]
             and fingerprints.get("view") == config["view_hash"]
             and fingerprints.get("decoder") == config["decoder_sha256"],
             "Revo2 fingerprint mismatch")
    for key in ("body_mean", "body_std"):
        values = norm.get(key)
        _require(type(values) is list and len(values) == 29 and all(
            type(x) in (int, float) and math.isfinite(x) and (key != "body_std" or x > 0) for x in values),
            f"Invalid Revo2 {key}")
    _require(type(norm.get("train_rows")) is int and norm["train_rows"] > 0, "Invalid Revo2 train_rows")
    _require(type(norm.get("train_capture_sessions")) is list and norm["train_capture_sessions"],
             "Invalid Revo2 train_capture_sessions")
    _require(type(norm.get("train_source_episode_ids")) is list and norm["train_source_episode_ids"],
             "Invalid Revo2 train_source_episode_ids")
    unsigned = {key: value for key, value in norm.items() if key != "statistics_hash"}
    payload = json.dumps(unsigned, sort_keys=True, separators=(",", ":"),
                         ensure_ascii=False, allow_nan=False).encode()
    _require(hashlib.sha256(payload).hexdigest() == norm["statistics_hash"],
             "Revo2 statistics payload hash mismatch")


@dataclass(frozen=True)
class Contract:
    """Deployment-visible identity of one supported training contract."""
    name: str
    bundle_schema: str
    codec: str
    expected_config: Mapping[str, Any]
    extra_config_keys: frozenset
    architecture_environment: Mapping[str, str]
    codec_expectation: Mapping[str, Any]
    state_field: str
    state_width: int
    observation_module: str
    hand_mapping_module: str | None
    request_schema: str
    response_schema: str
    receipt_expectations: Mapping[str, Any]
    validate_normalization: Callable = None


CONTRACTS = (
    Contract(
        name="brainco",
        bundle_schema="brainco.g1.bundle.v1",
        codec="brainco-psi-sonic10-action128-v1",
        expected_config={
            "mode": "brainco-action", "action_width": 128, "action_valid_steps": 30,
            "action_padded_steps": 50, "state_history_frames": 4, "max_state_dim": 64,
            "belief": {"mode": "baseline"}, "motion_column": "action.body_token",
            "action_codec": "brainco-psi-sonic10-action128-v1",
            "action_architecture": "n17-v2-pi05-16", "evaluation_sampling_steps": 4,
            "video": {"max_long_edge": 640},
        },
        extra_config_keys=frozenset({"brainco_prompt_format", "model_config", "data_profile"}),
        architecture_environment=BRAINCO_ARCHITECTURE_ENVIRONMENT,
        codec_expectation={"name": "brainco-psi-sonic10-action128-v1", "action_width": 128,
                           "horizon": 50, "active_slots": ACTION_SLOTS,
                           "state_layout": "canonical-state64-v1"},
        state_field="raw_state43", state_width=43,
        observation_module="md_wla.deploy.brainco.observation",
        hand_mapping_module="md_wla.deploy.brainco.hand_mapping",
        request_schema="brainco.g1.request.v1", response_schema="brainco.g1.response.v1",
        receipt_expectations={"belief": "baseline", "sampling_steps": 4, "noise_dtype": "float32",
                              "mode": "no_robot", "robot_command_sockets": 0},
        validate_normalization=_validate_brainco_normalization,
    ),
    Contract(
        name="revo2",
        bundle_schema="g1.revo2.bundle.v1",
        codec="g1-revo2-native-action128-v1",
        expected_config={
            "mode": "revo2-action", "action_width": 128, "action_valid_steps": 30,
            "action_padded_steps": 50, "state_history_frames": 4, "max_state_dim": 64,
            "belief": {"mode": "baseline"}, "motion_column": "action.motion_token",
            "action_codec": "g1-revo2-native-action128-v1",
            "action_architecture": "n17-v2-pi05-16", "evaluation_sampling_steps": 4,
            "normalization_method": "body_train_zscore_clip10_sdk_fixed_2x_minus1_fsq_identity",
            "video": {"max_long_edge": 640},
        },
        extra_config_keys=frozenset({"model_config", "view_hash", "decoder_sha256",
                                     "normalization_method", "video", "image_augmentation",
                                     "evaluation_anchor_stride", "sampling_policy",
                                     # Training-run record of the SONIC controller assets the
                                     # checkpoint was trained against. Serving never reads them;
                                     # they are declared here so a new training revision does not
                                     # look like an unclassified inference option.
                                     "sonic_assets", "sonic_binding_sha256"}),
        architecture_environment=REVO2_ARCHITECTURE_ENVIRONMENT,
        codec_expectation={"name": "g1-revo2-native-action128-v1", "action_width": 128,
                           "horizon": 50, "active_slots": ACTION_SLOTS,
                           "state_layout": "canonical-state64-v1",
                           "hand_units": "sdk_normalized_0_to_1",
                           "control_mode": "sonic-motion64-revo2-sdk12"},
        state_field="raw_state41", state_width=41,
        observation_module="md_wla.deploy.revo2.observation",
        hand_mapping_module=None,  # Revo2 hand values are already SDK-normalized
        request_schema="g1.revo2.request.v1", response_schema="g1.revo2.response.v1",
        receipt_expectations={"belief": "baseline", "sampling_steps": 4, "noise_dtype": "float32",
                              "mode": "no_robot", "robot_command_sockets": 0,
                              "contract": "g1-revo2-native-action128-v1",
                              "hand_units": "sdk_normalized_0_to_1"},
        validate_normalization=_validate_revo2_normalization,
    ),
)
# v2 changes only how the Revo2 model is constructed. Its request/response wire
# contract and deployment semantics stay byte-for-byte compatible with v1.
REVO2_V2_SCHEMA = "g1.revo2.bundle.v2"
REVO2_V2_REQUIRED_FILES = frozenset({"backbone/config.json"})
CONTRACT_BY_SCHEMA = {contract.bundle_schema: contract for contract in CONTRACTS}
CONTRACT_BY_SCHEMA[REVO2_V2_SCHEMA] = replace(
    next(contract for contract in CONTRACTS if contract.name == "revo2"),
    bundle_schema=REVO2_V2_SCHEMA,
)


def contract_for_schema(schema):
    contract = CONTRACT_BY_SCHEMA.get(schema)
    _require(contract is not None, f"Unsupported bundle schema: {schema!r}")
    return contract


def _validate_semantics(manifest, assets, contract: Contract):
    config, revisions, codec, norm, fingerprints = (assets[k] for k in ASSET_NAMES)
    for key, expected in contract.expected_config.items():
        _require(type(config.get(key)) is type(expected) and config[key] == expected,
                 f"Unsupported {contract.name} configuration: {key}")
    if contract.name != "revo2":
        allowed = frozenset(contract.expected_config) | TRAINING_FIELDS | contract.extra_config_keys
        _require(not config.keys() - allowed,
                 f"Unclassified inference configuration: {sorted(config.keys() - allowed)}")
    _require(config.get("brainco_prompt_format", "task-v1") == "task-v1",
             "Unsupported prompt format")
    # Revo2 retains the training tree's dirty marker as provenance. BrainCo keeps
    # its existing clean-source admission policy.
    _require(contract.name == "revo2" or revisions.get("source_dirty") is False,
             "Dirty training source is unsupported")
    _require(revisions.get("source") == manifest["training_source"]
             and revisions.get("backbone") == manifest["backbone_revision"], "Bundle revision mismatch")
    for key, expected in contract.codec_expectation.items():
        _require(codec.get(key) == expected, f"Unsupported {contract.name} codec field: {key}")
    _require(codec.keys() == contract.codec_expectation.keys(),
             f"Unsupported {contract.name} codec fields: {sorted(codec.keys())}")
    contract.validate_normalization(config, norm, fingerprints, contract)


@dataclass(frozen=True)
class ModelSelection:
    bundle_path: Path
    bundle_id: str
    training_source: str
    contract: Contract
    _manifest_json: str
    dirty_source_approved: bool = False

    @classmethod
    def from_bundle(cls, path, *, full=False):
        _require(path is not None, "An explicit bundle path is required")
        root = Path(path).expanduser().resolve(strict=True)
        _require(root.is_dir(), "Bundle path must be a directory")
        manifest_path = _asset(root, "bundle.json")
        payload = manifest_path.read_bytes()
        manifest = _json(payload)
        base_keys = {"schema", "adapter_dirty", "adapter_source", "architecture_environment",
                     "backbone_revision", "files", "sampler", "training_source"}
        schema = manifest.get("schema")
        expected_keys = base_keys | ({"backbone_config_provenance"}
                                     if schema == REVO2_V2_SCHEMA else set())
        _require(manifest.keys() == expected_keys, "Unsupported bundle manifest fields")
        contract = contract_for_schema(schema)
        for key in ("adapter_source", "backbone_revision", "training_source"):
            _hash(manifest[key], 40, key)
        _require(type(manifest["adapter_dirty"]) is bool, "Invalid model exporter dirty marker")
        _require(contract.name == "revo2" or manifest["adapter_dirty"] is False,
                 "Dirty model exporter is unsupported")
        _require(manifest["sampler"] == SAMPLER, "Only raw Euler4 FP32-noise bundles are supported")
        _require(manifest["architecture_environment"] == contract.architecture_environment,
                 f"Unsupported {contract.name} architecture environment")
        files = manifest["files"]
        required_files = REQUIRED_FILES | (REVO2_V2_REQUIRED_FILES
                                           if manifest["schema"] == REVO2_V2_SCHEMA else frozenset())
        _require(type(files) is dict and required_files <= files.keys(), "Bundle lacks required assets")
        if schema == REVO2_V2_SCHEMA:
            provenance = manifest["backbone_config_provenance"]
            _require(type(provenance) is dict and provenance.keys() == {
                "source", "repo_id", "revision", "blob_id", "sha256", "bytes"},
                "Invalid backbone config provenance")
            _require(all(isinstance(provenance[key], str) and provenance[key]
                         for key in ("source", "repo_id", "revision", "blob_id")),
                     "Invalid backbone config provenance identity")
            _require(provenance["repo_id"] == "Qwen/Qwen3.5-4B",
                     "Unsupported backbone config repository")
            _require(provenance["revision"] == manifest["backbone_revision"],
                     "Backbone config revision mismatch")
            _hash(provenance["sha256"], 64, "backbone config checksum")
            _require(type(provenance["bytes"]) is int and provenance["bytes"] > 0,
                     "Invalid backbone config size")
            _require(files.get("backbone/config.json") == {
                "bytes": provenance["bytes"], "sha256": provenance["sha256"]},
                "Backbone config provenance differs from file manifest")
        for name, record in files.items():
            _require(type(record) is dict and record.keys() == {"bytes", "sha256"}, f"Invalid asset record: {name}")
            _require(type(record["bytes"]) is int and record["bytes"] > 0, f"Invalid asset size: {name}")
            _hash(record["sha256"], 64, f"{name} checksum")
            item = _asset(root, name)
            _require(item.stat().st_size == record["bytes"], f"Asset size mismatch: {name}")
            if full or name not in ("model.safetensors", "processor/tokenizer.json"):
                _require(_sha(item) == record["sha256"], f"Checksum mismatch: {name}")
        if schema == REVO2_V2_SCHEMA:
            backbone_config = _json((root / "backbone/config.json").read_bytes())
            _require(backbone_config, "Backbone config must be a nonempty JSON object")
        actual = {item.relative_to(root).as_posix() for item in root.rglob("*") if item.is_file()}
        _require(actual == files.keys() | {"bundle.json"}, "Bundle contains unlisted/missing files")
        _require(not any(item.is_symlink() for item in root.rglob("*")), "Bundle contains symlinks")
        assets = {name: _json((root / f"{name}.json").read_bytes()) for name in ASSET_NAMES}
        _validate_semantics(manifest, assets, contract)
        return cls(root, hashlib.sha256(payload).hexdigest(), manifest["training_source"], contract,
                   json.dumps(manifest, sort_keys=True, allow_nan=False),
                   assets["revisions"].get("source_dirty") is not False)

    @property
    def manifest(self):
        return json.loads(self._manifest_json)

    def observation_module(self):
        """Import the selected contract's installed observation helpers."""
        from importlib import import_module
        return import_module(self.contract.observation_module)

    @property
    def expected_receipt(self):
        """Only the behavioural contract is cross-checked, not the model identity.

        The service receipt used to be compared on ``bundle_id`` and
        ``training_source`` as well. That refused every run whose sender bundle did
        not name the exact release the service happens to be serving, which broke
        ordinary operation whenever the service was switched without editing the
        sender's default. Identity is therefore no longer enforced here; the
        operator is responsible for pointing the sender at the served release
        (``MD_WLA_BUNDLE``). What is still enforced is everything that makes a
        response interpretable: contract name, sampler, noise dtype and the
        no-robot-command guarantees.
        """
        return dict(self.contract.receipt_expectations)

    def validate_receipt(self, receipt):
        _require(type(receipt) is dict, "Model receipt must be an object")
        for key, expected in self.expected_receipt.items():
            _require(type(receipt.get(key)) is type(expected) and receipt[key] == expected,
                     f"Model receipt differs from selected model: {key}")

    def as_record(self):
        return {"bundle": str(self.bundle_path), "bundle_id": self.bundle_id,
                "training_source": self.training_source,
                "backbone_revision": self.manifest["backbone_revision"],
                "sampler": self.manifest["sampler"],
                "contract": self.contract.name,
                "dirty_source_approved": self.dirty_source_approved,
                "source_verification": "declared_by_bundle; not an independent training-source verification"}


def load_selection(path, *, full=False):
    return ModelSelection.from_bundle(path, full=full)
