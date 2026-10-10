"""Read-only inventory of preserved legacy delivery files, excluding large assets."""
import platform
from pathlib import Path
import sys

from .io import atomic_json, now, sha256


def inventory(root, output):
    root = Path(root).resolve()
    source = root / "venv-32d4d52871/lib/python3.12/site-packages/md_wla"
    paths = [root / "README.md", root / "docs/job61877_brainco_deployment_handoff.md",
             root / "venv-32d4d52871/pyvenv.cfg"]
    paths += sorted((root / "config").glob("*"))
    paths += sorted(source.rglob("*.py"))
    paths += sorted((source.parent).glob("*.pth"))
    files = {p.relative_to(root).as_posix(): {"bytes": p.stat().st_size, "sha256": sha256(p)}
             for p in paths if p.is_file()}
    report = {"schema": "wla.deploy.delivery_inventory.v1", "observed_at": now(), "root": str(root),
              "scope": "legacy_readme_handoff_configs_python_sources_venv_metadata_and_pth",
              "files": files, "model_python_file_count": len(list(source.rglob("*.py"))),
              "legacy_runtime_executed": False, "gpu_used": False, "robot_channels_opened": 0,
              "host_python": platform.python_version(), "host_architecture": platform.machine(),
              "inventory_python": sys.executable, "source_provenance_verified": False}
    atomic_json(output, report, exclusive=True)
    return {"files": len(files), "model_python_file_count": report["model_python_file_count"],
            "evidence": str(Path(output).absolute()), "legacy_runtime_executed": False}
