"""Observed orchestration installation evidence, separate from model/runtime evidence."""
from importlib import metadata
import hashlib
from pathlib import Path
import platform
import sys
import zipfile

from . import __version__
from .errors import Code, require
from .io import atomic_json, digest, now, sha256


def installation_receipt(wheel, test_report, output):
    root = Path(__file__).parent.resolve()
    files = {p.relative_to(root).as_posix(): sha256(p) for p in sorted(root.rglob("*.py"))}
    with zipfile.ZipFile(wheel) as archive:
        wheel_files = {name[len("md_wla_deploy/"):]: hashlib.sha256(archive.read(name)).hexdigest()
                       for name in archive.namelist() if name.startswith("md_wla_deploy/") and name.endswith(".py")}
    require(files == wheel_files, "Executing orchestrator differs from wheel", Code.INTEGRITY)
    require(metadata.version("md-wla-deploy") == __version__, "Installed package version mismatch", Code.INTEGRITY)
    report = {"schema": "wla.deploy.installation_receipt.v1", "observed_at": now(),
              "package": "md-wla-deploy", "version": __version__, "python": sys.executable,
              "python_version": platform.python_version(), "architecture": platform.machine(),
              "module_root": str(root), "source_files": files, "source_tree_sha256": digest(files),
              "wheel": str(Path(wheel).resolve()), "wheel_sha256": sha256(wheel),
              "wheel_matches_executing_python_sources": True,
              "test_report": str(Path(test_report).resolve()), "test_report_sha256": sha256(test_report),
              "scope": "orchestration_installation_only", "model_runtime_verified": False}
    atomic_json(output, report, exclusive=True)
    return report
