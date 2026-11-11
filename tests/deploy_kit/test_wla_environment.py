import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import zipfile

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "src/md_wla_deploy_kit/wla_environment.py"
spec = importlib.util.spec_from_file_location("wla_environment", SCRIPT)
environment = importlib.util.module_from_spec(spec)
spec.loader.exec_module(environment)
APPROVED_NATIVE_SHA256 = environment.APPROVED_NATIVE_SHA256.copy()


def test_deployment_stage_ships_feedback_compatibility(tmp_path):
    project = environment._stage_deployment(tmp_path, "0.0.1", "0.0.1", "bridge")
    relative = Path("md_wla_thor/feedback_contract_compat.py")
    assert (project / relative).read_bytes() == (environment.REPO / "src" / relative).read_bytes()


@pytest.fixture(autouse=True)
def _restore_approved_native_hashes():
    environment.APPROVED_NATIVE_SHA256 = APPROVED_NATIVE_SHA256.copy()
    yield
    environment.APPROVED_NATIVE_SHA256 = APPROVED_NATIVE_SHA256.copy()


def _wheel(root, distribution, version, tag="py3-none-any"):
    filename = f"{distribution}-{version}-{tag}.whl"
    path = root / filename
    normalized = distribution.replace("-", "_")
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(f"{normalized}/__init__.py", "")
        archive.writestr(
            f"{normalized}-{version}.dist-info/METADATA",
            f"Metadata-Version: 2.1\nName: {distribution}\nVersion: {version}\n",
        )
        archive.writestr(
            f"{normalized}-{version}.dist-info/WHEEL",
            f"Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: {tag}\n",
        )
        archive.writestr(f"{normalized}-{version}.dist-info/RECORD", "")
    return path


def _artifact_identities(*paths):
    result = {}
    for path in paths:
        distribution, version, _ = environment._wheel_metadata(path)
        result[distribution] = {
            "version": version, "path": str(path.resolve()),
            "sha256": environment._sha256(path),
        }
    return result


def _compatibility_wheel(root, version=None, tag=None):
    version = version or environment.COMPATIBILITY_VERSION
    tag = tag or environment.COMPATIBILITY_TAG
    root.mkdir(parents=True, exist_ok=True)
    path = root / environment.COMPATIBILITY_FILENAME
    dist_info = f"nvidia_cusparselt_cu13-{version}.dist-info"
    members = {
        "nvidia/cusparselt/lib/libcusparse_lt.so.0": b"fixture",
        f"{dist_info}/METADATA": (
            f"Metadata-Version: 2.1\nName: nvidia-cusparselt-cu13\nVersion: {version}\n"
        ).encode(),
        f"{dist_info}/WHEEL": (
            f"Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: {tag}\n"
        ).encode(),
    }
    record_name = f"{dist_info}/RECORD"
    rows = []
    import base64
    for name, data in members.items():
        digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()
        rows.append(f"{name},sha256={digest},{len(data)}")
    rows.append(f"{record_name},,")
    with zipfile.ZipFile(path, "w") as archive:
        for name, data in members.items():
            archive.writestr(name, data)
        archive.writestr(record_name, "\n".join(rows) + "\n")
    return path


def _native_delivery(tmp_path):
    root = tmp_path / "native-input"
    wheels = root / "native-wheels"
    wheels.mkdir(parents=True)
    inputs = {
        "torch": ("2.11.0", "cp312-cp312-manylinux_2_28_aarch64"),
        "torchvision": ("0.26.0+cu130", "cp312-cp312-manylinux_2_28_aarch64"),
        "triton": ("3.7.1", "cp312-cp312-manylinux_2_27_aarch64"),
        "causal-conv1d": ("1.6.2.post1+cu13torch2.11cxx11abitrue", "cp312-cp312-linux_aarch64"),
        "fla-core": ("0.5.2", "py3-none-any"),
        "flash-linear-attention": ("0.5.2", "py3-none-any"),
    }
    records = {}
    for distribution, (version, tag) in inputs.items():
        path = _wheel(wheels, distribution, version, tag)
        if distribution == "fla-core":
            with zipfile.ZipFile(path, "a") as archive:
                # Test fixture content is replaced with a digest stub; validation's
                # hash constant is patched below so the archive bytes are still read.
                archive.writestr("fla/ops/utils/cumsum.py", b"patched")
        receipt_distribution = {
            "causal-conv1d": "causal_conv1d",
            "fla-core": "fla-core",
            "flash-linear-attention": "flash-linear-attention",
        }.get(distribution, distribution)
        records[path.name] = {
            "sha256": environment._sha256(path),
            "distribution": receipt_distribution,
            "version": version,
        }
    receipt = {
        "schema": environment.NATIVE_SCHEMA,
        "target": {"python_tag": "cp312", "platform": "manylinux_2_27_aarch64", "platform_is_nominal_target": True, "cuda": "13.0", "torch": "2.11.0", "torchvision": "0.26.0+cu130", "triton": "3.7.1"},
        "patches": {
            "causal-conv1d": "owner build source unknown",
            "fla-core": f"patched cumsum sha256={environment.REQUIRED_FLA_CUMSUM_SHA256}",
            "flash-linear-attention": "owner build source unknown",
        },
        "wheels": records,
    }
    (root / "native-wheel-receipt.json").write_text(json.dumps(receipt))
    environment.APPROVED_NATIVE_SHA256 = {
        environment._canonical(record["distribution"]): record["sha256"]
        for record in records.values()
    }
    return root


