"""Local-only fixtures for the Thor launcher's run-directory precondition.

The deployed hosts keep a group-writable experiments/ directory; only the
per-launch run directory must be private. These tests pin that behaviour without
touching a host, a bundle, a port or the model.
"""
import importlib.util
import os
from pathlib import Path
import sys

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "launch_thor_model_service.py"
spec = importlib.util.spec_from_file_location("launch_thor_model_service", SCRIPT)
launcher = importlib.util.module_from_spec(spec)
spec.loader.exec_module(launcher)


class Selection:
    def __init__(self, schema):
        self.manifest = {"schema": schema}


def test_v2_uses_bundle_construction_and_rejects_external_path(tmp_path):
    assert launcher.construction_for(Selection("g1.revo2.bundle.v2"), None) == ("bundle", None)
    with pytest.raises(ValueError, match="rejects external"):
        launcher.construction_for(Selection("g1.revo2.bundle.v2"), tmp_path)


def test_legacy_requires_explicit_existing_directory(tmp_path):
    with pytest.raises(ValueError, match="explicit --model-path"):
        launcher.construction_for(Selection("g1.revo2.bundle.v1"), None)
    backbone = tmp_path / "backbone"
    backbone.mkdir()
    assert launcher.construction_for(Selection("g1.revo2.bundle.v1"), backbone) == (
        "legacy_external", backbone.resolve())


def test_group_writable_experiments_is_accepted(tmp_path):
    root = tmp_path / "root"
    (root / "experiments").mkdir(parents=True)
    (root / "experiments").chmod(0o775)
    path = launcher.run_root(root)
    assert path == root / "experiments" / "service"
    assert path.is_dir()
    assert not path.stat().st_mode & 0o022


def test_creates_the_chain_when_experiments_is_absent(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    path = launcher.run_root(root)
    assert path.is_dir()


def test_rejects_a_group_writable_run_directory(tmp_path):
    root = tmp_path / "root"
    (root / "experiments" / "service").mkdir(parents=True)
    (root / "experiments" / "service").chmod(0o770)
    with pytest.raises(ValueError, match="not writable by others"):
        launcher.run_root(root)


def test_rejects_a_symlinked_run_directory(tmp_path):
    root = tmp_path / "root"
    (root / "experiments").mkdir(parents=True)
    real = tmp_path / "elsewhere"
    real.mkdir()
    (root / "experiments" / "service").symlink_to(real)
    with pytest.raises(ValueError, match="real directory"):
        launcher.run_root(root)
