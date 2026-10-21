"""Local-only fixtures for the deployment code sync.

Nothing here contacts a host: the embedded remote program is executed in-process
against throwaway directories under tmp_path, so every refusal path is covered
without SSH.
"""
import base64
import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
import sys

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "src" / "md_wla_deploy_kit" / "sync_deployment.py"
spec = importlib.util.spec_from_file_location("sync_deployment", SCRIPT)
sync = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sync)


def files_payload(names):
    payload = {}
    for name in names:
        data = (sync.LOCAL_DIR / name).read_bytes()
        payload[name] = {"data": base64.b64encode(data).decode(),
                         "sha256": hashlib.sha256(data).hexdigest()}
    return payload


def run_remote(root, files, check=False, replace=False, receipt=None):
    tools = Path(root) / sync.DIRECTORY
    payload = {"tools": str(tools), "files": files, "check": check, "replace": replace,
               "receipt": receipt if receipt is not None else {"schema": sync.SCHEMA}}
    proc = subprocess.run([sys.executable, "-I", "-B", "-c", sync.REMOTE_PROGRAM],
                          input=json.dumps(payload).encode(), capture_output=True)
    report = json.loads(proc.stdout) if proc.stdout else None
    return proc.returncode, report, proc.stderr.decode()


def test_file_sets_are_legacy_free_and_present():
    for names in (sync.THOR_FILES, sync.ROBOT_FILES, sync.ASSETS["thor"], sync.ASSETS["robot"]):
        assert len(names) == len(set(names))
    names = set(sync.THOR_FILES) | set(sync.ROBOT_FILES)
    assert not [name for name in names if "job61877" in name]
    for host in ("thor", "robot"):
        for path in sync.local_files(host).values():
            assert path.is_file(), path
    # The robot never needs model tooling; the only overlap is a stdlib-only module
    # both hosts import, named explicitly so an accident still fails this test.
    assert "md_wla_robot_start.py" not in sync.THOR_FILES
    assert set(sync.ROBOT_FILES) & set(sync.THOR_FILES) == set(sync.SHARED_FILES)


def test_thor_live_wrapper_keeps_the_explicit_consent_flags():
    """The short entry may not lose the safety-relevant parts of the long one."""
    assert "md_wla_thor_live.sh" in sync.THOR_FILES
    text = (sync.LOCAL_DIR / "md_wla_thor_live.sh").read_text()
    for fixed in ("--accept-host-observed-diagnostic", "--permit-body-actuation",
                  "--permit-hand-actuation", "--hand-controller-id pico-revo2-policy-r1",
                  "releases/md_wla-revo2-job65887-step2200/bundle",
                  "tools/run_entry.py md_wla_thor_start.py"):
        assert fixed in text, fixed


def test_writes_once_then_reports_match(tmp_path):
    files, receipt_in = sync.build_sources("robot")
    code, report, _ = run_remote(tmp_path, files, receipt=receipt_in)
    assert code == 0
    assert report["files"]["md_wla_robot_start.py"]["state"] == "written"
    assert report["receipt"]["path"].endswith("tools/source-receipt.json")
    receipt = json.loads((tmp_path / "tools" / "source-receipt.json").read_text())
    assert receipt["schema"] == sync.SCHEMA
    assert receipt["git_commit"] == receipt_in["git_commit"]
    assert receipt["files"]["md_wla_robot_start.py"] == files["md_wla_robot_start.py"]["sha256"]
    assert receipt["created_at"] and receipt["remote_output"].endswith("tools")

    code, report, _ = run_remote(tmp_path, files)
    assert code == 0
    assert report["files"]["md_wla_robot_start.py"]["state"] == "match"


def test_check_reports_difference_without_writing(tmp_path):
    files = files_payload(sync.ROBOT_FILES)
    run_remote(tmp_path, files)
    target = tmp_path / "tools" / "md_wla_robot_start.py"
    target.write_bytes(b"# divergent target copy\n")

    code, report, _ = run_remote(tmp_path, files, check=True)
    assert code == 1
    assert report["changed"] == ["md_wla_robot_start.py"]
    assert report["files"]["md_wla_robot_start.py"]["state"] == "differs"
    assert target.read_bytes() == b"# divergent target copy\n"


def test_differing_target_needs_replace(tmp_path):
    files = files_payload(sync.ROBOT_FILES)
    run_remote(tmp_path, files)
    target = tmp_path / "tools" / "md_wla_robot_start.py"
    target.write_bytes(b"# divergent target copy\n")

    code, report, _ = run_remote(tmp_path, files)
    assert code == 1
    assert report["refused"] == ["md_wla_robot_start.py"]
    assert report["receipt"] is None
    assert target.read_bytes() == b"# divergent target copy\n"

    code, report, _ = run_remote(tmp_path, files, replace=True)
    assert code == 0
    assert report["files"]["md_wla_robot_start.py"]["state"] == "written"
    assert target.read_bytes() == (sync.LOCAL_DIR / "md_wla_robot_start.py").read_bytes()


def test_leaves_unrelated_target_files_alone(tmp_path):
    tools = tmp_path / "tools"
    tools.mkdir(parents=True)
    (tools / "launch_job61877_thor_service.py").write_bytes(b"# retired entry, kept as evidence\n")
    run_remote(tmp_path, files_payload(sync.ROBOT_FILES))
    assert (tools / "launch_job61877_thor_service.py").read_bytes() == b"# retired entry, kept as evidence\n"


def test_refuses_unsafe_targets(tmp_path):
    files = files_payload(sync.ROBOT_FILES)
    name = "md_wla_robot_start.py"

    bad_name = {"../escape.py": files[name]}
    assert run_remote(tmp_path, bad_name)[0] != 0

    bad_hash = {name: dict(files[name], sha256="0" * 64)}
    assert run_remote(tmp_path, bad_hash)[0] != 0

    tools = tmp_path / "tools"
    tools.mkdir()
    victim = tmp_path / "elsewhere.py"
    victim.write_bytes(b"# not the sync target\n")
    (tools / name).symlink_to(victim)
    assert run_remote(tmp_path, files)[0] != 0
    assert victim.read_bytes() == b"# not the sync target\n"

    other = tmp_path / "code"
    code, report, _ = run_remote(other, files)
    assert code != 0
    assert not (other / "code").exists()


def test_receipt_records_local_hashes_and_revision():
    files, receipt = sync.build_sources("thor")
    assert receipt["schema"] == sync.SCHEMA
    assert receipt["host"] == "thor"
    assert receipt["directory"] == "tools"
    assert isinstance(receipt["synced_paths_dirty"], bool)
    assert receipt["git_commit"] is None or len(receipt["git_commit"]) == 40
    for name, entry in files.items():
        data = (sync.LOCAL_DIR / name).read_bytes() if (sync.LOCAL_DIR / name).exists() \
            else (sync.ASSET_DIR / name).read_bytes()
        assert entry["sha256"] == hashlib.sha256(data).hexdigest()
        assert receipt["files"][name] == entry["sha256"]


def test_cli_rejects_relative_root_without_contacting_a_host():
    proc = subprocess.run([sys.executable, str(SCRIPT), "--host", "thor", "--target-root", "relative/root"],
                          capture_output=True, text=True)
    assert proc.returncode != 0
    assert "absolute path" in proc.stderr
