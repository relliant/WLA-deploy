import hashlib
import importlib.util
import json
from pathlib import Path
import zipfile

import pytest


SCRIPT = Path(__file__).resolve().parents[2] / "src/md_wla_deploy_kit/gr00t_client_environment.py"
spec = importlib.util.spec_from_file_location("gr00t_client_environment", SCRIPT)
environment = importlib.util.module_from_spec(spec)
spec.loader.exec_module(environment)


def _wheel(output, distribution, version="1.0.0+test"):
    filename = f"{distribution}-{version}-py3-none-any.whl"
    path = output / filename
    metadata_distribution = distribution.replace("_", "-")
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(f"{distribution}/__init__.py", "")
        archive.writestr(
            f"{distribution}-{version}.dist-info/METADATA",
            f"Metadata-Version: 2.1\nName: {metadata_distribution}\nVersion: {version}\n",
        )
    return path


def _delivery(tmp_path, schema=environment.V2_SCHEMA, version="1.0.0+test"):
    output = tmp_path / "wheels"
    output.mkdir(parents=True)
    wheels = {}
    for distribution in sorted(environment.EXPECTED_WHEEL_DISTRIBUTIONS):
        path = _wheel(output, distribution, version)
        wheels[path.name] = environment._sha256(path)
    receipt = {"schema": schema, "version": version, "wheels": wheels}
    requirements = output / "requirements.txt"
    requirements.write_text("numpy==1.26.4\n")
    if schema == environment.V2_SCHEMA:
        receipt.update({
            "requirements": {"path": "requirements.txt", "sha256": environment._sha256(requirements)},
            "sources": {"md_wla_deployment": {
                "runtime_content_sha256": environment._runtime_content_sha256()
            }},
        })
    (output / "wheel-receipt.json").write_text(json.dumps(receipt))
    return output


def _args(output, tmp_path, **overrides):
    values = {
        "output": output,
        "venv": tmp_path / "venv",
        "python": "python3.12",
        "uv": "uv",
        "requirements": None,
    }
    values.update(overrides)
    return type("Args", (), values)()


def test_staged_wheels_own_disjoint_namespaces(tmp_path):
    projects = environment.stage(
        environment.DEFAULT_ISAAC, environment.DEFAULT_SONIC,
        environment.DEFAULT_MONDO_WLA, environment.DEFAULT_REVO2,
        tmp_path / "stage", "1.0.0+test",
    )
    owners = {}
    for project in projects:
        for path in project.rglob("*.py"):
            if path.name == "setup.py":
                continue
            relative = path.relative_to(project)
            namespace = relative.parts[0] if len(relative.parts) > 1 else relative.stem
            owners.setdefault(namespace, set()).add(project.name)
    assert all(len(distributions) == 1 for distributions in owners.values())
    assert "gr00t_policy.py" not in {path.name for path in projects[0].rglob("*.py")}
    assert "run_vla_inference.py" in {path.name for path in projects[1].rglob("*.py")}
    assert "live.py" in {path.name for path in projects[2].rglob("*.py")}
    compatibility = [path for project in projects
                     for path in project.rglob("md_wla_thor/feedback_contract_compat.py")]
    assert len(compatibility) == 1
    assert compatibility[0].read_bytes() == (
        environment.REPO / "src/md_wla_thor/feedback_contract_compat.py").read_bytes()


def test_build_refuses_nonempty_output(tmp_path):
    output = tmp_path / "wheels"
    output.mkdir()
    marker = output / "unrelated.whl"
    marker.write_text("preserve")
    with pytest.raises(SystemExit, match="must be empty"):
        environment.build(type("Args", (), {"output": output})())
    assert marker.read_text() == "preserve"


def test_verify_v2_delivery_has_no_side_effects(tmp_path, monkeypatch):
    output = _delivery(tmp_path)
    monkeypatch.setattr(environment.subprocess, "run", lambda *a, **k: pytest.fail("ran command"))
    verified = environment.verify_delivery(output)
    assert verified["requirements"] == output / "requirements.txt"
    assert not (tmp_path / "venv").exists()


