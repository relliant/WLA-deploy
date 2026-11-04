#!/usr/bin/env python3
"""Strict, standard-library-only selection of one local GR00T checkpoint release."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import math
from pathlib import Path, PurePosixPath
import re


TRANSFER_SCHEMA = "gr00t.transfer.v1"
PROCESSOR_CLASS = "Gr00tN1d7Processor"
EMBODIMENT = "new_embodiment"
STATE_KEYS = ("body", "left_revo2", "right_revo2", "projected_gravity")
ACTION_KEYS = ("motion_token", "left_revo2", "right_revo2")
REQUIRED_FILES = frozenset(
    {
        "config.json",
        "embodiment_id.json",
        "model.safetensors.index.json",
        "processor_config.json",
        "statistics.json",
    }
)


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _json_bytes(payload, label):
    def pairs(items):
        value = {}
        for key, item in items:
            _require(key not in value, f"Duplicate JSON key in {label}: {key}")
            value[key] = item
        return value

    def constant(value):
        raise ValueError(f"Nonfinite JSON value in {label}: {value}")

    value = json.loads(payload, object_pairs_hook=pairs, parse_constant=constant)
    _require(type(value) is dict, f"{label} must be a JSON object")
    return value


def _sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(4 * 1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _asset(root, name):
    _require(type(name) is str and bool(name), "Manifest path must be a nonempty string")
    relative = PurePosixPath(name)
    _require(
        not relative.is_absolute() and relative.as_posix() == name and "\\" not in name,
        f"Invalid manifest path: {name!r}",
    )
    _require(
        not any(part in ("", ".", "..") for part in relative.parts),
        f"Invalid manifest path: {name!r}",
    )
    path = root.joinpath(*relative.parts)
    _require(path.is_file(), f"Missing checkpoint file: {name}")
    _require(path.resolve().is_relative_to(root), f"Checkpoint path escapes release: {name}")
    ancestors = (path, *path.parents)
    _require(
        not any(item.is_symlink() for item in ancestors if item == root or root in item.parents),
        f"Symlink checkpoint path is unsupported: {name}",
    )
    return path


def _validate_processor(processor):
    _require(
        set(processor) == {"processor_class", "processor_kwargs"},
        "Unsupported processor_config top-level fields",
    )
    _require(processor["processor_class"] == PROCESSOR_CLASS, "Unsupported processor class")
    kwargs = processor["processor_kwargs"]
    _require(type(kwargs) is dict, "processor_kwargs must be an object")
    modalities = kwargs.get("modality_configs")
    _require(
        type(modalities) is dict and EMBODIMENT in modalities,
        "Processor lacks new_embodiment contract",
    )
    contract = modalities[EMBODIMENT]
    _require(
        type(contract) is dict and set(contract) == {"video", "state", "action", "language"},
        "Unsupported new_embodiment modalities",
    )
    _require(
        contract["video"].get("delta_indices") == [0]
        and contract["video"].get("modality_keys") == ["ego_view"],
        "Unsupported video contract",
    )
    _require(
        contract["state"].get("delta_indices") == [0]
        and contract["state"].get("modality_keys") == list(STATE_KEYS),
        "Unsupported State44 contract",
    )
    _require(
        contract["action"].get("delta_indices") == list(range(40))
        and contract["action"].get("modality_keys") == list(ACTION_KEYS),
        "Unsupported Action76/horizon40 contract",
    )
    _require(
        contract["language"].get("delta_indices") == [0]
        and contract["language"].get("modality_keys") == ["annotation.human.task_description"],
        "Unsupported language contract",
    )
    _require(
        kwargs.get("max_state_dim") == 132 and kwargs.get("max_action_dim") == 132,
        "Unsupported internal padding dimensions",
    )
    _require(
        kwargs.get("max_action_horizon") == 40
        and kwargs.get("use_relative_action") is False
        and kwargs.get("clip_outliers") is True,
        "Unsupported action processor contract",
    )
    action_configs = contract["action"].get("action_configs")
    _require(
        type(action_configs) is list
        and len(action_configs) == 3
        and all(
            item == {"rep": "ABSOLUTE", "type": "NON_EEF", "format": "DEFAULT", "state_key": None}
            for item in action_configs
        ),
        "Unsupported absolute Action76 configuration",
    )


def _validate_statistics(statistics):
    embodiment = statistics.get(EMBODIMENT)
    _require(
        type(embodiment) is dict
        and set(embodiment) == {"state", "action", "relative_action"}
        and embodiment["relative_action"] == {},
        "Unsupported new_embodiment statistics",
    )
    for modality, widths in (
        ("state", dict(zip(STATE_KEYS, (29, 6, 6, 3)))),
        ("action", dict(zip(ACTION_KEYS, (64, 6, 6)))),
    ):
        values = embodiment[modality]
        _require(
            type(values) is dict and set(values) == set(widths),
            f"Unsupported {modality} statistics fields",
        )
        for key, width in widths.items():
            record = values[key]
            _require(
                type(record) is dict and set(record) == {"min", "max", "mean", "std", "q01", "q99"},
                f"Unsupported statistics record: {modality}.{key}",
            )
            _require(
                all(
                    type(vector) is list
                    and len(vector) == width
                    and all(type(item) in (int, float) and math.isfinite(item) for item in vector)
                    for vector in record.values()
                ),
                f"Invalid statistics vector: {modality}.{key}",
            )


@dataclass(frozen=True)
class Gr00tModelSelection:
    checkpoint_path: Path
    manifest_sha256: str
    source: str
    host: str
    files: tuple

    @classmethod
    def from_checkpoint(cls, path, *, verify_hashes=True):
        _require(path is not None, "An explicit checkpoint path is required")
        root = Path(path).expanduser().resolve(strict=True)
        _require(root.is_dir(), "Checkpoint path must be a directory")
        _require(
            not Path(path).expanduser().absolute().is_symlink(),
            "Symlink checkpoint root is unsupported",
        )
        manifest_path = _asset(root, "transfer_manifest.json")
        payload = manifest_path.read_bytes()
        manifest = _json_bytes(payload, "transfer_manifest.json")
        _require(
            set(manifest) == {"files", "host", "kind", "schema", "source"},
            "Unsupported transfer manifest fields",
        )
        _require(
            manifest["schema"] == TRANSFER_SCHEMA and manifest["kind"] == "checkpoint",
            "Unsupported transfer manifest schema/kind",
        )
        _require(type(manifest["host"]) is str and manifest["host"], "Invalid source host")
        _require(
            type(manifest["source"]) is str and manifest["source"].startswith("/"),
            "Invalid source checkpoint path",
        )
        records = manifest["files"]
        _require(type(records) is list and records, "Transfer manifest files must be nonempty")
        _require(
            [record.get("path") for record in records]
            == sorted(record.get("path") for record in records),
            "Transfer manifest paths must be sorted",
        )
        names = []
        for record in records:
            _require(
                type(record) is dict and set(record) == {"path", "sha256", "size"},
                "Invalid transfer file record",
            )
            name = record["path"]
            _require(name != "transfer_manifest.json", "Manifest must not list itself")
            _require(name not in names, f"Duplicate transfer file: {name}")
            _require(
                type(record["size"]) is int and record["size"] > 0, f"Invalid transfer size: {name}"
            )
            _require(
                type(record["sha256"]) is str
                and re.fullmatch(r"[0-9a-f]{64}", record["sha256"]) is not None,
                f"Invalid transfer hash: {name}",
            )
            item = _asset(root, name)
            _require(item.stat().st_size == record["size"], f"Size mismatch: {name}")
            if verify_hashes:
                _require(_sha256(item) == record["sha256"], f"SHA-256 mismatch: {name}")
            names.append(name)
        _require(REQUIRED_FILES <= set(names), "Checkpoint lacks required inference files")
        actual = {item.relative_to(root).as_posix() for item in root.rglob("*") if item.is_file()}
        _require(
            actual == set(names) | {"transfer_manifest.json"},
            "Checkpoint contains unlisted or missing files",
        )
        index = _json_bytes(
            _asset(root, "model.safetensors.index.json").read_bytes(),
            "model.safetensors.index.json",
        )
        _require(
            set(index) == {"metadata", "weight_map"} and type(index["weight_map"]) is dict,
            "Unsupported safetensors index",
        )
        shards = set(index["weight_map"].values())
        _require(shards and all(type(name) is str for name in shards), "Invalid weight map")
        _require(shards <= set(names), "Safetensors index names an unverified shard")
        for name in shards:
            _asset(root, name)
        processor = _json_bytes(
            _asset(root, "processor_config.json").read_bytes(), "processor_config.json"
        )
        _validate_processor(processor)
        config = _json_bytes(_asset(root, "config.json").read_bytes(), "config.json")
        _require(
            config.get("action_horizon") == 40
            and config.get("max_state_dim") == 132
            and config.get("max_action_dim") == 132
            and config.get("model_type") == "Gr00tN1d7"
            and config.get("exclude_state") is False,
            "Model and processor contract differ",
        )
        embodiment_ids = _json_bytes(
            _asset(root, "embodiment_id.json").read_bytes(), "embodiment_id.json"
        )
        _require(embodiment_ids.get(EMBODIMENT) == 10, "Unexpected new_embodiment ID")
        statistics = _json_bytes(_asset(root, "statistics.json").read_bytes(), "statistics.json")
        _validate_statistics(statistics)
        return cls(
            root,
            hashlib.sha256(payload).hexdigest(),
            manifest["source"],
            manifest["host"],
            tuple(names),
        )

    @property
    def source_identity(self):
        return {
            "manifest_sha256": self.manifest_sha256,
            "source_host": self.host,
            "source_checkpoint": self.source,
        }

    def as_record(self):
        return {
            "checkpoint": str(self.checkpoint_path),
            **self.source_identity,
            "protocol": "gr00t.g1.revo2.v1",
            "state_width": 44,
            "action_width": 76,
            "horizon": 40,
            "control_hz": 50,
            "decoder_identity": "unknown",
            "physical_control_ready": False,
        }


def load_selection(path, *, verify_hashes=True):
    return Gr00tModelSelection.from_checkpoint(path, verify_hashes=verify_hashes)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("checkpoint", nargs="?")
    parser.add_argument("--skip-hashes", action="store_true")
    args = parser.parse_args()
    if args.checkpoint:
        print(
            json.dumps(
                load_selection(args.checkpoint, verify_hashes=not args.skip_hashes).as_record(),
                sort_keys=True,
            )
        )
