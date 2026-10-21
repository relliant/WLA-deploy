"""Local-only fixtures for the explicit --output contract of the Thor ops tool.

No host, service, bundle weights or network are involved: every test runs the
tool against a throwaway root and asserts where a report may and may not appear.
"""
import json
from pathlib import Path
import subprocess
import sys

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "md_wla_thor_ops.py"


def run_ops(*argv):
    return subprocess.run([sys.executable, "-I", "-B", str(SCRIPT), *argv],
                          capture_output=True, text=True)


def base_root(tmp_path):
    root = tmp_path / "root"
    (root / "experiments").mkdir(parents=True)
    # Deployed roots are group-writable; the tool must not depend on their mode.
    (root / "experiments").chmod(0o775)
    return root


def test_output_is_required(tmp_path):
    root = base_root(tmp_path)
    proc = run_ops("status", "--root", str(root), "--bundle", str(root / "bundle"))
    assert proc.returncode == 2
    assert "--output" in proc.stderr


def test_missing_output_directory_is_refused_and_not_created(tmp_path):
    root = base_root(tmp_path)
    out = tmp_path / "reports"
    proc = run_ops("status", "--root", str(root), "--bundle", str(root / "bundle"),
                   "--output", str(out))
    assert proc.returncode != 0
    assert "existing directory" in proc.stderr
    assert not out.exists()
    assert not (root / "experiments" / "operations").exists()


def test_symlinked_and_relative_outputs_are_refused(tmp_path):
    root = base_root(tmp_path)
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real)

    proc = run_ops("status", "--root", str(root), "--bundle", str(root / "bundle"),
                   "--output", str(link))
    assert proc.returncode != 0
    assert "not a symlink" in proc.stderr
    assert not list(real.iterdir())

    proc = run_ops("status", "--root", str(root), "--bundle", str(root / "bundle"),
                   "--output", "reports")
    assert proc.returncode != 0
    assert "absolute path" in proc.stderr


def test_failure_still_writes_one_reports_and_creates_no_experiment_directory(tmp_path):
    root = base_root(tmp_path)
    out = tmp_path / "reports"
    out.mkdir()
    proc = run_ops("status", "--root", str(root), "--bundle", str(root / "bundle"),
                   "--output", str(out))
    assert proc.returncode == 1
    reports = list(out.glob("*-status.json"))
    assert len(reports) == 1
    report = json.loads(reports[0].read_text())
    assert report["command"] == "status"
    assert report["passed"] is False
    assert report["robot_commands_sent"] == 0
    assert report["physical_control_ready"] is False
    assert report["strict_numerical_parity_passed"] is False
    assert report["report_path"] == str(reports[0])
    assert report["artifact_directory"] == str(out)
    # The tool never invents a per-run directory under the deployment root.
    assert sorted(p.name for p in (root / "experiments").iterdir()) == []
    # The old group-writable-directory precondition must not be the failure mode.
    assert "not writable by others" not in report["error"]


def test_recorded_smoke_requires_an_explicit_request(tmp_path):
    root = base_root(tmp_path)
    out = tmp_path / "reports"
    out.mkdir()
    proc = run_ops("recorded-smoke", "--root", str(root), "--bundle", str(root / "bundle"),
                   "--output", str(out))
    assert proc.returncode == 2
    assert "explicit --request" in proc.stderr
    assert not list(out.iterdir())
