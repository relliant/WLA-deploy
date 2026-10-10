import copy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import json
import zipfile

import pytest
from md_wla_deploy.errors import Code, DeployError
from md_wla_deploy.io import atomic_json, sha256
from md_wla_deploy.resolve import resolve
from md_wla_deploy.verify import verify, verify_runtime


@pytest.fixture
def runtime_files(tmp_path, deployment):
    registry, cp, runtime, site = deployment
    module = tmp_path / "installed/md_wla"
    module.mkdir(parents=True)
    (module / "__init__.py").write_text("# test-only runtime, never imported\n")
    runtime["module_files"] = {"__init__.py": {"bytes": (module / "__init__.py").stat().st_size,
                                             "sha256": sha256(module / "__init__.py")}}
    wheel = tmp_path / "test.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.write(module / "__init__.py", "md_wla/__init__.py")
    runtime["wheel_sha256"] = sha256(wheel)
    receipt = tmp_path / "env.json"
    atomic_json(receipt, {"synthetic": True})
    snapshot = {"runtime": runtime, "paths": {"module_root": str(module), "wheel": str(wheel),
                "environment_receipt": str(receipt), "python": "/usr/bin/python3"}, "env": {"PATH": "/usr/bin:/bin"}}
    measurement = {"architecture": runtime["architecture"], "python_version": runtime["python_version"],
                   "dependencies": runtime["dependencies"], "module_root": str(module)}
    return snapshot, measurement


def test_runtime_full_probe_uses_no_model_import(runtime_files):
    snapshot, measurement = runtime_files
    with patch("md_wla_deploy.verify.subprocess.run", return_value=SimpleNamespace(returncode=0, stdout=json.dumps(measurement), stderr="")) as probe:
        report = verify_runtime(snapshot)
    args = probe.call_args.args[0]
    assert args[:4] == [snapshot["paths"]["python"], "-I", "-B", "-c"]
    assert "import torch" not in args[4] and "import md_wla" not in args[4]
    assert report["environment_receipt_sha256"] == sha256(snapshot["paths"]["environment_receipt"])


@pytest.mark.parametrize("kind", ["module", "unlisted", "wheel"])
def test_runtime_changes_rejected_before_probe(runtime_files, kind):
    snapshot, _ = runtime_files
    if kind == "module":
        (Path(snapshot["paths"]["module_root"]) / "__init__.py").write_text("modified")
    elif kind == "unlisted":
        (Path(snapshot["paths"]["module_root"]) / "unregistered.py").write_text("x")
    else:
        Path(snapshot["paths"]["wheel"]).write_bytes(b"modified")
    with patch("md_wla_deploy.verify.subprocess.run") as probe, pytest.raises(DeployError) as error:
        verify_runtime(snapshot)
    assert error.value.code == Code.INTEGRITY
    probe.assert_not_called()


@pytest.mark.parametrize("key", ["architecture", "python_version", "dependencies", "module_root"])
def test_runtime_measured_identity_drift(runtime_files, key):
    snapshot, measurement = runtime_files
    measurement[key] = {"torch": "wrong"} if key == "dependencies" else "wrong"
    with patch("md_wla_deploy.verify.subprocess.run", return_value=SimpleNamespace(returncode=0, stdout=json.dumps(measurement), stderr="")), pytest.raises(DeployError) as error:
        verify_runtime(snapshot)
    assert error.value.code == Code.INTEGRITY


def test_runtime_probe_failure_is_not_ready(runtime_files):
    snapshot, _ = runtime_files
    with patch("md_wla_deploy.verify.subprocess.run", return_value=SimpleNamespace(returncode=1, stderr="missing dependency")), pytest.raises(DeployError) as error:
        verify_runtime(snapshot)
    assert error.value.code == Code.NOT_READY
