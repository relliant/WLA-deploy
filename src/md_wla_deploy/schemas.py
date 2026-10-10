"""Versioned outer schemas. These are deliberately separate from md_wla schemas."""
import re
from .errors import Code, require


VERSION = "wla.deploy.{}.v1"


def fields(value, required, optional=(), *, label="record"):
    require(type(value) is dict, f"{label} must be an object")
    require(not (set(required) - value.keys()), f"{label}: missing fields {sorted(set(required) - value.keys())}")
    require(not (value.keys() - set(required) - set(optional)),
            f"{label}: unknown fields {sorted(value.keys() - set(required) - set(optional))}")
    return value


def identifier(value):
    require(isinstance(value, str) and re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,127}", value),
            f"Invalid ID: {value!r}")
    return value


def hash_value(value, length=64):
    require(isinstance(value, str) and re.fullmatch(r"[0-9a-f]{%d}" % length, value),
            f"Expected lowercase {length}-character hash")
    return value


def schema(value, kind, required, optional=()):
    fields(value, {"schema", *required}, optional, label=kind)
    require(value["schema"] == VERSION.format(kind), f"Unsupported {kind} schema: {value['schema']}")
    return value


# Explicitly asserted from reviewed training semantics; absent defaults are never guessed.
CONTRACT = {
    "mode": "brainco-action", "belief": "baseline", "backbone": "Qwen3.5-4B",
    "action_expert": "n17-v2-pi05-16", "prompt_format": "task-v1",
    "state_input_shape": [4, 43], "state_shape": [4, 64],
    "history_order": "oldest-first", "history_offsets_s": [-1.5, -1.0, -0.5, 0.0],
    "synchronized_history": True, "image_long_edge": 640, "action_shape": [50, 128],
    "valid_steps": 30, "native_hz": 30,
    "active_slots": list(range(64)) + list(range(65, 71)) + list(range(72, 78)),
    "codec": "brainco-psi-sonic10-action128-v1", "motion_column": "action.body_token",
    "motion_normalization": {"method": "fixed_fsq64", "low": -1.0, "high": 0.9375},
    "hand_state_normalization": "mean_std_clip5", "model_dtype": "bfloat16",
    "state_dtype": "float32", "noise_dtype": "float32", "outer_autocast": False,
    "sampler": "euler", "sampling_steps": 4, "weights": "raw",
}


def contract(value):
    fields(value, CONTRACT, label="inference contract")
    for key, expected in CONTRACT.items():
        require(value[key] == expected and type(value[key]) is type(expected),
                f"Unsupported inference contract {key}: {value[key]!r}", Code.UNSUPPORTED)
    return value


def provenance(value):
    fields(value, {"status", "evidence"}, label="provenance")
    require(value["status"] in {"declared", "verified"}, "Invalid provenance status")
    require(type(value["evidence"]) is list, "Evidence must be an array")
    for item in value["evidence"]:
        fields(item, {"scope", "sha256"}, label="evidence reference")
        hash_value(item["sha256"])
        require(isinstance(item["scope"], str) and item["scope"], "Evidence scope required")
    require(value["status"] != "verified" or value["evidence"],
            "Verified provenance requires content-addressed evidence")
    require(value["status"] == "declared",
            "Verified provenance ingestion is not implemented; preserve claims as declared", Code.UNSUPPORTED)


def identity(value):
    schema(value, "identity", {"family", "origin", "contract", "provenance"}, {"predecessor"})
    require(value["family"] == "brainco-baseline-v1", "Unsupported adapter family", Code.UNSUPPORTED)
    fields(value["origin"], {"job", "task", "owner", "step"}, label="origin")
    for key in ("job", "task", "step"):
        require(type(value["origin"][key]) is int and value["origin"][key] >= 0, f"Invalid origin {key}")
    require(isinstance(value["origin"]["owner"], str) and value["origin"]["owner"], "Owner required")
    contract(value["contract"])
    provenance(value["provenance"])
    if "predecessor" in value:
        identifier(value["predecessor"])
    return value


