"""Lightweight, explicit selection of compatible BrainCo deployment bundles.

This module imports no model runtime, torch, networking or robot SDK. Identity
is derived from the selected manifest, never from a training-job allowlist.
Metadata verification does not hash large weights; the installed model loader
retains responsibility for full verification and strict weight loading.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import math
from pathlib import Path, PurePosixPath
import re

DEFAULT_MODEL_URL = "http://127.0.0.1:18077"
ARCHITECTURE_ENVIRONMENT = {
    "MD_WLA_DIAGNOSTIC_ACTION_ENCODER_TIME": "1",
    "MD_WLA_DIAGNOSTIC_ACTION_EXPERT_MASK": "0",
    "MD_WLA_DIAGNOSTIC_ACTION_EXPERT_V2": "1",
    "MD_WLA_DIAGNOSTIC_PI05_GATED_TIME": "1",
    "MD_WLA_DIAGNOSTIC_RESIDUAL_N17_MIGRATION": "1",
}
SAMPLER = {"name": "euler", "noise_dtype": "float32", "steps": 4, "weights": "raw"}
REQUIRED_FILES = frozenset({
    "model.safetensors", "model_config.yaml", "resolved_config.json", "revisions.json",
    "codec.json", "normalization.json", "fingerprints.json", "processor/chat_template.jinja",
    "processor/processor_config.json", "processor/tokenizer.json", "processor/tokenizer_config.json",
})
EXPECTED_CONFIG = {
    "mode": "brainco-action", "action_width": 128, "action_valid_steps": 30,
    "action_padded_steps": 50, "state_history_frames": 4, "max_state_dim": 64,
    "belief": {"mode": "baseline"}, "motion_column": "action.body_token",
    "action_codec": "brainco-psi-sonic10-action128-v1",
    "action_architecture": "n17-v2-pi05-16", "evaluation_sampling_steps": 4,
    "video": {"max_long_edge": 640},
}
TRAINING_FIELDS = frozenset({
    "action_lr", "backbone_lr", "train_action", "train_backbone", "group_loss",
    "objective_weights", "sampling_strategy", "target_epochs", "learning_rate", "optimizer",
    "batch_size", "checkpoint_interval", "early_stopping_patience_evaluations",
    "evaluation_interval", "gradient_accumulation_steps", "lr_min_ratio", "lr_schedule",
    "lr_warmup_steps", "max_grad_norm", "max_steps", "run_name", "schema_version", "seed",
    "tasks", "weight_decay", "source_revision", "split_hash", "statistics_hash",
})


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


def _validate_semantics(manifest, assets):
    config, revisions, codec, norm, fingerprints = (assets[k] for k in
        ("resolved_config", "revisions", "codec", "normalization", "fingerprints"))
    for key, expected in EXPECTED_CONFIG.items():
        _require(type(config.get(key)) is type(expected) and config[key] == expected,
                 f"Unsupported BrainCo configuration: {key}")
    allowed = EXPECTED_CONFIG.keys() | TRAINING_FIELDS | {"brainco_prompt_format", "model_config", "data_profile"}
    _require(not config.keys() - allowed, f"Unclassified inference configuration: {sorted(config.keys() - allowed)}")
    _require(config.get("brainco_prompt_format", "task-v1") == "task-v1", "Unsupported BrainCo prompt format")
    _require(revisions.get("source_dirty") is False, "Dirty training source is unsupported")
    _require(revisions.get("source") == manifest["training_source"]
             and revisions.get("backbone") == manifest["backbone_revision"], "Bundle revision mismatch")
    _require(codec == {"name": EXPECTED_CONFIG["action_codec"], "action_width": 128,
                       "horizon": 50, "active_slots": list(range(64)) + list(range(65, 71)) + list(range(72, 78)),
                       "state_layout": "canonical-state64-v1"}, "Unsupported codec/masks/state layout")
    for key, length in (("source_revision", 40), ("split_hash", 64), ("statistics_hash", 64)):
        _hash(config.get(key), length, key)
        _require(norm.get(key) == config[key], f"Normalization {key} mismatch")
    _require(fingerprints.get("split") == config["split_hash"]
             and fingerprints.get("statistics") == config["statistics_hash"], "Fingerprint mismatch")
    _require(norm.get("version") == "brainco-sonic10-normalization-v1"
             and norm.get("motion") == {"method": "fixed_fsq64", "low": -1.0, "high": 0.9375},
             "Unsupported normalization")
    for name, indices in (("hand", list(range(65, 71)) + list(range(72, 78))),
                          ("state", list(range(29)) + list(range(48, 60)))):
        stats = norm.get(name, {})
        _require(type(stats) is dict and stats.get("canonical_indices") == indices and stats.get("clip") == 5,
                 f"Unsupported {name} normalization layout/clip")
        for key in ("mean", "std"):
            values = stats.get(key)
            _require(type(values) is list and len(values) == len(indices) and all(
                type(x) in (int, float) and math.isfinite(x) and (key != "std" or x > 0) for x in values),
                f"Invalid {name} {key}")
        _require(type(stats.get("count")) is int and stats["count"] > 0, f"Invalid {name} sample count")
    unsigned = {key: value for key, value in norm.items() if key != "statistics_hash"}
    payload = (json.dumps(unsigned, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode()
    _require(hashlib.sha256(payload).hexdigest() == norm["statistics_hash"], "Statistics payload hash mismatch")


@dataclass(frozen=True)
class ModelSelection:
    bundle_path: Path
    bundle_id: str
    training_source: str
    _manifest_json: str

    @classmethod
    def from_bundle(cls, path, *, full=False):
        _require(path is not None, "An explicit bundle path is required")
        root = Path(path).expanduser().resolve(strict=True)
        _require(root.is_dir(), "Bundle path must be a directory")
        manifest_path = _asset(root, "bundle.json")
        payload = manifest_path.read_bytes()
        manifest = _json(payload)
        expected_keys = {"schema", "adapter_dirty", "adapter_source", "architecture_environment",
                         "backbone_revision", "files", "sampler", "training_source"}
        _require(manifest.keys() == expected_keys, "Unsupported bundle manifest fields")
        _require(manifest["schema"] == "brainco.g1.bundle.v1", "Unsupported bundle schema")
        for key in ("adapter_source", "backbone_revision", "training_source"):
            _hash(manifest[key], 40, key)
        _require(manifest["adapter_dirty"] is False, "Dirty model exporter is unsupported")
        _require(manifest["sampler"] == SAMPLER, "Only raw Euler4 FP32-noise bundles are supported")
        _require(manifest["architecture_environment"] == ARCHITECTURE_ENVIRONMENT,
                 "Unsupported architecture environment")
        files = manifest["files"]
        _require(type(files) is dict and REQUIRED_FILES <= files.keys(), "Bundle lacks required assets")
        for name, record in files.items():
            _require(type(record) is dict and record.keys() == {"bytes", "sha256"}, f"Invalid asset record: {name}")
            _require(type(record["bytes"]) is int and record["bytes"] > 0, f"Invalid asset size: {name}")
            _hash(record["sha256"], 64, f"{name} checksum")
            item = _asset(root, name)
            _require(item.stat().st_size == record["bytes"], f"Asset size mismatch: {name}")
            if full or name not in ("model.safetensors", "processor/tokenizer.json"):
                _require(_sha(item) == record["sha256"], f"Checksum mismatch: {name}")
        actual = {item.relative_to(root).as_posix() for item in root.rglob("*") if item.is_file()}
        _require(actual == files.keys() | {"bundle.json"}, "Bundle contains unlisted/missing files")
        _require(not any(item.is_symlink() for item in root.rglob("*")), "Bundle contains symlinks")
        assets = {name: _json((root / f"{name}.json").read_bytes()) for name in
                  ("resolved_config", "revisions", "codec", "normalization", "fingerprints")}
        _validate_semantics(manifest, assets)
        return cls(root, hashlib.sha256(payload).hexdigest(), manifest["training_source"],
                   json.dumps(manifest, sort_keys=True, allow_nan=False))

    @property
    def manifest(self):
        return json.loads(self._manifest_json)

    @property
    def expected_receipt(self):
        return {"bundle_id": self.bundle_id, "training_source": self.training_source,
                "belief": "baseline", "sampling_steps": 4, "noise_dtype": "float32",
                "mode": "no_robot", "robot_command_sockets": 0}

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
                "source_verification": "declared_by_bundle; not an independent training-source verification"}


def load_selection(path, *, full=False):
    return ModelSelection.from_bundle(path, full=full)
