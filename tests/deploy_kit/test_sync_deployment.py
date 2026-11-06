"""Local-only fixtures for the deployment code sync.

Nothing here contacts a host: the embedded remote program is executed in-process
against throwaway directories under tmp_path, so every refusal path is covered
without SSH.
"""
import ast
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


def run_remote(root, files, check=False, replace=False, receipt=None, replace_files=()):
    tools = Path(root) / sync.DIRECTORY
    payload = {"tools": str(tools), "files": files, "check": check, "replace": replace,
               "receipt": receipt if receipt is not None else {"schema": sync.SCHEMA},
               "replace_files": list(replace_files)}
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


def test_robot_sync_ships_neutral_units_as_inert_assets(tmp_path):
    files, receipt = sync.build_sources('robot')
    for name in ('md_wla_hand_source.py', 'md_wla_hand_health.py',
                 *sync.SERVICE_TEMPLATES):
        assert name in files
    for name in sync.SERVICE_TEMPLATES:
        text = base64.b64decode(files[name]['data']).decode()
        command = next(line for line in text.splitlines() if line.startswith('ExecStart='))
        assert command.endswith('/tools/revo2_physical_agent_launcher.py')
        assert '--command-source' not in text and '--body-control' not in text
        assert 'Restart=no' in text
        # The field installation enables the system unit; the user unit stays a
        # static alternative. Both share the lifetime lock, so enabling both only
        # makes the second manager report a refused start at every boot.
        if name == 'revo2-physical-agent.service':
            assert 'WantedBy=multi-user.target' in text
        else:
            assert 'WantedBy=default.target' in text
    code, report, error = run_remote(tmp_path, files, receipt=receipt)
    assert code == 0, error
    assert set(path.name for path in tmp_path.iterdir()) == {'tools'}
    for name in sync.SERVICE_TEMPLATES:
        assert (tmp_path / 'tools' / name).is_file()
        assert report['files'][name]['state'] == 'written'


def local_script_imports(path):
    """Return repository-local Python modules imported by one shipped script."""
    tree = ast.parse(path.read_text())
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.partition('.')[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            imported.add(node.module.partition('.')[0])
    return {name + '.py' for name in imported
            if (sync.LOCAL_DIR / (name + '.py')).is_file()}


def test_thor_sync_closes_local_python_imports():
    """Every local import reachable from a current Thor entry ships with it."""
    shipped = set(sync.THOR_FILES)
    pending = [name for name in sync.THOR_FILES if name.endswith('.py')]
    visited = set()
    while pending:
        name = pending.pop()
        if name in visited:
            continue
        visited.add(name)
        dependencies = local_script_imports(sync.LOCAL_DIR / name)
        assert dependencies <= shipped, f'{name} missing local dependencies: {sorted(dependencies - shipped)}'
        pending.extend(dependencies - visited)


def test_thor_sync_ships_every_run_entry_target():
    tree = ast.parse((sync.LOCAL_DIR / 'run_entry.py').read_text())
    allowed = next(node.value for node in ast.walk(tree)
                   if isinstance(node, ast.Assign)
                   for target in node.targets
                   if isinstance(target, ast.Name) and target.id == 'allowed')
    entries = {element.value for element in allowed.elts}
    assert entries <= set(sync.THOR_FILES)
    assert 'gr00t_official_client.py' in entries


def test_thor_receipt_hashes_dirty_untracked_gr00t_entry_bytes():
    files, receipt = sync.build_sources('thor')
    name = 'gr00t_official_client.py'
    raw = (sync.LOCAL_DIR / name).read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    assert base64.b64decode(files[name]['data']) == raw
    assert files[name]['sha256'] == digest
    assert receipt['files'][name] == digest


def test_thor_live_wrapper_keeps_the_explicit_consent_flags():
    """The short entry may not lose the safety-relevant parts of the long one."""
    assert "md_wla_thor_live.sh" in sync.THOR_FILES
    text = (sync.LOCAL_DIR / "md_wla_thor_live.sh").read_text()
    for fixed in ("--accept-host-observed-diagnostic", "--permit-body-actuation",
                  "--permit-hand-actuation",
                  "releases/md_wla-revo2-job76639-step540/bundle",
                  "tools/run_entry.py md_wla_thor_start.py"):
        assert fixed in text, fixed
    # Deployment does not gate on training-source provenance: the wrapper must not
    # carry a per-checkpoint approval that would have to be edited per model.
    assert "MD_WLA_ALLOW_DIRTY_REVO2_SOURCE" not in text


def test_thor_live_wrapper_selects_the_bundle_per_run():
    """The bundle names the trained model, so it must not require editing the file.

    It stays a reviewed default (the bridge still refuses a bundle that differs
    from the model service receipt) but an operator points a run at another model
    with MD_WLA_BUNDLE instead of patching a deployed script.
    """
    text = (sync.LOCAL_DIR / "md_wla_thor_live.sh").read_text()
    assert 'bundle=${MD_WLA_BUNDLE:-releases/md_wla-revo2-job76639-step540/bundle}' in text
    assert '--bundle "$bundle"' in text
    # The permits stay literal: a bundle override must not become a general
    # passthrough for the actuation flags.
    assert '--permit-body-actuation' in text
    assert '--permit-hand-actuation' in text
    # Exactly one call site passes the bundle, and it passes the variable.
    assert text.count("--bundle") == 1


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


def test_scoped_replace_writes_only_the_named_file(tmp_path):
    """A proven-superset update must not become licence to rewrite the host tree."""
    files = files_payload(sync.ROBOT_FILES)
    run_remote(tmp_path, files)
    approved = tmp_path / "tools" / "md_wla_robot_start.py"
    untouched = tmp_path / "tools" / "stop_native.py"
    approved.write_bytes(b"# stale copy\n")
    untouched.write_bytes(b"# host hotfix, not ours\n")

    code, report, _ = run_remote(tmp_path, files,
                                 replace_files=["md_wla_robot_start.py"])
    assert code == 1, "an unresolved divergence must still fail the run"
    assert report["replace_files"] == ["md_wla_robot_start.py"]
    assert report["files"]["md_wla_robot_start.py"]["state"] == "written"
    assert report["files"]["stop_native.py"]["state"] == "differs"
    assert report["refused"] == ["stop_native.py"]
    assert approved.read_bytes() == (sync.LOCAL_DIR / "md_wla_robot_start.py").read_bytes()
    assert untouched.read_bytes() == b"# host hotfix, not ours\n"
    assert report["receipt"] is None, "no receipt while the tree is not fully in sync"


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