def checkpoint(value):
    schema(value, "checkpoint", {"id", "identity", "bundle_id", "training_source", "exporter_source",
           "backbone_revision", "dataset_revision", "split_hash", "statistics_hash", "files", "registered_at"})
    identifier(value["id"])
    identity(value["identity"])
    for key in ("training_source", "exporter_source", "backbone_revision", "dataset_revision"):
        hash_value(value[key], 40)
    for key in ("bundle_id", "split_hash", "statistics_hash"):
        hash_value(value[key])
    file_manifest(value["files"])
    return value


def file_manifest(value):
    require(type(value) is dict and value, "Nonempty file manifest required")
    for name, record in value.items():
        require(isinstance(name, str), "File manifest keys must be strings")
        fields(record, {"bytes", "sha256"}, label=f"file {name}")
        require(type(record["bytes"]) is int and record["bytes"] >= 0, f"Invalid size: {name}")
        hash_value(record["sha256"])


ENV_ALLOWLIST = {
    "MD_WLA_DIAGNOSTIC_ACTION_ENCODER_TIME", "MD_WLA_DIAGNOSTIC_ACTION_EXPERT_MASK",
    "MD_WLA_DIAGNOSTIC_ACTION_EXPERT_V2", "MD_WLA_DIAGNOSTIC_PI05_GATED_TIME",
    "MD_WLA_DIAGNOSTIC_RESIDUAL_N17_MIGRATION",
}


def runtime(value):
    schema(value, "runtime", {"id", "family", "source", "wheel_sha256", "module_files",
           "architecture", "python_version", "dependencies", "environment", "provenance"})
    identifier(value["id"])
    require(value["family"] == "brainco-baseline-v1", "Unsupported runtime family", Code.UNSUPPORTED)
    hash_value(value["source"], 40)
    hash_value(value["wheel_sha256"])
    file_manifest(value["module_files"])
    require(value["architecture"] in {"x86_64", "aarch64"}, "Unsupported architecture")
    require(re.fullmatch(r"\d+\.\d+\.\d+", str(value["python_version"])), "Exact Python version required")
    require(type(value["dependencies"]) is dict and value["dependencies"], "Dependency versions required")
    for name, version in value["dependencies"].items():
        require(re.fullmatch(r"[A-Za-z0-9_.-]+", name) and isinstance(version, str) and version,
                "Invalid dependency version")
    require({"torch", "transformers"} <= value["dependencies"].keys(), "torch/transformers versions required")
    fields(value["environment"], ENV_ALLOWLIST, label="behavior environment")
    require(all(v in {"0", "1"} for v in value["environment"].values()), "Behavior flags must be 0/1 strings")
    provenance(value["provenance"])
    return value


def site(value):
    schema(value, "site", {"id", "host", "port", "device", "artifact_root", "bundles", "runtimes",
                          "backbones", "trace", "source_lock_template"})
    identifier(value["id"])
    require(value["host"] == "127.0.0.1", "Only loopback no-robot sites are supported", Code.UNSUPPORTED)
    require(type(value["port"]) is int and 1024 <= value["port"] <= 65535, "Invalid unprivileged port")
    require(value["device"] in {"cuda", "cpu"}, "Unsupported device")
    for key in ("artifact_root", "trace", "source_lock_template"):
        require(isinstance(value[key], str) and value[key], f"Site path required: {key}")
    for key in ("bundles", "runtimes", "backbones"):
        require(type(value[key]) is dict, f"{key} must be an object")
    for bundle_id, locator in value["bundles"].items():
        hash_value(bundle_id)
        require(isinstance(locator, str) and locator, "Invalid bundle locator")
    for revision, locator in value["backbones"].items():
        hash_value(revision, 40)
        require(isinstance(locator, str) and locator, "Invalid backbone locator")
    for rid, binding in value["runtimes"].items():
        identifier(rid)
        fields(binding, {"python", "module_root", "wheel", "environment_receipt"}, label="runtime binding")
        require(all(isinstance(v, str) and v for v in binding.values()), "Runtime binding paths required")
    return value