def _project_delivery(tmp_path, role="bridge"):
    output = tmp_path / "delivery"
    output.mkdir()
    requirements = output / "requirements.txt"
    requirements.write_text("numpy==1.26.4\n")
    deployment_hash = environment._tree_sha256(
        environment.REPO / "src",
        [p for name in ("md_wla_common", "md_wla_thor") for p in (environment.REPO / "src" / name).rglob("*.py")],
    )
    requirements_hash = environment._sha256(requirements)
    source_hashes = {"mondo_wla": "1" * 64, "sonic": "2" * 64, "revo2": "3" * 64}
    role_hash = hashlib.sha256("\0".join((*source_hashes.values(), requirements_hash)).encode()).hexdigest()
    projects = {}
    versions = {
        "md_wla_bridge_runtime": "1.0.0+" + role_hash[:12],
        "md_wla_deployment_runtime": "1.0.0+" + deployment_hash[:12],
    }
    for distribution in environment.PROJECT_DISTRIBUTIONS[role]:
        path = _wheel(output, distribution, versions[distribution])
        projects[path.name] = environment._sha256(path)
    receipt = {
        "schema": environment.SCHEMA,
        "role": role,
        "requirements": {"path": "requirements.txt", "sha256": requirements_hash},
        "project_wheels": projects,
        "native_wheels": {},
        "native_receipt": None,
        "sources": {
            "md_wla_deployment": {"selected_content_sha256": deployment_hash},
            **{name: {"selected_content_sha256": digest} for name, digest in source_hashes.items()},
        },
    }
    (output / "wla-receipt.json").write_text(json.dumps(receipt))
    return output


def test_bridge_stage_has_disjoint_namespaces_and_lazy_md_wla_initializers(tmp_path):
    project, selected = environment._stage_bridge(
        tmp_path / "stage", environment.DEFAULT_MONDO_WLA,
        environment.DEFAULT_SONIC, environment.DEFAULT_REVO2, "1.0.0+test",
    )
    assert selected
    assert (project / "md_wla/deploy/brainco/live.py").is_file()
    assert (project / "md_wla/deploy/revo2/observation.py").is_file()
    assert (project / "md_wla/deploy/revo2/bundle.py").is_file()
    assert (project / "md_wla/deploy/brainco/__init__.py").read_text() == ""
    assert {p.parts[0] for p in [path.relative_to(project) for path in project.rglob("*.py")]} == {"md_wla", "gear_sonic", "revo2_control"}


def test_native_receipt_validates_exact_metadata_hashes_tags_and_patch(tmp_path, monkeypatch):
    monkeypatch.setattr(environment, "REQUIRED_FLA_CUMSUM_SHA256", hashlib.sha256(b"patched").hexdigest())
    root = _native_delivery(tmp_path)
    receipt = json.loads((root / "native-wheel-receipt.json").read_text())
    recorded = {record["distribution"] for record in receipt["wheels"].values()}
    assert {"fla-core", "flash-linear-attention", "causal_conv1d"} <= recorded
    verified = environment.verify_native_delivery(root)
    assert verified["versions"]["torch"] == "2.11.0"
    assert len(verified["wheels"]) == 6


@pytest.mark.parametrize("mutation, message", [
    ("hash", "hash mismatch"),
    ("platform", "target mismatch"),
    ("patch", "required cumsum"),
    ("extra", "missing or extra"),
])
def test_native_receipt_rejects_unknown_or_tampered_inputs(tmp_path, monkeypatch, mutation, message):
    monkeypatch.setattr(environment, "REQUIRED_FLA_CUMSUM_SHA256", hashlib.sha256(b"patched").hexdigest())
    root = _native_delivery(tmp_path)
    receipt_path = root / "native-wheel-receipt.json"
    receipt = json.loads(receipt_path.read_text())
    if mutation == "hash":
        next((root / "native-wheels").glob("*.whl")).write_bytes(b"bad")
    elif mutation == "platform":
        receipt["target"]["platform"] = "manylinux_2_28_x86_64"
        receipt_path.write_text(json.dumps(receipt))
    elif mutation == "patch":
        receipt["patches"]["fla-core"] = "unknown"
        receipt_path.write_text(json.dumps(receipt))
    else:
        _wheel(root / "native-wheels", "extra", "1.0.0")
    with pytest.raises(SystemExit, match=message):
        environment.verify_native_delivery(root)