def test_install_uses_bound_requirements_and_explicit_wheels(tmp_path, monkeypatch):
    output = _delivery(tmp_path)
    calls = []
    monkeypatch.setattr(environment.subprocess, "run", lambda argv, **kwargs: calls.append(argv) or type("R", (), {"returncode": 0})())
    args = _args(output, tmp_path)
    environment.install(args)
    assert calls[0] == ["uv", "venv", "--python", "python3.12", str(args.venv)]
    assert calls[1][:10] == [
        "uv", "pip", "install", "--python", str(args.venv / "bin/python"),
        "--upgrade", "--force-reinstall", "--only-binary=:all:",
        "--requirements", str((output / "requirements.txt").resolve()),
    ]
    assert set(calls[1][10:]) == {str(path.resolve()) for path in output.glob("*.whl")}
    assert calls[2] == ["uv", "pip", "check", "--python", str(args.venv / "bin/python")]


def test_v1_requires_explicit_unbound_requirements(tmp_path):
    output = _delivery(tmp_path, environment.V1_SCHEMA)
    with pytest.raises(SystemExit, match="requires explicit --requirements"):
        environment.verify_delivery(output)
    explicit = tmp_path / "legacy.txt"
    explicit.write_text("numpy==1.26.4\n")
    with pytest.warns(UserWarning, match="not hash-bound"):
        verified = environment.verify_delivery(output, explicit)
    assert verified["requirements"] == explicit


@pytest.mark.parametrize("mutation, message", [
    ("requirements", "requirements hash mismatch"),
    ("wheel", "wheel hash mismatch"),
    ("extra", "missing or extra wheel"),
    ("version", "metadata version"),
    ("runtime", "runtime content mismatch"),
])
def test_v2_rejects_tampering_before_uv(tmp_path, monkeypatch, mutation, message):
    output = _delivery(tmp_path)
    receipt_path = output / "wheel-receipt.json"
    receipt = json.loads(receipt_path.read_text())
    if mutation == "requirements":
        (output / "requirements.txt").write_text("changed\n")
    elif mutation == "wheel":
        next(output.glob("*.whl")).write_bytes(b"changed")
    elif mutation == "extra":
        _wheel(output, "extra")
    elif mutation == "version":
        receipt["version"] = "2.0.0"
        receipt_path.write_text(json.dumps(receipt))
    else:
        receipt["sources"]["md_wla_deployment"]["runtime_content_sha256"] = "0" * 64
        receipt_path.write_text(json.dumps(receipt))
    monkeypatch.setattr(environment.subprocess, "run", lambda *a, **k: pytest.fail("uv ran"))
    with pytest.raises(SystemExit, match=message):
        environment.install(_args(output, tmp_path))
    assert not (tmp_path / "venv").exists()


@pytest.mark.parametrize("line", ["-r other.txt", "../local.whl", "--index-url https://example.invalid", "name>=1"])
def test_requirements_reject_non_pinned_or_external_inputs(tmp_path, line):
    output = _delivery(tmp_path)
    requirements = output / "requirements.txt"
    requirements.write_text(line + "\n")
    receipt_path = output / "wheel-receipt.json"
    receipt = json.loads(receipt_path.read_text())
    receipt["requirements"]["sha256"] = environment._sha256(requirements)
    receipt_path.write_text(json.dumps(receipt))
    with pytest.raises(SystemExit, match="only pinned registry packages"):
        environment.verify_delivery(output)


def test_v2_rejects_requirements_override(tmp_path):
    output = _delivery(tmp_path)
    override = tmp_path / "other.txt"
    override.write_text("")
    with pytest.raises(SystemExit, match="does not allow"):
        environment.verify_delivery(output, override)


def test_rejects_unsafe_name_and_symlink(tmp_path):
    output = _delivery(tmp_path)
    receipt_path = output / "wheel-receipt.json"
    receipt = json.loads(receipt_path.read_text())
    receipt["wheels"] = {"../escape.whl": "0" * 64}
    receipt_path.write_text(json.dumps(receipt))
    with pytest.raises(SystemExit, match="unsafe wheel name"):
        environment.verify_delivery(output)

    output = _delivery(tmp_path / "second")
    requirements = output / "requirements.txt"
    requirements.unlink()
    requirements.symlink_to(tmp_path / "outside.txt")
    with pytest.raises(SystemExit, match="symlink not allowed"):
        environment.verify_delivery(output)


def test_duplicate_distribution_rejected(tmp_path):
    output = _delivery(tmp_path)
    receipt_path = output / "wheel-receipt.json"
    receipt = json.loads(receipt_path.read_text())
    victim = next(name for name in receipt["wheels"] if name.startswith("revo2_control_client-"))
    (output / victim).unlink()
    duplicate = _wheel(output, "gear_sonic_gr00t_client", "1.0.0+test.duplicate")
    receipt["wheels"].pop(victim)
    receipt["wheels"][duplicate.name] = environment._sha256(duplicate)
    receipt_path.write_text(json.dumps(receipt))
    with pytest.raises(SystemExit, match="exactly one"):
        environment.verify_delivery(output)


