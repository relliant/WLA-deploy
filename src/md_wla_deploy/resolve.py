"""Pin model/runtime/site once; resolving never starts a worker or imports its code."""
import os
from pathlib import Path
import shutil
import uuid

from .adapters.brainco import FLAGS, inspect_bundle, server_argv
from .errors import Code, require
from .io import atomic_json, digest, now, read_json, sha256
from .profiles import compile_lock, compile_profile
from .registry import Registry


def orchestration_identity():
    root = Path(__file__).parent
    return {"kind": "source-tree-sha256", "files": {
        str(p.relative_to(root)): sha256(p) for p in sorted(root.rglob("*.py"))}}


def absolute(base, value):
    path = Path(value).expanduser()
    return str((path if path.is_absolute() else Path(base) / path).absolute())


def resolve(root, checkpoint_id, runtime_id, site_id, output, *, mode="recorded_shadow", allow_alias=False):
    require(mode == "recorded_shadow", "Only recorded_shadow/no-robot supported", Code.UNSUPPORTED)
    registry = Registry(root)
    checkpoint = registry.select(checkpoint_id, allow_alias=allow_alias)
    runtime, site = registry.get("runtimes", runtime_id), registry.get("sites", site_id)
    require(runtime["environment"] == FLAGS, "Unsupported behavior flags", Code.UNSUPPORTED)
    require(runtime_id in site["runtimes"], "Site has no runtime binding", Code.MISSING)
    require(checkpoint["bundle_id"] in site["bundles"], "Site has no bundle binding", Code.MISSING)
    require(checkpoint["backbone_revision"] in site["backbones"], "Site has no backbone binding", Code.MISSING)
    site_base = registry.root / "configs" / "sites"
    artifact_root = Path(absolute(site_base, site["artifact_root"])).resolve()
    bundle = Path(absolute(artifact_root, site["bundles"][checkpoint["bundle_id"]])).resolve()
    require(bundle.is_relative_to(artifact_root), "Bundle locator escapes artifact root", Code.INTEGRITY)
    binding = site["runtimes"][runtime_id]
    paths = {key: absolute(site_base, value) for key, value in binding.items()}
    paths.update(bundle=str(bundle), model_path=absolute(site_base, site["backbones"][checkpoint["backbone_revision"]]),
                 trace=absolute(site_base, site["trace"]))
    info = inspect_bundle(bundle, scope="metadata")
    require(info["bundle_id"] == checkpoint["bundle_id"] and info["manifest"]["files"] == checkpoint["files"],
            "Registered bundle identity changed", Code.INTEGRITY)
    lock = compile_lock(checkpoint, runtime, read_json(absolute(site_base, site["source_lock_template"])))
    profile = compile_profile(paths, site)
    output = Path(output).absolute()
    require(not output.exists(), "Run directory already exists")
    # Exact safe environment, without inherited PYTHONPATH, LD_PRELOAD, behavior overrides or credentials.
    env = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "PYTHONNOUSERSITE": "1", **runtime["environment"]}
    snapshot = {"schema": "wla.deploy.resolved.v1", "run_id": uuid.uuid4().hex, "created_at": now(),
                "requested_checkpoint": checkpoint_id, "checkpoint": checkpoint, "runtime": runtime, "site": site,
                "content_hashes": {"checkpoint": digest(checkpoint), "runtime": digest(runtime), "site": digest(site)},
                "orchestration": orchestration_identity(), "mode": mode,
                "authorization": {"no_robot": True, "actuation": False}, "paths": paths,
                "host": site["host"], "port": site["port"], "argv": server_argv(paths, site), "env": env,
                "compiled": {"profile": digest(profile), "source_lock": digest(lock)}}
    output.parent.mkdir(parents=True, exist_ok=True)
    staging = output.parent / f".resolve-{uuid.uuid4().hex}"
    staging.mkdir()
    try:
        atomic_json(staging / "resolved.json", snapshot, exclusive=True)
        # JSON is valid YAML: no YAML dependency and strict field shapes preserved.
        atomic_json(staging / "profile.yaml", profile, exclusive=True)
        atomic_json(staging / "source-lock.json", lock, exclusive=True)
        atomic_json(staging / "seal.json", {"schema": "wla.deploy.seal.v1", "resolved_sha256": sha256(staging / "resolved.json")},
                    exclusive=True)
        atomic_json(staging / "resolution-receipt.json", {"schema": "wla.deploy.resolution_receipt.v1",
                    "run_id": snapshot["run_id"], "state": "resolved", "scope": "metadata",
                    "source_provenance_verified": False, "resolved_sha256": sha256(staging / "resolved.json")}, exclusive=True)
        # Lock coordinates concurrent writers; rename publishes complete output only.
        from .io import locked
        with locked(output.parent / ".resolve.lock"):
            require(not output.exists(), "Run directory already exists")
            os.rename(staging, output)
    finally:
        if staging.exists():
            shutil.rmtree(staging)
    return snapshot