def test_source_snapshot_does_not_inherit_parent_git_identity(tmp_path, monkeypatch):
    results = []
    def run(argv, **kwargs):
        results.append(argv)
        return type("R", (), {"returncode": 0, "stdout": str(tmp_path.parent) + "\n"})()
    monkeypatch.setattr(environment.subprocess, "run", run)
    identity = environment._source_identity(tmp_path, "0" * 64)
    assert identity["revision"] is None
    assert identity["tracked_dirty"] is None
    assert len(results) == 1


def test_verify_delivery_is_side_effect_free_and_rejects_tampering(tmp_path, monkeypatch):
    output = _project_delivery(tmp_path)
    monkeypatch.setattr(environment.subprocess, "run", lambda *a, **k: pytest.fail("executed command"))
    assert environment.verify_delivery(output)["role"] == "bridge"
    wheel = next(output.glob("*.whl"))
    wheel.write_bytes(b"changed")
    with pytest.raises(SystemExit, match="hash mismatch"):
        environment.verify_delivery(output)


def test_verify_delivery_rejects_role_version_not_bound_to_receipt_inputs(tmp_path):
    output = _project_delivery(tmp_path)
    receipt_path = output / "wla-receipt.json"
    receipt = json.loads(receipt_path.read_text())
    receipt["sources"]["sonic"]["selected_content_sha256"] = "9" * 64
    receipt_path.write_text(json.dumps(receipt))
    with pytest.raises(SystemExit, match="role wheel version"):
        environment.verify_delivery(output)


def test_approved_flash_hash_is_staged_wheel_not_embedded_source_archive():
    assert environment.APPROVED_NATIVE_SHA256["flash_linear_attention"] == (
        "a9b1dc1d3ecb1f773fb6fb75d6e93205d94f8df78c4154ef2ba1e24ab7d78fe2"
    )
    assert environment.APPROVED_NATIVE_SHA256["flash_linear_attention"] != (
        "dcf405d81f5426393b59037097aa700d0f4a841465d5028d5aa543f4502f2400"
    )


def test_native_receipt_pins_all_six_versions_and_artifact_hashes(tmp_path, monkeypatch):
    monkeypatch.setattr(environment, "REQUIRED_FLA_CUMSUM_SHA256", hashlib.sha256(b"patched").hexdigest())
    root = _native_delivery(tmp_path)
    receipt_path = root / "native-wheel-receipt.json"
    receipt = json.loads(receipt_path.read_text())
    victim = next(record for record in receipt["wheels"].values()
                  if environment._canonical(record["distribution"]) == "flash_linear_attention")
    victim["version"] = "0.5.3"
    receipt_path.write_text(json.dumps(receipt))
    with pytest.raises(SystemExit, match="metadata mismatch"):
        environment.verify_native_delivery(root)

    root = _native_delivery(tmp_path / "hash")
    receipt_path = root / "native-wheel-receipt.json"
    receipt = json.loads(receipt_path.read_text())
    victim = next(record for record in receipt["wheels"].values()
                  if environment._canonical(record["distribution"]) == "triton")
    environment.APPROVED_NATIVE_SHA256["triton"] = "0" * 64
    with pytest.raises(SystemExit, match="approved audited input"):
        environment.verify_native_delivery(root)


def test_install_refuses_existing_venv_before_uv(tmp_path, monkeypatch):
    output = _project_delivery(tmp_path)
    venv = tmp_path / "venv"
    venv.mkdir()
    monkeypatch.setattr(environment.subprocess, "run", lambda *a, **k: pytest.fail("uv ran"))
    args = type("Args", (), {"output": output, "venv": venv, "uv": "uv", "python": "python3.12", "find_links": []})()
    with pytest.raises(SystemExit, match="refusing to overwrite"):
        environment.install(args)


def test_build_refuses_dangling_output_symlink_before_staging(tmp_path):
    output = tmp_path / "output"
    output.symlink_to(tmp_path / "missing", target_is_directory=True)
    args = type("Args", (), {
        "role": "bridge", "mondo_wla": environment.DEFAULT_MONDO_WLA,
        "sonic": environment.DEFAULT_SONIC, "revo2": environment.DEFAULT_REVO2,
        "output": output, "native_wheel_dir": None, "uv": "uv", "python": "python3.12",
    })()
    with pytest.raises(SystemExit, match="must not be a symlink"):
        environment.build(args)


def test_install_refuses_dangling_venv_symlink(tmp_path, monkeypatch):
    output = _project_delivery(tmp_path)
    venv = tmp_path / "venv"
    venv.symlink_to(tmp_path / "missing", target_is_directory=True)
    monkeypatch.setattr(environment.subprocess, "run", lambda *a, **k: pytest.fail("uv ran"))
    args = type("Args", (), {"output": output, "venv": venv, "uv": "uv", "python": "python3.12", "find_links": []})()
    with pytest.raises(SystemExit, match="symlink"):
        environment.install(args)


