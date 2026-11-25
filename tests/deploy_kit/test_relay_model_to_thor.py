"""Local-only checks for the OSS model relay.

Nothing here contacts a host or an OSS bucket: the signing, path, service-command
and space rules are exercised in-process against throwaway directories, so every
refusal path is covered without SSH or credentials.
"""
import base64
import hashlib
import importlib.util
import inspect
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

KIT = Path(__file__).resolve().parents[2] / "src" / "md_wla_deploy_kit"


def load_module(name):
    spec = importlib.util.spec_from_file_location(name, KIT / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


relay = load_module("relay_model_to_thor")
puller = load_module("relay_thor_puller")
uploader = load_module("relay_h100_uploader")

RELEASE = "md_wla-revo2-job76639-step540"
ROOT = "/home/nvidia/lsy/mondo-wla-deploy"


# ------------------------------------------------------------------ release name

def test_release_name_is_derived_from_the_checkpoint_path():
    checkpoint = "/data/nas_ray/home/allen.he/md_wla_revo2_runs/wb90v10-8g/checkpoints/step-540"
    assert relay.derive_release_name(checkpoint) == "md_wla-revo2-wb90v10-8g-step540"


def test_release_name_falls_back_when_the_path_is_not_a_checkpoints_tree():
    assert relay.derive_release_name("/models/runA/v3") == "md_wla-revo2-runA-v3"


def test_release_name_override_is_validated():
    assert relay.derive_release_name("/x/checkpoints/step-1", "custom-name") == "custom-name"
    for bad_name in ("../escape", "with space", "", ".hidden"):
        with pytest.raises(relay.RelayError):
            relay.derive_release_name("/x/checkpoints/step-1", bad_name)


# --------------------------------------------------------------- service commands

def service_args(**overrides):
    args = relay.parse_arguments(["--checkpoint", f"{ROOT}/checkpoints/step-540",
                                  "--thor-root", ROOT,
                                  "--backbone-config", f"{ROOT}/configs/qwen/config.json"])
    for name, value in overrides.items():
        setattr(args, name, value)
    return args


@pytest.mark.parametrize("dirty", [False, True])
def test_checkpoint_retains_dirty_identity_without_blocking(monkeypatch, dirty):
    identity = "c" * 64
    report = {"success_marker": True, "bytes": 1024, "files": 1,
              "training_source_dirty": dirty, "dirty_source_identity": identity}
    monkeypatch.setattr(relay, "run_driver", lambda *a, **kw: report)
    args = service_args()
    assert relay.probe_checkpoint(args, "/tmp/relay-test") == report
    assert args.allow_dirty_training_source == (identity if dirty else None)
    if dirty:
        arguments = relay.export_arguments(
            args, "/tmp/relay-test", "/tmp/bundle", "/tmp/config",
            {"adapter_source": "a" * 40, "dirty": False})
        assert arguments[-2:] == ["--allow-dirty-source", identity]
        assert identity in relay.service_commands(args, RELEASE)["start"]


@pytest.mark.parametrize("marker,size", [(False, 1024), (True, 0)])
def test_checkpoint_still_requires_complete_nonempty_files(monkeypatch, marker, size):
    report = {"success_marker": marker, "bytes": size, "files": 1,
              "training_source_dirty": True, "dirty_source_identity": "c" * 64}
    monkeypatch.setattr(relay, "run_driver", lambda *a, **kw: report)
    with pytest.raises(relay.RelayError):
        relay.probe_checkpoint(service_args(), "/tmp/relay-test")


def test_start_command_serves_the_release_as_a_foreground_process():
    commands = relay.service_commands(service_args(), RELEASE)
    start = commands["start"]
    assert start.startswith("cd " + ROOT)
    assert f"{ROOT}/entrypoints/thor/launch_thor_model_service.py" in start
    assert f"{ROOT}/.venv-md_wla-thor/bin/python -I -B" in start
    assert f"--bundle {ROOT}/releases/{RELEASE}/bundle" in start
    assert "--model-path" not in start
    assert commands["construction_mode"] == "bundle"
    assert "model_path" not in commands
    assert commands["foreground"] is True
    assert "not started on boot" in commands["note"]


def test_commands_quote_and_override_polluted_root_environment(monkeypatch):
    root = "/tmp/Thor root's checkout"
    args = service_args(thor_root=root)
    monkeypatch.setenv("MD_WLA_SOURCE_ROOT", "/legacy")
    commands = relay.service_commands(args, RELEASE)
    expected = "MD_WLA_SOURCE_ROOT=" + "'" + root.replace("'", "'\"'\"'") + "'"
    for command in (commands["start"], commands["stop"]):
        assert expected in command
        assert "MD_WLA_ROOT=" in command
        assert "/legacy" not in command


def test_start_command_never_mentions_systemd():
    commands = relay.service_commands(service_args(), RELEASE)
    for value in commands.values():
        assert "systemctl" not in str(value)


def test_start_command_carries_the_episode_waiver_as_an_environment_prefix():
    waiver = "a" * 64
    commands = relay.service_commands(service_args(), RELEASE, waiver)
    assert commands["start"].startswith(f"cd {ROOT} && MD_WLA_SOURCE_ROOT={ROOT}")
    assert f"MD_WLA_ALLOW_MISSING_REVO2_EPISODES={waiver}" in commands["start"]


def test_start_command_carries_the_dirty_source_approval():
    identity = "b" * 64
    commands = relay.service_commands(
        service_args(allow_dirty_training_source=identity), RELEASE)
    assert f"MD_WLA_ALLOW_DIRTY_REVO2_SOURCE={identity}" in commands["start"]


def test_thor_operations_binds_quoted_selected_root(monkeypatch):
    root = "/tmp/Thor root's checkout"
    args = service_args(thor_root=root)
    seen = {}
    class Completed:
        returncode = 0
        stdout = b'{"ok": true}'
    monkeypatch.setattr(relay, "ssh_run",
                        lambda host, command, **kw: seen.update(command=command) or Completed())
    relay.thor_operations(args, "status", root + "/bundle")
    expected = "MD_WLA_SOURCE_ROOT='" + root.replace("'", "'\"'\"'") + "'"
    assert expected in seen["command"]
    assert "MD_WLA_ROOT=" in seen["command"]
    assert "entrypoints/thor/md_wla_thor_ops.py" in seen["command"]


def test_stop_command_is_bound_to_the_same_bundle():
    commands = relay.service_commands(service_args(), RELEASE)
    stop = commands["stop"]
    assert f"{ROOT}/entrypoints/thor/md_wla_thor_ops.py stop" in stop
    assert f"--bundle {ROOT}/releases/{RELEASE}/bundle" in stop


def test_v2_rejects_an_external_model_path():
    with pytest.raises(relay.RelayError, match="self-contained"):
        relay.service_commands(service_args(model_path="/elsewhere/backbone"), RELEASE)


def test_v1_requires_and_preserves_an_explicit_model_path():
    with pytest.raises(relay.RelayError, match="explicit --model-path"):
        relay.service_commands(service_args(), RELEASE, bundle_schema="g1.revo2.bundle.v1")
    commands = relay.service_commands(service_args(model_path="/elsewhere/backbone"), RELEASE,
                                      bundle_schema="g1.revo2.bundle.v1")
    assert "--model-path /elsewhere/backbone" in commands["start"]
    assert commands["construction_mode"] == "legacy_external"


# ---------------------------------------------------------------- bundle semantics

def test_episode_waiver_is_none_when_episode_ids_are_present():
    normalization = {"statistics_hash": "b" * 64, "train_source_episode_ids": ["e1"]}
    assert relay.episode_waiver(normalization) is None


def test_episode_waiver_returns_the_statistics_hash_when_episode_ids_are_missing():
    assert relay.episode_waiver({"statistics_hash": "c" * 64}) == "c" * 64


def test_episode_waiver_refuses_a_bundle_without_a_usable_hash():
    with pytest.raises(relay.RelayError):
        relay.episode_waiver({"statistics_hash": "short"})
    with pytest.raises(relay.RelayError):
        relay.episode_waiver([])


def test_episode_waiver_is_none_for_a_descriptor_without_an_identity_hash():
    # The tail-hands recipe publishes ranges, not per-episode provenance, and names
    # no statistics hash at all; the installed loader accepts that descriptor.
    assert relay.episode_waiver({"schema": "g1-revo2-normalization-v1"}) is None


def test_export_arguments_carry_the_declared_architecture_environment():
    code = {"adapter_source": "a" * 40, "dirty": False}
    args = service_args(architecture_environment="BLOCK0_QK_NORM_BLEND=1.0,ACTION_MASK=0")
    arguments = relay.export_arguments(args, "/tmp/work", "/tmp/bundle", "/model.yaml", code)
    assert arguments[-2:] == ["--architecture-environment",
                              "BLOCK0_QK_NORM_BLEND=1.0,ACTION_MASK=0"]
    plain = relay.export_arguments(service_args(), "/tmp/work", "/tmp/bundle",
                                   "/model.yaml", code)
    assert "--architecture-environment" not in plain


def test_cli_accepts_the_architecture_environment_declaration():
    args = relay.parse_arguments(
        ["--checkpoint", "/checkpoint", "--thor-root", "/thor",
         "--architecture-environment", "BLOCK0_QK_NORM_BLEND=1.0"])
    assert args.architecture_environment == "BLOCK0_QK_NORM_BLEND=1.0"


def test_bundle_estimate_stays_below_the_checkpoint():
    assert relay.estimate_bundle_bytes(24_700_000_000) < 24_700_000_000
    assert relay.estimate_bundle_bytes(24_700_000_000) > 20_000_000_000


def test_source_identity_helpers_and_rejection_calls_are_removed():
    source = inspect.getsource(relay)
    for obsolete in ("require_servable_bundle", "git_state", "REMOTE_GIT_DRIVER",
                     "remote_training_state", "assert_adapter_source"):
        assert obsolete not in source


def dirty_bundle_report():
    return {"schema": "g1.revo2.bundle.v2", "files": 11, "bytes": 1024,
            "manifest_sha256": "f" * 64, "adapter_source": "a" * 40,
            "adapter_dirty": True,
            "normalization": {"train_source_episode_ids": ["e1"]}}


def selection_report():
    return {"selection": {"schema": "g1.revo2.bundle.v2", "bundle_id": "e" * 64}}


def test_no_sync_export_reads_remote_code_revision_without_git(monkeypatch, tmp_path):
    remote = tmp_path / "remote-training"
    remote.mkdir()
    revision = "b" * 40
    (remote / "CODE_REVISION").write_text(revision + "\n")
    args = service_args(sync_source=False, training_source=str(remote))

    def embedded_metadata(stage, host, python, source, **kwargs):
        assert stage == "export-metadata"
        assert "git" not in source.lower()
        completed, report = run_embedded(sys.executable, source, kwargs["request"])
        assert completed.returncode == 0
        return report

    monkeypatch.setattr(relay, "run_driver", embedded_metadata)
    code = relay.export_code(args)
    assert code == {"commit": None, "adapter_source": revision, "dirty": True,
                    "source_identity_checked": False,
                    "source_metadata": str(remote / "CODE_REVISION")}


def test_sync_export_reads_local_code_revision_not_remote_metadata(monkeypatch, tmp_path):
    local = tmp_path / "local-training"
    remote = tmp_path / "remote-training"
    local.mkdir()
    remote.mkdir()
    local_revision, remote_revision = "c" * 40, "d" * 40
    (local / "CODE_REVISION").write_text(local_revision + "\n")
    (remote / "CODE_REVISION").write_text(remote_revision + "\n")
    args = service_args(sync_source=True, local_training_repo=str(local),
                        training_source=str(remote))
    monkeypatch.setattr(relay, "run_driver", lambda *_a, **_kw: pytest.fail("remote queried"))
    monkeypatch.setattr(relay.subprocess, "run", lambda *_a, **_kw: pytest.fail("git/subprocess called"))
    code = relay.export_code(args)
    assert code["adapter_source"] == local_revision
    assert code["source_metadata"] == str(local / "CODE_REVISION")
    assert code["dirty"] is True and code["source_identity_checked"] is False


def test_explicit_adapter_source_is_metadata_without_identity_check(monkeypatch):
    revision = "e" * 40
    args = service_args(adapter_source=revision)
    monkeypatch.setattr(relay, "run_driver", lambda *_a, **_kw: pytest.fail("remote queried"))
    monkeypatch.setattr(relay.subprocess, "run", lambda *_a, **_kw: pytest.fail("git/subprocess called"))
    assert relay.export_code(args) == {
        "commit": None, "adapter_source": revision, "dirty": True,
        "source_identity_checked": False, "source_metadata": "--adapter-source"}


def test_cached_deploy_preserves_bundle_source_despite_differing_args(monkeypatch):
    args = service_args(keep_work=True, sync_source=False, adapter_source="b" * 40)
    monkeypatch.setattr(relay, "thor_layout_preflight", lambda *_args: None)
    monkeypatch.setattr(relay, "ship_export_tool", lambda *_args: None)
    monkeypatch.setattr(relay, "probe_checkpoint", lambda *_args: {
        "bytes": 2048, "model_config": "configs/revo2.yaml"})
    monkeypatch.setattr(relay, "thor_preflight", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(relay, "bundle_manifest_exists", lambda *_args: True)
    monkeypatch.setattr(relay, "probe_bundle", lambda *_args: dirty_bundle_report())
    monkeypatch.setattr(relay, "export_bundle", lambda *_args: pytest.fail("bundle re-exported"))
    monkeypatch.setattr(relay, "upload_bundle", lambda *_args, **_kwargs: {})
    monkeypatch.setattr(relay, "open_ssh_credentials", lambda *_args: {})
    monkeypatch.setattr(relay, "pull_release", lambda *_args: {})
    monkeypatch.setattr(relay, "probe_selection", lambda *_args: selection_report())
    monkeypatch.setattr(relay, "build_receipt", lambda *_args, **_kwargs: {
        "service": {"bundle": "/release/bundle"}})

    result = relay.deploy(args)

    assert result["ok"] is True
    assert result["code"] == {
        "commit": "a" * 40, "adapter_source": "a" * 40, "dirty": True}
    assert result["code"]["adapter_source"] != args.adapter_source
    assert result["bundle"]["adapter_dirty"] is True


def test_verify_preserves_installed_source_despite_differing_args(monkeypatch):
    args = service_args(adapter_source="b" * 40)
    monkeypatch.setattr(relay, "thor_layout_preflight", lambda *_a: None)
    monkeypatch.setattr(relay, "run_driver", lambda *_a, **_kw: dirty_bundle_report())
    monkeypatch.setattr(relay, "probe_selection", lambda *_a: selection_report())
    seen = {}
    monkeypatch.setattr(relay, "build_receipt",
                        lambda _a, _r, bundle, *_rest, **_kw:
                        seen.update(bundle=bundle) or {"service": {"bundle": "/release/bundle"}})
    result = relay.verify_existing_release(args, RELEASE)
    assert result["bundle"]["adapter_source"] == "a" * 40
    assert seen["bundle"]["adapter_source"] != args.adapter_source


def test_verify_existing_release_accepts_a_dirty_exporter(monkeypatch):
    args = service_args()
    monkeypatch.setattr(relay, "thor_layout_preflight", lambda *_args: None)
    monkeypatch.setattr(relay, "run_driver", lambda *_args, **_kwargs: dirty_bundle_report())
    monkeypatch.setattr(relay, "probe_selection", lambda *_args: selection_report())
    monkeypatch.setattr(relay, "build_receipt", lambda *_args, **_kwargs: {
        "service": {"bundle": "/release/bundle"}})

    result = relay.verify_existing_release(args, RELEASE)

    assert result["verify_only"] is True
    assert result["bundle"]["adapter_dirty"] is True


def test_repair_preserves_source_bundle_metadata_despite_differing_args(monkeypatch):
    args = service_args(adapter_source="b" * 40)
    monkeypatch.setattr(relay, "thor_layout_preflight", lambda *_a: None)
    monkeypatch.setattr(relay, "run_driver", lambda *_a, **_kw: dirty_bundle_report())
    monkeypatch.setattr(relay, "probe_bundle", lambda *_a: dirty_bundle_report())
    seen = {}
    monkeypatch.setattr(relay, "upload_bundle",
                        lambda _a, _w, _r, _bundle, _model, code, *_rest, **_kw:
                        seen.update(code=code) or {})
    monkeypatch.setattr(relay, "open_ssh_credentials", lambda *_a: {})
    monkeypatch.setattr(relay, "run_shipped_program", lambda *_a, **_kw: {
        "verified": 11, "fetched": 0, "files": 11, "seconds": 0.1})
    monkeypatch.setattr(relay, "probe_selection", lambda *_a: selection_report())
    monkeypatch.setattr(relay, "build_receipt", lambda *_a, **_kw: {
        "service": {"bundle": "/release/bundle"}})
    result = relay.repair_release(args, RELEASE)
    assert result["repaired"] is True
    assert seen["code"]["adapter_source"] == "a" * 40
    assert seen["code"]["adapter_source"] != args.adapter_source


def test_repair_release_accepts_a_dirty_exporter(monkeypatch):
    args = service_args()
    monkeypatch.setattr(relay, "thor_layout_preflight", lambda *_args: None)
    monkeypatch.setattr(relay, "probe_checkpoint", lambda *_args: {
        "bytes": 2048, "model_config": "configs/revo2.yaml"})
    monkeypatch.setattr(relay, "probe_bundle", lambda *_args: dirty_bundle_report())
    monkeypatch.setattr(relay, "upload_bundle", lambda *_args, **_kwargs: {})
    monkeypatch.setattr(relay, "open_ssh_credentials", lambda *_args: {})
    monkeypatch.setattr(relay, "run_shipped_program", lambda *_args, **_kwargs: {
        "verified": 11, "fetched": 1, "files": 11, "seconds": 0.1})
    monkeypatch.setattr(relay, "run_driver", lambda *_args, **_kwargs: dirty_bundle_report())
    monkeypatch.setattr(relay, "probe_selection", lambda *_args: selection_report())
    monkeypatch.setattr(relay, "build_receipt", lambda *_args, **_kwargs: {
        "service": {"bundle": "/release/bundle"}})

    result = relay.repair_release(args, RELEASE)

    assert result["repaired"] is True
    assert result["bundle"]["adapter_dirty"] is True
    assert result["repair"]["fetched"] == 1


# --------------------------------------------------------------------- arguments

def make_source(tmp_path):
    root = tmp_path / "mondo_wla"
    (root / "src" / "md_wla").mkdir(parents=True)
    (root / "configs" / "model").mkdir(parents=True)
    (root / "src" / "md_wla" / "__init__.py").write_text("VERSION = 1\n")
    (root / "configs" / "model" / "qwen35_4b.yaml").write_text("blocks: 16\n")
    (root / "README.md").write_text("not part of the synced trees\n")
    return root


def test_tree_manifest_covers_only_the_synced_trees(tmp_path):
    manifest = relay.tree_manifest(make_source(tmp_path))
    assert set(manifest) == {"src/md_wla/__init__.py", "configs/model/qwen35_4b.yaml"}
    assert manifest["src/md_wla/__init__.py"] == hashlib.sha256(b"VERSION = 1\n").hexdigest()


def test_tree_manifest_refuses_a_missing_tree(tmp_path):
    root = make_source(tmp_path)
    (root / "configs").rename(tmp_path / "elsewhere")
    with pytest.raises(relay.RelayError):
        relay.tree_manifest(root)


def test_sync_training_source_rejects_remote_manifest_difference(monkeypatch, tmp_path):
    source = make_source(tmp_path)
    args = service_args(local_training_repo=str(source))
    monkeypatch.setattr(relay, "stream_trees", lambda *_a: None)
    monkeypatch.setattr(relay, "run_driver", lambda *_a, **_kw: {
        "files": {"src/md_wla/__init__.py": "0" * 64}})
    with pytest.raises(relay.RelayError, match="differ"):
        relay.sync_training_source(args)


def test_tree_differences_names_missing_extra_and_changed_files():
    local = {"src/a.py": "1" * 64, "src/b.py": "2" * 64}
    remote = {"src/a.py": "1" * 64, "src/b.py": "3" * 64, "src/c.py": "4" * 64}
    differences = relay.tree_differences(local, remote)
    assert differences == {"missing": [], "extra": ["src/c.py"], "differing": ["src/b.py"]}
    assert relay.tree_differences(local, local) == {
        "missing": [], "extra": [], "differing": []}


def test_export_tool_layout_matches_the_wrapper_import_contract():
    targets = relay.export_tool_targets("/root/md_wla_relay/release-x")
    assert targets["tool"] == (
        "/root/md_wla_relay/release-x/tool/src/md_wla_deploy_kit/"
        "export_thor_revo2_bundle.py")
    # The wrapper resolves its companion as Path(__file__).parents[2] / 'scripts'.
    assert targets["compat"] == "/root/md_wla_relay/release-x/tool/scripts/md_wla_revo2_compat.py"
    assert relay.EXPORT_TOOL.is_file()
    assert relay.EXPORT_TOOL_COMPANION.is_file()


def test_work_directory_follows_the_release_name():
    args = relay.parse_arguments(["--checkpoint", "/c/checkpoints/step-540",
                                  "--thor-root", ROOT,
                                  "--backbone-config", "/configs/qwen/config.json"])
    assert relay.work_dir_for(args) == "/root/md_wla_relay/md_wla-revo2-c-step540"


def test_success_banner_names_the_release_and_points_at_the_next_step():
    banner = relay.success_summary({
        "ok": True, "release": RELEASE,
        "selection": {"bundle_id": "d43f4a41"},
        "service": {"bundle": "/releases/x/bundle"},
        "receipt": {"evidence": "/evidence/relay-1"}})
    first = banner.splitlines()[0]
    assert "done" in first and first.startswith("*") and first.endswith("*")
    assert RELEASE in banner
    assert "d43f4a41" in banner
    assert "start the model process" in banner
    assert "/evidence/relay-1" in banner


def test_success_banner_stays_quiet_about_a_service_it_did_not_touch():
    banner = relay.success_summary({"ok": True, "release": RELEASE,
                                    "selection": {"bundle_id": "x"}, "receipt": None})
    assert "restarted" not in banner and "activated" not in banner


def test_arguments_require_absolute_paths():
    with pytest.raises(SystemExit):
        relay.parse_arguments(["--checkpoint", "/c/checkpoints/step-1", "--thor-root", "relative"])
    with pytest.raises(SystemExit):
        relay.parse_arguments(["--checkpoint", "relative", "--thor-root", ROOT])
    with pytest.raises(SystemExit):
        relay.parse_arguments(["--thor-root", ROOT])
    with pytest.raises(SystemExit):
        relay.parse_arguments(["--checkpoint", "/c/checkpoints/step-1", "--thor-root", ROOT,
                               "--adapter-source", "not-a-revision"])
    with pytest.raises(SystemExit):
        relay.parse_arguments(["--checkpoint", "/c/checkpoints/step-1", "--thor-root", ROOT,
                               "--allow-dirty-training-source", "not-a-hash"])


@pytest.mark.parametrize("mode", [[], ["--verify-only"], ["--repair-release"]])
def test_backbone_config_defaults_to_fixed_export_config(mode):
    args = relay.parse_arguments(["--checkpoint", "/c/checkpoints/step-540",
                                  "--thor-root", ROOT, *mode])
    assert args.backbone_config == (
        "/data/nas_ray/home/sia.luo/mondo_wla/configs/deploy/export_model/config.json")


def test_backbone_config_explicit_override():
    args = relay.parse_arguments(["--checkpoint", "/c/checkpoints/step-540",
                                  "--thor-root", ROOT,
                                  "--backbone-config", "/other/config.json"])
    assert args.backbone_config == "/other/config.json"


def test_source_manifest_includes_export_config_and_hidden_receipt(tmp_path):
    (tmp_path / "src").mkdir()
    config = tmp_path / "configs/deploy/export_model/config.json"
    receipt = config.parent / ".cache/huggingface/trees/revision.json"
    receipt.parent.mkdir(parents=True)
    config.write_text('{}')
    receipt.write_text('{}')
    manifest = relay.tree_manifest(tmp_path)
    assert config.relative_to(tmp_path).as_posix() in manifest
    assert receipt.relative_to(tmp_path).as_posix() in manifest


def test_explicit_cache_is_absolute_and_only_for_deploy():
    args = relay.parse_arguments(["--checkpoint", "/c/checkpoints/step-540",
                                 "--thor-root", ROOT, "--cached-bundle", "/old/bundle"])
    assert args.cached_bundle == "/old/bundle"
    with pytest.raises(SystemExit):
        relay.parse_arguments(["--checkpoint", "/c/checkpoints/step-540",
                               "--thor-root", ROOT, "--cached-bundle", "relative"])
    with pytest.raises(SystemExit):
        relay.parse_arguments(["--checkpoint", "/c/checkpoints/step-540",
                               "--thor-root", ROOT, "--cached-bundle", "/old/bundle",
                               "--repair-release"])
    repair = relay.parse_arguments(["--checkpoint", "/c/checkpoints/step-540",
                                    "--thor-root", ROOT, "--repair-release",
                                    "--repair-source", "/old/migrated-v2"])
    assert repair.repair_source == "/old/migrated-v2"


def test_cleanup_target_remains_release_work_dir_for_explicit_cache(monkeypatch):
    args = service_args(cached_bundle="/shared/old-release/bundle")
    seen = {}
    monkeypatch.setattr(relay, "run_driver", lambda *_a, **kw: seen.update(kw["request"]) or {})
    relay.remove_work_dir(args, "/root/md_wla_relay/new-release")
    assert seen["path"] == "/root/md_wla_relay/new-release"
    assert seen["path"] != args.cached_bundle


def test_source_sync_flags_are_opt_in_and_mutually_exclusive():
    base = ["--checkpoint", "/c/checkpoints/step-540", "--thor-root", ROOT]
    assert relay.parse_arguments(base).sync_source is False
    assert relay.parse_arguments(base + ["--sync-source"]).sync_source is True
    assert relay.parse_arguments(base + ["--no-sync-source"]).sync_source is False
    with pytest.raises(SystemExit):
        relay.parse_arguments(base + ["--sync-source", "--no-sync-source"])


def test_bundle_code_preserves_metadata_without_identity_gate():
    report = dirty_bundle_report()
    assert relay.bundle_code(report) == {
        "commit": "a" * 40, "adapter_source": "a" * 40, "dirty": True}


def test_bundle_code_does_not_add_a_missing_source_metadata_gate():
    report = {"schema": "g1.revo2.bundle.v2", "adapter_dirty": False}
    assert relay.bundle_code(report) == {
        "commit": None, "adapter_source": None, "dirty": False}


def run_embedded(python, source, request, env=None):
    completed = subprocess.run(
        [str(python), "-I", "-B", "-c", relay.BOOTSTRAP,
         base64.b64encode(source.encode()).decode()],
        input=json.dumps(request), text=True, capture_output=True, env=env)
    report = json.loads(completed.stdout)
    return completed, report


def test_export_driver_runs_exact_command_recorded_by_uploader(tmp_path):
    wrapper = tmp_path / "fake-exporter"
    recorded = tmp_path / "argv.json"
    wrapper.write_text(
        "#!%s\nimport json, pathlib, sys\n"
        "pathlib.Path(%r).write_text(json.dumps(sys.argv))\n"
        % (sys.executable, str(recorded)))
    wrapper.chmod(0o755)
    args = service_args(export_python=str(wrapper), adapter_source="f" * 40)
    code = {"commit": None, "adapter_source": "a" * 40, "dirty": True,
            "source_identity_checked": False, "source_metadata": "snapshot.json"}
    work_dir = str(tmp_path / "work")
    bundle_dir = str(tmp_path / "bundle-output")
    arguments = relay.export_arguments(args, work_dir, bundle_dir, "/model.yaml", code)
    request = {"python": str(wrapper), "python_path": "/training/src",
               "arguments": arguments, "output": bundle_dir}

    completed, export_report = run_embedded(sys.executable, relay.EXPORT_DRIVER, request)
    assert completed.returncode == 0 and export_report["ok"] is True
    assert json.loads(recorded.read_text()) == [str(wrapper), *arguments]

    bundle, manifest = make_bundle(tmp_path / "upload")
    upload = upload_request(bundle)
    upload.update(code=code, export_command=[str(wrapper), *arguments])
    _parsed, records = uploader.bundle_files(bundle)
    relay_manifest = uploader.build_manifest(upload, manifest, records)
    assert export_report["command"] == relay_manifest["export_command"]
    assert "a" * 40 in export_report["command"]
    assert "f" * 40 not in export_report["command"]
    assert "snapshot.json" not in export_report["command"]


def make_thor_layout(tmp_path):
    root = tmp_path / "Thor root's checkout"
    (root / "releases").mkdir(parents=True)
    for relative in relay.THOR_ENTRYPOINTS.values():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("# entrypoint\n")
    subprocess.run([sys.executable, "-m", "venv", root / ".venv-md_wla-thor"], check=True)
    return root


def install_fake_runtime(root, *, callable_selector=True):
    prefix = root / ".venv-md_wla-thor"
    version = "python%d.%d" % sys.version_info[:2]
    site_packages = prefix / "lib" / version / "site-packages"
    source = root / "src"
    (source / "md_wla_common").mkdir(parents=True)
    (source / "md_wla_thor/wla").mkdir(parents=True)
    for package in (source / "md_wla_common", source / "md_wla_thor", source / "md_wla_thor/wla"):
        (package / "__init__.py").write_text("")
    (source / "md_wla_common/md_wla_site.py").write_text(
        "from pathlib import Path\nSOURCE_ROOT=Path(%r)\n" % str(root))
    value = "lambda path: None" if callable_selector else "None"
    (source / "md_wla_thor/wla/wla_model_selection.py").write_text(
        "load_selection = %s\n" % value)
    (site_packages / "thor-root.pth").write_text(str(source) + "\n")
    return prefix / "bin/python"


def test_layout_driver_accepts_complete_layout_and_rejects_missing_or_nonexecutable(tmp_path):
    root = make_thor_layout(tmp_path)
    request = {"root": str(root), "python": relay.THOR_PYTHON,
               "entrypoints": relay.THOR_ENTRYPOINTS}
    completed, report = run_embedded(sys.executable, relay.THOR_LAYOUT_DRIVER, request)
    assert completed.returncode == 0 and report["ok"] is True
    (root / relay.THOR_ENTRYPOINTS["service"]).unlink()
    completed, report = run_embedded(sys.executable, relay.THOR_LAYOUT_DRIVER, request)
    assert completed.returncode != 0 and "service=" in report["error"]
    (root / relay.THOR_ENTRYPOINTS["service"]).write_text("# restored\n")
    python = root / relay.THOR_PYTHON
    original = python.resolve()
    python.unlink()
    python.write_text("not executable\n")
    python.chmod(0o644)
    completed, report = run_embedded(sys.executable, relay.THOR_LAYOUT_DRIVER, request)
    assert completed.returncode != 0 and "python-not-executable" in report["error"]
    assert os.access(original, os.X_OK)


@pytest.mark.parametrize("failure", ["missing-package", "outside-origin", "not-callable"])
def test_runtime_driver_rejects_invalid_package_runtime(tmp_path, failure):
    root = make_thor_layout(tmp_path)
    python = root / relay.THOR_PYTHON
    if failure != "missing-package":
        python = install_fake_runtime(root, callable_selector=failure != "not-callable")
    environment = dict(os.environ, MD_WLA_SOURCE_ROOT=str(root), MD_WLA_ROOT=str(root))
    if failure == "outside-origin":
        outside = tmp_path / "outside"
        shutil.copytree(root / "src", outside)
        shutil.rmtree(root / "src")
        site_packages = root / ".venv-md_wla-thor/lib" / (
            "python%d.%d" % sys.version_info[:2]) / "site-packages"
        (site_packages / "thor-root.pth").write_text(str(outside) + "\n")
    request = {"root": str(root), "python": str(python), "venv": ".venv-md_wla-thor"}
    completed, report = run_embedded(python, relay.THOR_RUNTIME_DRIVER, request, environment)
    assert completed.returncode != 0 and report["ok"] is False


def test_runtime_driver_accepts_venv_with_system_link_and_reports_runtime(tmp_path):
    root = make_thor_layout(tmp_path)
    python = install_fake_runtime(root)
    environment = dict(os.environ, MD_WLA_SOURCE_ROOT=str(root), MD_WLA_ROOT=str(root))
    request = {"root": str(root), "python": str(python), "venv": ".venv-md_wla-thor"}
    completed, report = run_embedded(python, relay.THOR_RUNTIME_DRIVER, request, environment)
    assert completed.returncode == 0 and report["ok"] is True
    assert Path(report["prefix"]) == (root / ".venv-md_wla-thor").resolve()
    assert Path(report["python"]) == Path(sys.executable).resolve()
    assert Path(report["origins"]["selector"]).is_relative_to(root)


def test_runtime_preflight_runs_both_embedded_drivers(monkeypatch, tmp_path):
    root = make_thor_layout(tmp_path)
    install_fake_runtime(root)
    args = service_args(thor_root=str(root))
    environment = dict(os.environ, MD_WLA_SOURCE_ROOT=str(root), MD_WLA_ROOT=str(root))

    def local_driver(stage, host, python, source, **kwargs):
        completed, report = run_embedded(python, source, kwargs["request"], environment)
        if completed.returncode or report.get("ok") is not True:
            raise relay.RelayError(stage, report.get("error", "driver failed"))
        return report

    monkeypatch.setattr(relay, "run_driver", local_driver)
    report = relay.thor_layout_preflight(args)
    assert report["layout"]["root"] == str(root)
    assert report["runtime"]["prefix"] == str(root / ".venv-md_wla-thor")


def test_runtime_preflight_binds_root_and_reports_origins(monkeypatch):
    calls = []
    def fake(stage, host, python, source, **kwargs):
        calls.append((stage, python, kwargs))
        if stage == "thor-layout":
            return {"ok": True}
        return {"ok": True, "python": "/usr/bin/python3.10",
                "origins": {"selector": ROOT + "/src/md_wla_thor/wla/wla_model_selection.py"}}
    monkeypatch.setattr(relay, "run_driver", fake)
    report = relay.thor_layout_preflight(service_args())
    assert report["runtime"]["origins"]["selector"].startswith(ROOT)
    runtime = calls[1]
    assert runtime[1] == ROOT + "/.venv-md_wla-thor/bin/python"
    assert f"MD_WLA_SOURCE_ROOT={ROOT}" in runtime[2]["environment"]
    assert f"MD_WLA_ROOT={ROOT}" in runtime[2]["environment"]
    assert calls[0][2]["request"]["entrypoints"] == relay.THOR_ENTRYPOINTS


@pytest.mark.parametrize("mode", [[], ["--verify-only"], ["--repair-release"]])
def test_layout_preflight_failure_prevents_all_mutating_stages(monkeypatch, mode):
    args = relay.parse_arguments(["--checkpoint", "/c/checkpoints/step-540",
                                  "--thor-root", ROOT, *mode])
    monkeypatch.setattr(relay, "thor_layout_preflight",
                        lambda *_a: (_ for _ in ()).throw(relay.RelayError("thor-layout", "missing")))
    forbidden = ("ship_export_tool", "sync_training_source", "upload_bundle",
                 "open_ssh_credentials", "pull_release", "build_receipt")
    for name in forbidden:
        monkeypatch.setattr(relay, name,
                            lambda *_a, _name=name, **_kw: pytest.fail(_name + " called"))
    with pytest.raises(relay.RelayError, match="missing"):
        relay.deploy(args)


def test_probe_selection_uses_package_import_and_explicit_root(monkeypatch):
    seen = {}
    monkeypatch.setattr(relay, "run_driver",
                        lambda *a, **kw: seen.update({"source": a[3], **kw}) or {"ok": True})
    relay.probe_selection(service_args(), RELEASE)
    assert "from md_wla_thor.wla.wla_model_selection import load_selection" in seen["source"]
    assert "sys.path.insert" not in seen["source"]
    assert "tools" not in seen["request"]
    assert f"MD_WLA_SOURCE_ROOT={ROOT}" in seen["environment"]


def test_cached_upload_preserves_identity_without_fake_export_command(monkeypatch):
    args = service_args()
    seen = {}
    monkeypatch.setattr(relay, "run_shipped_program",
                        lambda *a, **kw: seen.update(kw.get("request", a[4])) or {})
    code = {"commit": "c" * 40, "adapter_source": "c" * 40, "dirty": True}
    relay.upload_bundle(args, "/work", RELEASE, "/cached/bundle", "/model.yaml",
                        code, {"revisions": None})
    assert seen["code"] == code
    assert seen["export_command"] is None


def test_dry_run_no_sync_does_not_query_local_or_remote(monkeypatch, capsys):
    monkeypatch.setattr(relay.subprocess, "run", lambda *_a, **_kw: pytest.fail("subprocess queried"))
    monkeypatch.setattr(relay, "ssh_run", lambda *_a, **_kw: pytest.fail("remote queried"))
    assert relay.main(["--checkpoint", "/c/checkpoints/step-540",
                       "--thor-root", ROOT, "--dry-run"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["adapter_source"] is None
    assert report["source_dirty"] is None
    assert report["sync_source"] is False


def test_arguments_default_to_the_documented_hosts_and_bucket():
    args = relay.parse_arguments(["--checkpoint", "/c/checkpoints/step-540",
                                  "--thor-root", ROOT,
                                  "--backbone-config", "/configs/qwen/config.json"])
    assert args.thor_host == "mondo-thor"
    assert args.h100_host == "mondo-aliyun-h100"
    assert args.bucket == "md-ai-kit-train-sh"
    assert args.prefix == "models/thor_relay"
    assert args.sync_source is False
    assert args.stage_only is False
    assert args.allow_dirty_exporter is False
    assert args.allow_dirty_training_source is None


# ----------------------------------------------------------------- thor puller

@pytest.mark.parametrize("name", ["/absolute", "../escape", "a/../b", "a//b", "a\\b", ""])
def test_puller_refuses_unsafe_manifest_paths(name):
    with pytest.raises(ValueError):
        puller.safe_relative_path(name)


def test_puller_accepts_nested_manifest_paths():
    assert puller.safe_relative_path("processor/tokenizer.json") == Path("processor/tokenizer.json")


def test_puller_signs_the_documented_v1_canonical_string():
    assert puller.canonical_string("GET", "bucket", "key/name", "Thu, 01 Jan 2026 00:00:00 GMT") == (
        "GET\n\n\nThu, 01 Jan 2026 00:00:00 GMT\n/bucket/key/name")


def test_puller_authorization_header_matches_the_canonical_string():
    credentials = {"access_key_id": "id", "access_key_secret": "secret"}
    headers = puller.sign_headers(credentials, "GET", "bucket", "k")
    expected = base64.b64encode(
        puller.hmac.new(b"secret",
                        puller.canonical_string("GET", "bucket", "k", headers["Date"]).encode(),
                        hashlib.sha1).digest()).decode()
    assert headers["Authorization"] == "OSS id:" + expected


def test_puller_endpoint_parsing_rejects_a_bare_host():
    with pytest.raises(ValueError):
        puller.endpoint_parts("oss-cn-shanghai.aliyuncs.com")
    assert puller.endpoint_parts("https://oss-cn-shanghai.aliyuncs.com")[2] == 443


def make_root(tmp_path):
    root = tmp_path / "g1_brainco"
    (root / "releases").mkdir(parents=True)
    return root


def preflight_request(root, expected_bytes=1024):
    return {"mode": "preflight", "root": str(root), "release": RELEASE,
            "expected_bytes": expected_bytes}


def test_puller_preflight_accepts_a_free_target(tmp_path):
    context = puller.validate_request(preflight_request(make_root(tmp_path)))
    report = puller.preflight(context)
    assert report["ok"] is True
    assert report["required_bytes"] > 1024


def test_puller_preflight_refuses_when_space_is_short(tmp_path):
    context = puller.validate_request(preflight_request(make_root(tmp_path), 10 ** 15))
    report = puller.preflight(context)
    assert report["ok"] is False
    assert "insufficient free space" in report["refusal"]


def test_puller_preflight_never_overwrites_an_existing_release(tmp_path):
    root = make_root(tmp_path)
    (root / "releases" / RELEASE).mkdir()
    context = puller.validate_request(preflight_request(root))
    with pytest.raises(ValueError):
        puller.preflight(context)


def test_puller_requires_credentials_and_storage_for_a_pull(tmp_path):
    request = preflight_request(make_root(tmp_path))
    request["mode"] = "pull"
    with pytest.raises(ValueError):
        puller.validate_request(request)
    request.update(credentials={"access_key_id": "id", "access_key_secret": "secret"},
                   bucket="bucket", endpoint="https://oss.example.com", prefix="p")
    assert puller.validate_request(request)["prefix"] == "p"


def test_puller_accepts_a_repair_request_for_an_existing_release(tmp_path):
    root = make_root(tmp_path)
    (root / "releases" / RELEASE).mkdir()
    request = preflight_request(root)
    request.update(mode="repair",
                   credentials={"access_key_id": "id", "access_key_secret": "secret"},
                   bucket="bucket", endpoint="https://oss.example.com", prefix="p")
    context = puller.validate_request(request)
    assert context["mode"] == "repair"
    with pytest.raises(ValueError):
        puller.repair({"target": root / "releases" / "absent", "release": RELEASE})


def test_puller_rejects_a_non_integer_size(tmp_path):
    request = preflight_request(make_root(tmp_path))
    request["expected_bytes"] = "1024"
    with pytest.raises(ValueError):
        puller.validate_request(request)


# ------------------------------------------------------------------- h100 uploader

def make_bundle(tmp_path):
    bundle = tmp_path / "bundle"
    (bundle / "processor").mkdir(parents=True)
    files = {"normalization.json": b'{"statistics_hash": "abc"}',
             "processor/tokenizer.json": b'{"token": 1}'}
    for name, payload in files.items():
        (bundle / name).write_bytes(payload)
    manifest = {"schema": "g1.revo2.bundle.v1", "adapter_source": "a" * 40,
                "adapter_dirty": False, "training_source": "b" * 40,
                "files": {name: {"bytes": len(payload),
                                 "sha256": hashlib.sha256(payload).hexdigest()}
                          for name, payload in files.items()}}
    (bundle / "bundle.json").write_text(json.dumps(manifest))
    return bundle, manifest


def upload_request(bundle_dir):
    return {"bundle_dir": str(bundle_dir), "release": RELEASE, "bucket": "bucket",
            "endpoint": "https://oss-cn-shanghai-internal.aliyuncs.com",
            "prefix": "models/thor_relay", "auth_file": "/auth.json",
            "checkpoint": "/c/checkpoints/step-540",
            "model_config": "/t/configs/model/qwen35_4b.yaml",
            "code": {"commit": "d" * 40, "dirty": False},
            "export_command": ["python", "-m", "md_wla.cli.export_revo2_bundle"],
            "training_revisions": {"source": "b" * 40}}


def test_uploader_reads_the_bundle_checksum_manifest(tmp_path):
    bundle, manifest = make_bundle(tmp_path)
    parsed, records = uploader.bundle_files(bundle)
    assert parsed["schema"] == manifest["schema"]
    # bundle.json lists the other files but not itself, and every consumer needs
    # it, so the relay must carry it as well.
    assert set(records) == {"normalization.json", "processor/tokenizer.json", "bundle.json"}
    assert records["normalization.json"]["bytes"] == len(b'{"statistics_hash": "abc"}')
    assert records["bundle.json"]["bytes"] == (bundle / "bundle.json").stat().st_size
    assert records["bundle.json"]["sha256"] == hashlib.sha256(
        (bundle / "bundle.json").read_bytes()).hexdigest()


def test_uploader_refuses_a_bundle_directory_that_disagrees_with_bundle_json(tmp_path):
    bundle, _manifest = make_bundle(tmp_path)
    (bundle / "extra.bin").write_bytes(b"unlisted")
    with pytest.raises(ValueError):
        uploader.bundle_files(bundle)


def test_uploader_manifest_carries_the_storage_layout_and_checksums(tmp_path):
    bundle, _manifest = make_bundle(tmp_path)
    parsed, records = uploader.bundle_files(bundle)
    manifest = uploader.build_manifest(upload_request(bundle), parsed, records)
    assert manifest["schema"] == "wla.deploy.relay_manifest.v1"
    assert manifest["release"] == RELEASE
    assert manifest["storage"]["bucket"] == "bucket"
    assert [entry["path"] for entry in manifest["files"]] == [
        "bundle.json", "normalization.json", "processor/tokenizer.json"]
    assert all(len(entry["sha256"]) == 64 for entry in manifest["files"])


def test_uploader_object_keys_match_the_layout_the_puller_expects():
    assert uploader.object_key("models/thor_relay", RELEASE, "processor/tokenizer.json") == (
        f"models/thor_relay/{RELEASE}/bundle/processor/tokenizer.json")
    assert uploader.manifest_key("models/thor_relay", RELEASE) == (
        f"models/thor_relay/{RELEASE}/relay-manifest.json")


def test_uploader_credential_loader_never_echoes_secrets(tmp_path):
    auth = tmp_path / "auth.json"
    auth.write_text(json.dumps({"access_key_id": "id", "access_key_secret": "secret"}))
    assert uploader.load_auth(auth) == {"access_key_id": "id", "access_key_secret": "secret"}
    auth.write_text(json.dumps({"access_key_id": "id"}))
    with pytest.raises(ValueError):
        uploader.load_auth(auth)


def test_uploader_hashes_local_files_with_the_manifest_algorithm(tmp_path):
    bundle, manifest = make_bundle(tmp_path)
    observed = uploader.file_sha256(bundle / "normalization.json")
    assert observed == manifest["files"]["normalization.json"]["sha256"]
    assert uploader.file_sha256(bundle / "normalization.json") == hashlib.sha256(
        (bundle / "normalization.json").read_bytes()).hexdigest()