def test_existing_venv_is_never_overwritten(tmp_path, monkeypatch):
    output = _delivery(tmp_path)
    venv = tmp_path / "venv"
    venv.mkdir()
    marker = venv / "keep"
    marker.write_text("yes")
    monkeypatch.setattr(environment.subprocess, "run", lambda *a, **k: pytest.fail("uv ran"))
    with pytest.raises(SystemExit, match="refusing to overwrite"):
        environment.install(_args(output, tmp_path))
    assert marker.read_text() == "yes"


def test_existing_source_package_conflict_is_reported(tmp_path, monkeypatch):
    output = _delivery(tmp_path)
    python = tmp_path / "venv/bin/python"
    python.parent.mkdir(parents=True)
    python.write_text("")
    calls = []
    monkeypatch.setattr(environment.subprocess, "run", lambda argv, **kwargs: calls.append(argv) or type("R", (), {"returncode": 0})())
    with pytest.raises(SystemExit, match="already contains md-wla-deployment"):
        environment.install(_args(output, tmp_path))
    assert len(calls) == 1 and calls[0][:3] == ["uv", "pip", "show"]


def test_checkout_identity_ignores_documentation(tmp_path):
    before = environment._runtime_content_sha256()
    documentation = tmp_path / "README.md"
    documentation.write_text("unrelated")
    assert environment._runtime_content_sha256() == before


def test_build_then_install_consumes_bound_requirements(tmp_path, monkeypatch):
    custom = tmp_path / "custom.txt"
    custom.write_text("numpy==1.26.4\n")
    seen = []

    def fake_build(args):
        assert args.requirements == custom
        return {"schema": environment.V2_SCHEMA}

    def fake_install(args):
        seen.append(args.requirements)

    monkeypatch.setattr(environment, "build", fake_build)
    monkeypatch.setattr(environment, "install", fake_install)
    assert environment.main([
        "--output", str(tmp_path / "output"),
        "--venv", str(tmp_path / "venv"),
        "--requirements", str(custom),
    ]) == 0
    assert seen == [None]


def test_source_identity_records_tracked_and_untracked_state(tmp_path, monkeypatch):
    results = iter([
        type("R", (), {"returncode": 0, "stdout": "abc123\n"})(),
        type("R", (), {"returncode": 0, "stdout": " M tracked.py\n"})(),
        type("R", (), {"returncode": 0, "stdout": " M tracked.py\n?? new.py\n"})(),
    ])
    calls = []

    def run(argv, **kwargs):
        calls.append(argv)
        return next(results)

    monkeypatch.setattr(environment.subprocess, "run", run)
    identity = environment._source_identity(tmp_path)
    assert identity == {
        "path": str(tmp_path),
        "revision": "abc123",
        "tracked_dirty": True,
        "worktree_dirty": True,
        "untracked_present": True,
    }
    assert calls[1][-1] == "--untracked-files=no"
    assert calls[2][-1] == "--untracked-files=normal"


def test_source_identity_unknown_is_not_reported_clean(tmp_path, monkeypatch):
    failed = type("R", (), {"returncode": 1, "stdout": ""})()
    monkeypatch.setattr(environment.subprocess, "run", lambda *args, **kwargs: failed)
    identity = environment._source_identity(tmp_path)
    assert identity["revision"] is None
    assert identity["tracked_dirty"] is None
    assert identity["worktree_dirty"] is None
    assert identity["untracked_present"] is None


def test_wheel_metadata_name_is_authoritative(tmp_path):
    output = _delivery(tmp_path)
    wheel = next(output.glob("gear_sonic_gr00t_client-*.whl"))
    wheel.unlink()
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr("wrong/__init__.py", "")
        archive.writestr("wrong-1.0.0+test.dist-info/METADATA", "Metadata-Version: 2.1\nName: wrong\nVersion: 1.0.0+test\n")
    receipt_path = output / "wheel-receipt.json"
    receipt = json.loads(receipt_path.read_text())
    receipt["wheels"][wheel.name] = environment._sha256(wheel)
    receipt_path.write_text(json.dumps(receipt))
    with pytest.raises(SystemExit, match="exactly one"):
        environment.verify_delivery(output)