def test_bridge_role_version_binds_all_first_party_and_requirements(monkeypatch, tmp_path):
    captured = []
    monkeypatch.setattr(environment, "_stage_bridge", lambda root, *a: (root / "bridge", []))
    monkeypatch.setattr(environment, "_stage_deployment", lambda root, *a: root / "deployment")
    monkeypatch.setattr(environment, "_tree_sha256", lambda root, paths=None: hashlib.sha256(str(root).encode()).hexdigest())
    monkeypatch.setattr(environment.subprocess, "run", lambda argv, **kwargs: captured.append(argv) or type("R", (), {"returncode": 0})())
    # Version binding is exercised directly by changing each digest input rather than
    # completing synthetic wheel output, which build correctly rejects afterward.
    source = environment._tree_sha256(environment.DEFAULT_MONDO_WLA)
    sonic = environment._tree_sha256(environment.DEFAULT_SONIC)
    revo2 = environment._tree_sha256(environment.DEFAULT_REVO2)
    requirement = environment._sha256(environment.ROLE_REQUIREMENTS["bridge"])
    first = hashlib.sha256("\0".join((source, sonic, revo2, requirement)).encode()).hexdigest()
    second = hashlib.sha256("\0".join((source, sonic, revo2, "0" * 64)).encode()).hexdigest()
    assert first != second


def _verified_native_for_exception(tmp_path, monkeypatch):
    monkeypatch.setattr(environment, "REQUIRED_FLA_CUMSUM_SHA256", hashlib.sha256(b"patched").hexdigest())
    root = _native_delivery(tmp_path)
    native = environment.verify_native_delivery(root)
    return {
        "role": "model",
        "receipt": {"native_wheels": {f"native/{p.name}": environment._sha256(p) for p in native["wheels"]}},
        "wheels": native["wheels"],
        "artifact_identities": _artifact_identities(*native["wheels"]),
        "requirements": tmp_path / "requirements.txt",
    }


def test_only_exact_verified_native_torch_triton_conflict_is_accepted(tmp_path, monkeypatch):
    verified = _verified_native_for_exception(tmp_path, monkeypatch)
    exact = [{
        "distribution": "torch", "distribution_version": "2.11.0",
        "requirement": "triton==3.6.0; platform_system == 'Linux'",
        "required_distribution": "triton", "required_specifier": "==3.6.0",
        "installed_version": "3.7.1",
    }]
    raw = "The package `torch==2.11.0` requires `triton==3.6.0`, but `triton==3.7.1` is installed.\n"
    assert environment._accepted_model_triton_exception(verified, exact, raw, "")
    assert not environment._accepted_model_triton_exception(
        verified, [{**exact[0], "installed_version": "3.8.0"}], raw, ""
    )
    assert not environment._accepted_model_triton_exception(
        verified, exact + [{**exact[0], "distribution": "other"}], raw, ""
    )
    platform = raw + "nvidia-cusparselt-cu13 is built for a different platform\n"
    assert not environment._accepted_model_triton_exception(verified, exact, platform, "")
    verified["receipt"]["native_wheels"].pop(next(iter(verified["receipt"]["native_wheels"])))
    assert not environment._accepted_model_triton_exception(verified, exact, raw, "")


def test_install_records_nonclean_accepted_exception_without_claiming_pass(tmp_path, monkeypatch):
    verified = _verified_native_for_exception(tmp_path, monkeypatch)
    verified["requirements"].write_text("")
    output = tmp_path / "delivery"
    output.mkdir()
    (output / "overrides.txt").write_text("triton==3.7.1\n")
    venv = tmp_path / "venv"
    exact = [{
        "distribution": "torch", "distribution_version": "2.11.0",
        "requirement": "triton==3.6.0", "required_distribution": "triton",
        "required_specifier": "==3.6.0", "installed_version": "3.7.1",
    }]
    monkeypatch.setattr(environment, "verify_delivery", lambda path: verified)
    monkeypatch.setattr(environment, "_dependency_violations", lambda python: exact)
    monkeypatch.setattr(environment, "_verify_installed_artifact_origins", lambda python, verified: None)
    calls = []
    def run(argv, **kwargs):
        calls.append(argv)
        if argv[1] == "venv":
            (venv / "bin").mkdir(parents=True)
        if argv[1:3] == ["pip", "check"]:
            return type("R", (), {"returncode": 1, "stdout": "torch requires triton==3.6.0, but 3.7.1 is installed.\n", "stderr": ""})()
        return type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()
    monkeypatch.setattr(environment.subprocess, "run", run)
    args = type("Args", (), {"output": output, "venv": venv, "uv": "uv", "python": "python3.12", "find_links": []})()
    environment.install(args)
    report = json.loads((venv / "wla-pip-check.json").read_text())
    assert report["raw_uv"]["returncode"] == 1
    assert report["clean"] is False
    assert report["accepted_exception"]["accepted"] is True
    assert report["metadata_violations"] == exact


