"""Layered verification. Metadata verification never executes the selected interpreter."""
from pathlib import Path
import subprocess
import uuid
import zipfile

from . import schemas
from .adapters.brainco import inspect_bundle, server_argv
from .errors import Code, DeployError, require
from .io import atomic_json, digest, now, read_json, safe_file, sha256
from .profiles import compile_profile, validate_lock
from .resolve import orchestration_identity

PROBE = '''import importlib.util,importlib.metadata as m,json,platform,sys
spec=importlib.util.find_spec("md_wla")
print(json.dumps({"python_version":platform.python_version(),"architecture":platform.machine(),
"module_root":list(spec.submodule_search_locations)[0] if spec and spec.submodule_search_locations else None,
"dependencies":{name:m.version(name) for name in sys.argv[1:]}}))
'''


def load_run(run):
    run = Path(run).absolute()
    seal = schemas.schema(read_json(run / "seal.json"), "seal", {"resolved_sha256"})
    require(sha256(run / "resolved.json") == seal["resolved_sha256"], "Resolved snapshot modified", Code.INTEGRITY)
    value = schemas.schema(read_json(run / "resolved.json"), "resolved", {
        "run_id", "created_at", "requested_checkpoint", "checkpoint", "runtime", "site", "content_hashes",
        "orchestration", "mode", "authorization", "paths", "host", "port", "argv", "env", "compiled"})
    require(value["mode"] == "recorded_shadow" and value["authorization"] == {"no_robot": True, "actuation": False},
            "Unsupported or unsafe authorization", Code.UNSUPPORTED)
    schemas.checkpoint(value["checkpoint"])
    schemas.runtime(value["runtime"])
    schemas.site(value["site"])
    expected_paths = {"python", "module_root", "wheel", "environment_receipt", "bundle", "model_path", "trace"}
    schemas.fields(value["paths"], expected_paths, label="resolved paths")
    require(all(isinstance(p, str) and Path(p).is_absolute() for p in value["paths"].values()),
            "Resolved paths must be absolute")
    for key in ("checkpoint", "runtime", "site"):
        require(digest(value[key]) == value["content_hashes"].get(key), f"Resolved {key} changed", Code.INTEGRITY)
    require(value["argv"] == server_argv(value["paths"], value["site"]), "Untrusted launch arguments", Code.INTEGRITY)
    expected_env = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "PYTHONNOUSERSITE": "1", **value["runtime"]["environment"]}
    require(value["env"] == expected_env, "Untrusted behavior environment", Code.INTEGRITY)
    require(value["host"] == value["site"]["host"] and value["port"] == value["site"]["port"],
            "Endpoint differs from resolved site", Code.INTEGRITY)
    for name, filename in (("profile", "profile.yaml"), ("source_lock", "source-lock.json")):
        require(digest(read_json(run / filename)) == value["compiled"][name], f"Compiled {name} modified", Code.INTEGRITY)
    require(read_json(run / "profile.yaml") == compile_profile(value["paths"], value["site"]),
            "Profile no longer matches resolution", Code.INTEGRITY)
    return value


