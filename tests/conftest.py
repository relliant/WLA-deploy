"""Tiny synthetic assets are test-only and cannot pass real runtime verification."""
import copy
import hashlib
import json
from pathlib import Path

import pytest

from md_wla_deploy.adapters.brainco import FLAGS
from md_wla_deploy.io import atomic_json, sha256
from md_wla_deploy.schemas import CONTRACT


@pytest.fixture
def bundle_factory(tmp_path):
    def make(name="bundle", source="1" * 40):
        root = tmp_path / name
        norm = {"version": "brainco-sonic10-normalization-v1", "source_revision": "3" * 40,
                "split_hash": "4" * 64, "motion": CONTRACT["motion_normalization"]}
        for kind, indices in (("hand", list(range(65, 71)) + list(range(72, 78))),
                              ("state", list(range(29)) + list(range(48, 60)))):
            norm[kind] = {"mean": [0.0] * len(indices), "std": [1.0] * len(indices),
                          "canonical_indices": indices, "count": 1, "clip": 5, "constant_indices": []}
        norm["statistics_hash"] = hashlib.sha256((json.dumps(norm, ensure_ascii=False, sort_keys=True,
                                                separators=(",", ":")) + "\n").encode()).hexdigest()
        config = {"mode": "brainco-action", "action_architecture": "n17-v2-pi05-16", "action_codec": CONTRACT["codec"],
                  "belief": {"mode": "baseline"}, "action_width": 128, "action_valid_steps": 30,
                  "action_padded_steps": 50, "state_history_frames": 4, "max_state_dim": 64,
                  "motion_column": "action.body_token", "evaluation_sampling_steps": 4,
                  "video": {"max_long_edge": 640}, "source_revision": "3" * 40, "split_hash": "4" * 64,
                  "statistics_hash": norm["statistics_hash"], "sampling_strategy": "fixture", "target_epochs": 7}
        assets = {"normalization.json": norm, "resolved_config.json": config,
                  "revisions.json": {"source": source, "backbone": "2" * 40, "source_dirty": False},
                  "codec.json": {"name": CONTRACT["codec"], "action_width": 128, "horizon": 50,
                                 "active_slots": CONTRACT["active_slots"], "state_layout": "canonical-state64-v1"},
                  "fingerprints.json": {"split": "4" * 64, "statistics": norm["statistics_hash"]},
                  "processor/processor_config.json": {}, "processor/tokenizer.json": {},
                  "processor/tokenizer_config.json": {}}
        for filename, value in assets.items():
            atomic_json(root / filename, value)
        for filename in ("model.safetensors", "model_config.yaml", "processor/chat_template.jinja"):
            path = root / filename
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("test-only-synthetic-asset")
        files = {p.relative_to(root).as_posix(): {"bytes": p.stat().st_size, "sha256": sha256(p)}
                 for p in root.rglob("*") if p.is_file()}
        atomic_json(root / "bundle.json", {"schema": "brainco.g1.bundle.v1", "files": files,
                    "adapter_dirty": False, "adapter_source": "5" * 40, "training_source": source,
                    "backbone_revision": "2" * 40, "architecture_environment": FLAGS,
                    "sampler": {"name": "euler", "steps": 4, "weights": "raw", "noise_dtype": "float32"}})
        return root
    return make


@pytest.fixture
def identity():
    return {"schema": "wla.deploy.identity.v1", "family": "brainco-baseline-v1",
            "origin": {"job": 1, "task": 2, "owner": "test-only", "step": 3},
            "contract": copy.deepcopy(CONTRACT), "provenance": {"status": "declared", "evidence": []}}


@pytest.fixture
def deployment(tmp_path, bundle_factory, identity):
    from md_wla_deploy.registry import Registry
    root = tmp_path / "repo"
    bundle = bundle_factory()
    registry = Registry(root)
    cp = registry.register(bundle, "test-a", identity)
    runtime = {"schema": "wla.deploy.runtime.v1", "id": "runtime-a", "family": "brainco-baseline-v1",
               "source": "6" * 40, "wheel_sha256": "7" * 64,
               "module_files": {"__init__.py": {"bytes": 1, "sha256": "8" * 64}},
               "architecture": "x86_64", "python_version": "3.12.0",
               "dependencies": {"torch": "2.8.0+cu128", "transformers": "5.3.0"},
               "environment": FLAGS, "provenance": {"status": "declared", "evidence": []}}
    atomic_json(root / "configs/runtimes/runtime-a.json", runtime)
    template = {"schema": "brainco.g1.source_lock.v1", "formal": False,
                "components": {name: {"repository": "https://example.org/source", "source_commit": "6" * 40,
                               "artifact_sha256": "7" * 64, "dirty": False, "pushed": False}
                               for name in ("md_wla", "sonic", "revo2")},
                "assets": dict.fromkeys(("bundle", "weights", "normalization", "split", "decoder", "sdk_wheel",
                         "calibration", "training_source", "backbone_revision", "dataset_revision")), "environment_digest": None}
    atomic_json(tmp_path / "source-lock.json", template)
    site = {"schema": "wla.deploy.site.v1", "id": "cpu-test", "host": "127.0.0.1", "port": 8766, "device": "cpu",
            "artifact_root": str(tmp_path), "bundles": {cp["bundle_id"]: bundle.name},
            "runtimes": {"runtime-a": {"python": "/never-execute/bin/python", "module_root": "/not-installed/md_wla",
                         "wheel": "/missing/runtime.whl", "environment_receipt": "/missing/receipt.json"}},
            "backbones": {"2" * 40: "/missing/backbone"}, "trace": "/missing/trace",
            "source_lock_template": str(tmp_path / "source-lock.json")}
    atomic_json(root / "configs/sites/cpu-test.json", site)
    return registry, cp, runtime, site
