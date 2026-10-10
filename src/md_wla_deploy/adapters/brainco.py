"""Pure metadata BrainCo adapter. No import of torch, numpy, or md_wla."""
import hashlib
import json
import math
from pathlib import Path

from ..errors import Code, require
from ..io import digest, read_json, safe_file, sha256
from ..schemas import CONTRACT, fields, file_manifest, hash_value

REQUIRED = {"model.safetensors", "model_config.yaml", "resolved_config.json", "revisions.json",
            "codec.json", "normalization.json", "fingerprints.json", "processor/chat_template.jinja",
            "processor/processor_config.json", "processor/tokenizer.json", "processor/tokenizer_config.json"}
FLAGS = {"MD_WLA_DIAGNOSTIC_ACTION_ENCODER_TIME": "1", "MD_WLA_DIAGNOSTIC_ACTION_EXPERT_MASK": "0",
         "MD_WLA_DIAGNOSTIC_ACTION_EXPERT_V2": "1", "MD_WLA_DIAGNOSTIC_PI05_GATED_TIME": "1",
         "MD_WLA_DIAGNOSTIC_RESIDUAL_N17_MIGRATION": "1"}


def inspect_bundle(root, *, scope="metadata"):
    require(scope in {"metadata", "full"}, "Invalid verification scope")
    root = Path(root).resolve()
    manifest_path = safe_file(root, "bundle.json")
    manifest = read_json(manifest_path)
    fields(manifest, {"schema", "adapter_dirty", "adapter_source", "architecture_environment", "backbone_revision",
                      "files", "sampler", "training_source"}, label="bundle manifest")
    require(manifest["schema"] == "brainco.g1.bundle.v1", "Unsupported bundle schema", Code.UNSUPPORTED)
    for key in ("adapter_source", "backbone_revision", "training_source"):
        hash_value(manifest[key], 40)
    require(manifest["adapter_dirty"] is False, "Dirty exporter is unsupported", Code.UNSUPPORTED)
    require(manifest["sampler"] == {"name": "euler", "noise_dtype": "float32", "steps": 4, "weights": "raw"},
            "Only raw Euler4 FP32 noise supported", Code.UNSUPPORTED)
    require(manifest["architecture_environment"] == FLAGS, "Unsupported architecture environment", Code.UNSUPPORTED)
    file_manifest(manifest["files"])
    require(REQUIRED <= manifest["files"].keys(), "Bundle lacks required assets", Code.MISSING)
    for name, record in manifest["files"].items():
        path = safe_file(root, name)
        require(path.stat().st_size == record["bytes"], f"Asset size mismatch: {name}", Code.INTEGRITY)
        # Metadata mode hashes only small semantic/config assets, never weights/tokenizer binaries.
        if scope == "full" or name.endswith(".json") and not name.startswith("processor/"):
            require(sha256(path) == record["sha256"], f"Checksum mismatch: {name}", Code.INTEGRITY)
    actual_files = {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()}
    require(actual_files == set(manifest["files"]) | {"bundle.json"},
            "Bundle contains unlisted or missing files", Code.INTEGRITY)
    # Reject dangling links and directory links too, even if not referenced by the manifest.
    for path in root.rglob("*"):
        require(not path.is_symlink() or path.resolve().is_relative_to(root) and path.exists(),
                f"Bundle contains escaping/dangling link: {path}", Code.INTEGRITY)
    assets = {name: read_json(root / f"{name}.json") for name in
              ("resolved_config", "revisions", "codec", "normalization", "fingerprints")}
    validate_assets(manifest, assets)
    return {"bundle_id": sha256(manifest_path), "manifest": manifest, "assets": assets, "scope": scope}