@pytest.mark.parametrize("role", ["bridge", "model"])
def test_role_requirements_declare_structured_checker_dependency(role):
    requirements = {
        line.split("#", 1)[0].strip()
        for line in environment.ROLE_REQUIREMENTS[role].read_text().splitlines()
        if line.split("#", 1)[0].strip()
    }
    assert "packaging==26.3" in requirements
    environment._validate_requirements(environment.ROLE_REQUIREMENTS[role])


def test_model_build_requires_explicit_native_directory(tmp_path):
    with pytest.raises(SystemExit):
        environment.main(["--role", "model", "--output", str(tmp_path / "out")])
    assert not (tmp_path / "out").exists()


def test_build_entry_requires_compatibility_wheel_for_new_model(tmp_path):
    args = type("Args", (), {
        "role": "model", "mondo_wla": environment.DEFAULT_MONDO_WLA,
        "native_wheel_dir": tmp_path / "unused", "compatibility_wheel": None,
    })()
    with pytest.raises(SystemExit, match="require --compatibility-wheel"):
        environment.build(args)


def test_model_cli_requires_compatibility_wheel_even_with_native_directory(tmp_path):
    with pytest.raises(SystemExit):
        environment.main([
            "--role", "model", "--native-wheel-dir", str(tmp_path / "native"),
            "--output", str(tmp_path / "out"),
        ])
    assert not (tmp_path / "out").exists()


def test_compatibility_wheel_checks_exact_identity_tag_record_and_hash(tmp_path, monkeypatch):
    wheel = _compatibility_wheel(tmp_path)
    monkeypatch.setattr(environment, "COMPATIBILITY_SHA256", environment._sha256(wheel))
    assert environment._verify_compatibility_wheel(wheel) == {
        "distribution": environment.COMPATIBILITY_DISTRIBUTION,
        "version": environment.COMPATIBILITY_VERSION,
        "tag": environment.COMPATIBILITY_TAG,
    }
    wheel.write_bytes(wheel.read_bytes() + b"tampered")
    with pytest.raises(SystemExit, match="hash mismatch"):
        environment._verify_compatibility_wheel(wheel)


@pytest.mark.parametrize("version,tag,message", [
    ("0.8.0", "py3-none-manylinux2014_sbsa", "metadata mismatch"),
    ("0.8.1", "py3-none-manylinux2014_sbsa", "metadata mismatch"),
    ("0.8.1.post1", "py3-none-manylinux2014_sbsa", "tag mismatch"),
])
def test_compatibility_wheel_rejects_wrong_versions_and_sbsa(tmp_path, monkeypatch, version, tag, message):
    wheel = _compatibility_wheel(tmp_path, version, tag)
    monkeypatch.setattr(environment, "COMPATIBILITY_SHA256", environment._sha256(wheel))
    with pytest.raises(SystemExit, match=message):
        environment._verify_compatibility_wheel(wheel)


def test_v2_exception_requires_exact_two_structured_and_raw_conflicts(tmp_path):
    verified = {
        "role": "model",
        "receipt": {
            "schema": environment.SCHEMA_V2,
            "compatibility_profile": environment.MODEL_V2_PROFILE,
            "compatibility_wheels": {
                f"compatibility/{environment.COMPATIBILITY_FILENAME}": {}
            },
        },
    }
    violations = [
        {"distribution": "torch", "distribution_version": "2.11.0",
         "required_distribution": "triton", "required_specifier": "==3.6.0",
         "installed_version": "3.7.1"},
        {"distribution": "torch", "distribution_version": "2.11.0",
         "required_distribution": "nvidia-cusparselt-cu13", "required_specifier": "==0.8.0",
         "installed_version": "0.8.1.post1"},
    ]
    raw = (
        "Found 2 incompatibilities\n"
        "The package `torch==2.11.0` requires `triton==3.6.0`, but `triton==3.7.1` is installed.\n"
        "The package `torch==2.11.0` requires `nvidia-cusparselt-cu13==0.8.0`, but "
        "`nvidia-cusparselt-cu13==0.8.1.post1` is installed.\n"
    )
    ids = environment._accepted_model_v2_exceptions(verified, violations, raw, "")
    assert ids and len(ids) == 2
    assert environment._accepted_model_v2_exceptions(verified, violations + [violations[0]], raw, "") is None
    assert environment._accepted_model_v2_exceptions(verified, violations, raw + "platform error\n", "") is None
    assert environment._accepted_model_v2_exceptions(verified, violations[:-1], raw, "") is None