def verify_runtime(snapshot):
    runtime, paths = snapshot["runtime"], snapshot["paths"]
    root = Path(paths["module_root"]).resolve()
    actual = {p.relative_to(root).as_posix() for p in root.rglob("*.py") if p.is_file()}
    require(actual == set(runtime["module_files"]), "Runtime Python file inventory differs", Code.INTEGRITY)
    for relative, record in runtime["module_files"].items():
        path = safe_file(root, relative)
        require(path.stat().st_size == record["bytes"] and sha256(path) == record["sha256"],
                f"Runtime module modified: {relative}", Code.INTEGRITY)
    require(sha256(paths["wheel"]) == runtime["wheel_sha256"], "Runtime wheel checksum differs", Code.INTEGRITY)
    try:
        with zipfile.ZipFile(paths["wheel"]) as wheel:
            members = {name[7:]: name for name in wheel.namelist() if name.startswith("md_wla/") and name.endswith(".py")}
            require(set(members) == actual, "Wheel/module inventory differs", Code.INTEGRITY)
            import hashlib
            for relative, member in members.items():
                require(hashlib.sha256(wheel.read(member)).hexdigest() == runtime["module_files"][relative]["sha256"],
                        f"Installed module differs from wheel: {relative}", Code.INTEGRITY)
    except (zipfile.BadZipFile, KeyError) as exc:
        raise DeployError(f"Invalid runtime wheel: {exc}", Code.INTEGRITY) from exc
    require(Path(paths["python"]).is_file(), "Runtime interpreter missing", Code.MISSING)
    # Explicit full scope executes the trusted, host-bound interpreter, not a metadata-supplied module.
    try:
        result = subprocess.run([paths["python"], "-I", "-B", "-c", PROBE, *runtime["dependencies"]],
                                env=snapshot["env"], capture_output=True, text=True, timeout=30, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise DeployError(f"Runtime probe unavailable: {exc}", Code.NOT_READY) from exc
    require(result.returncode == 0, f"Runtime probe failed: {result.stderr[-2000:]}", Code.NOT_READY)
    import json
    try:
        measured = json.loads(result.stdout)
    except ValueError as exc:
        raise DeployError("Invalid runtime probe output", Code.INTEGRITY) from exc
    for key in ("python_version", "architecture", "dependencies"):
        require(measured.get(key) == runtime[key], f"Actual runtime {key} differs", Code.INTEGRITY)
    require(measured.get("module_root") is not None and Path(measured["module_root"]).resolve() == root,
            "Interpreter resolves another md_wla installation", Code.INTEGRITY)
    require(Path(paths["environment_receipt"]).is_file(), "Runtime environment receipt missing", Code.MISSING)
    measured["environment_receipt_sha256"] = sha256(paths["environment_receipt"])
    return measured


def verify(run, *, scope="metadata", record=True):
    require(scope in {"metadata", "full"}, "Invalid verification scope")
    report = {"schema": "wla.deploy.verification.v1", "run_id": None, "observed_at": now(),
              "scope": scope, "passed": False, "source_provenance_verified": False,
              "ready_for_serve": False, "resolved_sha256": None}
    try:
        snapshot = load_run(run)
        report.update(run_id=snapshot["run_id"], resolved_sha256=sha256(Path(run) / "resolved.json"))
        info = inspect_bundle(snapshot["paths"]["bundle"], scope=scope)
        cp = snapshot["checkpoint"]
        require(info["bundle_id"] == cp["bundle_id"] and info["manifest"]["files"] == cp["files"],
                "Bundle changed since resolution", Code.INTEGRITY)
        lock = validate_lock(read_json(Path(run) / "source-lock.json"))
        expected = {"bundle": cp["bundle_id"], "training_source": cp["training_source"],
                    "backbone_revision": cp["backbone_revision"], "dataset_revision": cp["dataset_revision"],
                    "split": cp["split_hash"], "weights": cp["files"]["model.safetensors"]["sha256"],
                    "normalization": cp["files"]["normalization.json"]["sha256"]}
        require(all(lock["assets"][k] == v for k, v in expected.items()), "Source-lock/bundle mismatch", Code.INTEGRITY)
        require(lock["components"]["md_wla"]["source_commit"] == snapshot["runtime"]["source"]
                and lock["components"]["md_wla"]["artifact_sha256"] == snapshot["runtime"]["wheel_sha256"],
                "Source-lock/runtime mismatch", Code.INTEGRITY)
        if scope == "full":
            require(snapshot["orchestration"] == orchestration_identity(), "Orchestrator changed; resolve a new run", Code.INTEGRITY)
            report["runtime_measurement"] = verify_runtime(snapshot)
            require(Path(snapshot["paths"]["model_path"]).is_dir(), "Backbone snapshot missing", Code.MISSING)
        report.update(passed=True, artifact_integrity="full" if scope == "full" else "small_metadata_and_all_sizes")
        return report
    except DeployError as exc:
        report.update(error=str(exc), exit_code=int(exc.code))
        raise
    finally:
        if record and Path(run).is_dir():
            directory = Path(run) / "verifications" / uuid.uuid4().hex
            atomic_json(directory / "report.json", report, exclusive=True)