def validate_assets(manifest, assets):
    config, revisions, codec, norm, fp = (assets[k] for k in
                                        ("resolved_config", "revisions", "codec", "normalization", "fingerprints"))
    expected = {"mode": "brainco-action", "action_width": 128, "action_valid_steps": 30,
                "action_padded_steps": 50, "state_history_frames": 4, "max_state_dim": 64,
                "belief": {"mode": "baseline"}, "motion_column": "action.body_token",
                "action_codec": CONTRACT["codec"], "action_architecture": "n17-v2-pi05-16",
                "evaluation_sampling_steps": 4}
    for key, value in expected.items():
        require(config.get(key) == value and type(config.get(key)) is type(value),
                f"Unsupported BrainCo {key}", Code.UNSUPPORTED)
    require(config.get("video") == {"max_long_edge": 640}, "Unsupported video semantics", Code.UNSUPPORTED)
    # Classify fields explicitly: unclassified additions need review, never name-based guesses.
    # Training fields remain byte-for-byte in the bundle and never enter runtime argv/env.
    training_only = {"action_lr", "backbone_lr", "train_action", "train_backbone", "group_loss",
                     "objective_weights", "sampling_strategy", "target_epochs", "learning_rate", "optimizer",
                     "batch_size", "checkpoint_interval", "early_stopping_patience_evaluations",
                     "evaluation_interval", "gradient_accumulation_steps", "lr_min_ratio", "lr_schedule",
                     "lr_warmup_steps", "max_grad_norm", "max_steps", "run_name", "schema_version", "seed",
                     "tasks", "weight_decay", "source_revision", "split_hash", "statistics_hash"}
    supported_semantics = set(expected) | {"video", "brainco_prompt_format", "model_config", "data_profile"}
    unclassified = config.keys() - training_only - supported_semantics
    require(not unclassified, f"Unknown inference semantic or unclassified training fields: {sorted(unclassified)}",
            Code.UNSUPPORTED)
    require(config.get("brainco_prompt_format", "task-v1") == "task-v1",
            "Unsupported prompt format; source-static-v1 requires a new runtime", Code.UNSUPPORTED)
    require(revisions.get("source_dirty") is False, "Dirty training source unsupported", Code.UNSUPPORTED)
    require(revisions.get("source") == manifest["training_source"]
            and revisions.get("backbone") == manifest["backbone_revision"], "Manifest/source mismatch", Code.INTEGRITY)
    require(codec == {"name": CONTRACT["codec"], "action_width": 128, "horizon": 50,
                      "active_slots": CONTRACT["active_slots"], "state_layout": "canonical-state64-v1"},
            "Codec/masks/state layout mismatch", Code.UNSUPPORTED)
    for key in ("source_revision", "split_hash", "statistics_hash"):
        hash_value(config.get(key), 40 if key == "source_revision" else 64)
        require(norm.get(key) == config[key], f"Normalization {key} mismatch", Code.INTEGRITY)
    require(fp.get("split") == config["split_hash"] and fp.get("statistics") == config["statistics_hash"],
            "Fingerprint identity mismatch", Code.INTEGRITY)
    require(norm.get("version") == "brainco-sonic10-normalization-v1"
            and norm.get("motion") == CONTRACT["motion_normalization"], "Unsupported normalization", Code.UNSUPPORTED)
    for name, indices in (("hand", list(range(65, 71)) + list(range(72, 78))),
                          ("state", list(range(29)) + list(range(48, 60)))):
        stats = norm.get(name, {})
        require(stats.get("canonical_indices") == indices and stats.get("clip") == 5,
                f"Unsupported {name} normalization layout/clip", Code.UNSUPPORTED)
        for key in ("mean", "std"):
            values = stats.get(key)
            require(type(values) is list and len(values) == len(indices) and all(
                type(x) in (int, float) and math.isfinite(x) and (key != "std" or x > 0) for x in values),
                f"Invalid {name} {key}", Code.INTEGRITY)
        require(type(stats.get("count")) is int and stats["count"] > 0, "Invalid normalization count", Code.INTEGRITY)
    unsigned = {k: v for k, v in norm.items() if k != "statistics_hash"}
    training_bytes = (json.dumps(unsigned, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode()
    require(hashlib.sha256(training_bytes).hexdigest() == norm["statistics_hash"],
            "Statistics payload hash mismatch", Code.INTEGRITY)


def validate_receipt(receipt, snapshot):
    require(type(receipt) is dict, "Worker receipt must be an object", Code.INTEGRITY)
    for key in ("bundle_id", "training_source"):
        require(receipt.get(key) == snapshot["checkpoint"][key], f"Worker receipt {key} mismatch", Code.INTEGRITY)
    for key, expected in {"belief": "baseline", "sampling_steps": 4, "noise_dtype": "float32",
                          "robot_command_sockets": 0, "mode": "no_robot"}.items():
        require(receipt.get(key) == expected and type(receipt.get(key)) is type(expected),
                f"Worker receipt {key} violates no-robot contract", Code.INTEGRITY)
    if "runtime" in snapshot:
        require(receipt.get("torch_version") == snapshot["runtime"]["dependencies"]["torch"],
                "Worker torch version differs from registered runtime", Code.INTEGRITY)


def server_argv(paths, site):
    return [paths["python"], "-I", "-B", "-m", "md_wla.deploy.brainco.policy_server",
            "--bundle", paths["bundle"], "--model-path", paths["model_path"],
            "--device", site["device"], "--host", "127.0.0.1", "--port", str(site["port"]), "--no-robot"]