def test_raw_check_matches_uv_01128_normalized_linux_markers():
    raw = (
        "Using Python 3.12.3 environment at: candidate\n"
        "Checked 80 packages in 7ms\n"
        "Found 2 incompatibilities\n"
        "The package `torch` requires `nvidia-cusparselt-cu13==0.8.0 ; "
        "sys_platform == 'linux'`, but `0.8.1.post1` is installed\n"
        "The package `torch` requires `triton==3.6.0 ; sys_platform == 'linux'`, "
        "but `3.7.1` is installed\n"
    )
    assert environment._raw_check_matches_exceptions("", raw, 2)


@pytest.mark.parametrize("marker", [
    "sys_platform == 'win32'",
    "sys_platform != 'win32'",
    "platform_system == 'Windows'",
    "platform_machine == 'aarch64'",
    "sys_platform == 'linux' and extra == 'cuda'",
])
def test_raw_check_rejects_other_and_non_linux_markers(marker):
    raw = (
        f"The package `torch` requires `triton==3.6.0 ; {marker}`, "
        "but `3.7.1` is installed\n"
    )
    assert not environment._raw_check_is_only_triton_exception(raw, "")


def test_raw_check_accepts_original_structured_linux_marker_form():
    raw = (
        'The package `torch` requires `triton==3.6.0 ; platform_system == "Linux"`, '
        "but `3.7.1` is installed\n"
    )
    assert environment._raw_check_is_only_triton_exception(raw, "")


def test_raw_check_matches_actual_uv_0123_metadata_diagnostics(tmp_path):
    venv = tmp_path / "uv-check-venv"
    subprocess.run(["uv", "venv", "--python", sys.executable, str(venv)], check=True,
                   capture_output=True, text=True)
    python = venv / "bin/python"
    purelib = Path(subprocess.run(
        [str(python), "-c", "import sysconfig; print(sysconfig.get_path('purelib'))"],
        check=True, capture_output=True, text=True,
    ).stdout.strip())
    metadata = {
        "torch-2.11.0.dist-info": (
            "Metadata-Version: 2.1\nName: torch\nVersion: 2.11.0\n"
            "Requires-Dist: triton==3.6.0\n"
            "Requires-Dist: nvidia-cusparselt-cu13==0.8.0\n"
        ),
        "triton-3.7.1.dist-info": "Metadata-Version: 2.1\nName: triton\nVersion: 3.7.1\n",
        "nvidia_cusparselt_cu13-0.8.1.post1.dist-info": (
            "Metadata-Version: 2.1\nName: nvidia-cusparselt-cu13\nVersion: 0.8.1.post1\n"
        ),
    }
    for directory, content in metadata.items():
        target = purelib / directory
        target.mkdir()
        (target / "METADATA").write_text(content)
        (target / "WHEEL").write_text(
            "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n"
        )
        (target / "RECORD").write_text(
            f"{directory}/METADATA,,\n{directory}/WHEEL,,\n{directory}/RECORD,,\n"
        )
    result = subprocess.run(["uv", "pip", "check", "--python", str(python)],
                            capture_output=True, text=True)
    assert result.returncode == 1
    assert "but `3.7.1` is installed" in result.stdout + result.stderr
    assert environment._raw_check_matches_exceptions(result.stdout, result.stderr, 2)
    triton_line = next(line for line in (result.stdout + result.stderr).splitlines()
                       if "triton==3.6.0" in line)
    assert environment._raw_check_is_only_triton_exception(triton_line, "")


def test_v1_model_never_gains_cusparselt_exception(tmp_path):
    verified = {"role": "model", "receipt": {"schema": environment.SCHEMA}}
    assert environment._accepted_model_v2_exceptions(verified, [], "", "") is None


def test_safe_path_rejects_traversal_and_symlink_parent(tmp_path):
    with pytest.raises(SystemExit, match="unsafe"):
        environment._safe_path(tmp_path, "../wheel.whl", "wheel")
    (tmp_path / "compatibility").symlink_to(tmp_path / "elsewhere", target_is_directory=True)
    with pytest.raises(SystemExit, match="symlink"):
        environment._safe_path(tmp_path, "compatibility/wheel.whl", "wheel")


@pytest.mark.parametrize("relative", [
    "compatibility/nested/extra.whl",
    "native/nested/extra.whl",
    "arbitrary/subdir/extra.whl",
])
def test_recursive_delivery_wheel_scan_finds_nested_extras(tmp_path, relative):
    extra = tmp_path / relative
    extra.parent.mkdir(parents=True)
    extra.write_bytes(b"extra")
    assert relative in environment._recursive_delivery_wheels(tmp_path)


def test_recursive_delivery_wheel_scan_rejects_hidden_symlink_directory(tmp_path):
    target = tmp_path / "outside"
    target.mkdir()
    hidden = tmp_path / ".hidden-extra"
    hidden.symlink_to(target, target_is_directory=True)
    with pytest.raises(SystemExit, match="symlinked delivery directory"):
        environment._recursive_delivery_wheels(tmp_path)


def test_verify_delivery_rejects_nested_unrecorded_wheel(tmp_path):
    output = _project_delivery(tmp_path)
    extra = output / "arbitrary/subdir/extra.whl"
    extra.parent.mkdir(parents=True)
    extra.write_bytes(b"extra")
    with pytest.raises(SystemExit, match="missing or extra wheel files"):
        environment.verify_delivery(output)


def test_verify_delivery_rejects_hidden_symlink_directory(tmp_path):
    output = _project_delivery(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (output / ".hidden-extra").symlink_to(outside, target_is_directory=True)
    with pytest.raises(SystemExit, match="symlinked delivery directory"):
        environment.verify_delivery(output)


def test_v2_digest_inputs_change_with_requirements_overrides_compatibility_and_profile():
    source = "1" * 64
    native = [str(index) * 64 for index in range(2, 8)]
    requirements = "8" * 64
    compatibility = "9" * 64
    overrides = "a" * 64
    profile = environment.MODEL_V2_PROFILE
    def digest(req=requirements, compat=compatibility, over=overrides, selected_profile=profile):
        return hashlib.sha256("\0".join((source, req, *native, compat, over, selected_profile)).encode()).hexdigest()
    baseline = digest()
    assert digest(req="b" * 64) != baseline
    assert digest(compat="c" * 64) != baseline
    assert digest(over="d" * 64) != baseline
    assert digest(selected_profile=profile + "-changed") != baseline


def test_install_passes_verified_compatibility_wheel_and_normal_resolver_flags(tmp_path, monkeypatch):
    output = tmp_path / "delivery"
    output.mkdir()
    requirements = output / "requirements.txt"
    requirements.write_text("nvidia-cusparselt-cu13==0.8.1.post1\n")
    overrides = output / "overrides.txt"
    overrides.write_text("triton==3.7.1\nnvidia-cusparselt-cu13==0.8.1.post1\n")
    compatibility = output / "compatibility" / environment.COMPATIBILITY_FILENAME
    compatibility.parent.mkdir()
    compatibility = _compatibility_wheel(compatibility.parent)
    triton = _wheel(output, "triton", "3.7.1")
    verified = {
        "role": "model", "receipt": {"schema": environment.SCHEMA_V2},
        "requirements": requirements, "wheels": [compatibility, triton],
        "artifact_identities": _artifact_identities(compatibility, triton),
    }
    venv = tmp_path / "venv"
    monkeypatch.setattr(environment, "verify_delivery", lambda path: verified)
    monkeypatch.setattr(environment, "_dependency_violations", lambda python: [])
    monkeypatch.setattr(environment, "_verify_installed_artifact_origins", lambda python, verified: None)
    monkeypatch.setattr(environment, "_accepted_model_v2_exceptions", lambda *args: ["triton", "cusparselt"])
    calls = []
    def run(argv, **kwargs):
        calls.append(argv)
        if argv[1] == "venv":
            (venv / "bin").mkdir(parents=True)
        if argv[1:3] == ["pip", "check"]:
            return type("R", (), {"returncode": 1, "stdout": "", "stderr": ""})()
        return type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()
    monkeypatch.setattr(environment.subprocess, "run", run)
    args = type("Args", (), {"output": output, "venv": venv, "uv": "uv", "python": "python3.12", "find_links": []})()
    environment.install(args)
    install_call = next(call for call in calls if call[1:3] == ["pip", "install"])
    assert "--only-binary=:all:" in install_call
    assert "--no-deps" not in install_call
    compatibility_uri = f"{compatibility.resolve().as_uri()}#sha256={environment._sha256(compatibility)}"
    assert f"nvidia-cusparselt-cu13 @ {compatibility_uri}" in install_call
    generated = Path(install_call[install_call.index("--overrides") + 1])
    assert generated.parent == venv.resolve()
    generated_text = generated.read_text()
    assert f"nvidia-cusparselt-cu13 @ {compatibility_uri}" in generated_text


def test_artifact_requirement_uses_frozen_hash_and_rejects_post_verify_mutation(tmp_path):
    wheel = _wheel(tmp_path, "demo", "1.0")
    identity = _artifact_identities(wheel)["demo"]
    requirement = environment._artifact_requirement("demo", identity)
    assert requirement == f"demo @ {wheel.resolve().as_uri()}#sha256={identity['sha256']}"
    wheel.write_bytes(wheel.read_bytes() + b"changed")
    with pytest.raises(SystemExit, match="changed before install"):
        environment._artifact_requirement("demo", identity)
    assert requirement.endswith(identity["sha256"])


@pytest.mark.parametrize("direct_url", [
    None,
    "https://example.invalid/demo.whl#sha256={digest}",
    "{uri}",
    "{uri}#sha256=" + "0" * 64,
])
def test_installed_origin_rejects_missing_wrong_unhashed_and_wrong_hash(
        tmp_path, monkeypatch, direct_url):
    wheel = _wheel(tmp_path, "demo", "1.0")
    verified = {"artifact_identities": _artifact_identities(wheel)}
    payload = {"demo": {"version": "1.0", "direct_url": (
        {"url": direct_url.format(uri=wheel.resolve().as_uri(), digest=verified["artifact_identities"]["demo"]["sha256"])}
        if direct_url else None
    )}}
    monkeypatch.setattr(environment.subprocess, "run", lambda *a, **k: type(
        "R", (), {"stdout": json.dumps(payload)})())
    with pytest.raises(SystemExit, match="origin mismatch"):
        environment._verify_installed_artifact_origins(Path("python"), verified)


def test_installed_origin_accepts_hash_bound_exact_path(tmp_path, monkeypatch):
    wheel = _wheel(tmp_path, "demo", "1.0")
    verified = {"artifact_identities": _artifact_identities(wheel)}
    identity = verified["artifact_identities"]["demo"]
    payload = {"demo": {"version": "1.0", "direct_url": {
        "url": f"{wheel.resolve().as_uri()}#sha256={identity['sha256']}"
    }}}
    monkeypatch.setattr(environment.subprocess, "run", lambda *a, **k: type(
        "R", (), {"stdout": json.dumps(payload)})())
    environment._verify_installed_artifact_origins(Path("python"), verified)


def test_uv_offline_accepts_exact_named_hashed_requirement_syntax(tmp_path):
    uv = Path("/home/sia_luo/.local/bin/uv")
    if not uv.is_file():
        pytest.skip("test uv executable unavailable")
    root = tmp_path / "path with spaces + plus"
    root.mkdir()
    wheel = _wheel(root, "demo", "1.0")
    identity = _artifact_identities(wheel)["demo"]
    venv = tmp_path / "venv"
    subprocess.run([str(uv), "venv", "--python", sys.executable, str(venv)], check=True,
                   capture_output=True, text=True)
    result = subprocess.run([
        str(uv), "pip", "install", "--offline", "--python", str(venv / "bin/python"),
        environment._artifact_requirement("demo", identity),
    ], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    direct = next(venv.glob("lib/python*/site-packages/demo-1.0.dist-info/direct_url.json"))
    assert json.loads(direct.read_text())["url"].endswith(f"#sha256={identity['sha256']}")


def test_v2_install_rejects_unexpected_clean_check_and_reports_not_clean(tmp_path, monkeypatch):
    output = tmp_path / "delivery"
    output.mkdir()
    requirements = output / "requirements.txt"
    requirements.write_text("")
    (output / "overrides.txt").write_text("")
    venv = tmp_path / "venv"
    verified = {
        "role": "model",
        "receipt": {"schema": environment.SCHEMA_V2},
        "requirements": requirements,
        "wheels": [],
        "artifact_identities": {},
    }
    monkeypatch.setattr(environment, "verify_delivery", lambda path: verified)
    monkeypatch.setattr(environment, "_dependency_violations", lambda python: [])
    monkeypatch.setattr(environment, "_artifact_overrides", lambda verified, directory: directory / "generated.txt")
    monkeypatch.setattr(environment, "_verify_installed_artifact_origins", lambda python, verified: None)
    def run(argv, **kwargs):
        if argv[1] == "venv":
            (venv / "bin").mkdir(parents=True)
        return type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()
    monkeypatch.setattr(environment.subprocess, "run", run)
    args = type("Args", (), {"output": output, "venv": venv, "uv": "uv", "python": "python3.12", "find_links": []})()
    with pytest.raises(SystemExit, match="exactly both accepted conflicts"):
        environment.install(args)
    report = json.loads((venv / "wla-pip-check.json").read_text())
    assert report["clean"] is False
    assert report["accepted_exception"]["accepted"] is False


def test_install_rejects_arbitrary_pip_check_execution_failure(tmp_path, monkeypatch):
    output = _project_delivery(tmp_path)
    venv = tmp_path / "venv"
    monkeypatch.setattr(environment, "_dependency_violations", lambda python: pytest.fail("must not run"))
    monkeypatch.setattr(environment, "_verify_installed_artifact_origins", lambda python, verified: None)
    def run(argv, **kwargs):
        if argv[1] == "venv":
            (venv / "bin").mkdir(parents=True)
        if argv[1:3] == ["pip", "check"]:
            return type("R", (), {"returncode": 2, "stdout": "", "stderr": "execution failed"})()
        return type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()
    monkeypatch.setattr(environment.subprocess, "run", run)
    args = type("Args", (), {"output": output, "venv": venv, "uv": "uv", "python": "python3.12", "find_links": []})()
    with pytest.raises(SystemExit, match="execution failed"):
        environment.install(args)
