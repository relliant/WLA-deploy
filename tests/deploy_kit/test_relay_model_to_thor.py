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
from pathlib import Path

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
ROOT = "/home/nvidia/lsy/md_wla_depoly/g1_brainco"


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
    assert "tools/launch_thor_model_service.py" in start
    assert f"--bundle {ROOT}/releases/{RELEASE}/bundle" in start
    assert "--model-path" not in start
    assert commands["construction_mode"] == "bundle"
    assert "model_path" not in commands
    assert commands["foreground"] is True
    assert "not started on boot" in commands["note"]


def test_start_command_never_mentions_systemd():
    commands = relay.service_commands(service_args(), RELEASE)
    for value in commands.values():
        assert "systemctl" not in str(value)


def test_start_command_carries_the_episode_waiver_as_an_environment_prefix():
    waiver = "a" * 64
    commands = relay.service_commands(service_args(), RELEASE, waiver)
    assert commands["start"].startswith(f"cd {ROOT} && MD_WLA_ALLOW_MISSING_REVO2_EPISODES={waiver}")


def test_start_command_carries_the_dirty_source_approval():
    identity = "b" * 64
    commands = relay.service_commands(
        service_args(allow_dirty_training_source=identity), RELEASE)
    assert f"MD_WLA_ALLOW_DIRTY_REVO2_SOURCE={identity}" in commands["start"]


def test_stop_command_is_bound_to_the_same_bundle():
    commands = relay.service_commands(service_args(), RELEASE)
    stop = commands["stop"]
    assert "tools/md_wla_thor_ops.py stop" in stop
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


def test_bundle_estimate_stays_below_the_checkpoint():
    assert relay.estimate_bundle_bytes(24_700_000_000) < 24_700_000_000
    assert relay.estimate_bundle_bytes(24_700_000_000) > 20_000_000_000


def test_dirty_exporter_rejection_helper_and_calls_are_removed():
    source = inspect.getsource(relay)
    assert "require_servable_bundle" not in source


def dirty_bundle_report():
    return {"schema": "g1.revo2.bundle.v2", "files": 11, "bytes": 1024,
            "manifest_sha256": "f" * 64, "adapter_dirty": True,
            "normalization": {"train_source_episode_ids": ["e1"]}}


def selection_report():
    return {"selection": {"schema": "g1.revo2.bundle.v2", "bundle_id": "e" * 64}}


def test_deploy_reuses_a_dirty_exported_bundle(monkeypatch):
    args = service_args(keep_work=True, sync_source=False)
    monkeypatch.setattr(relay, "git_state", lambda _path: {"commit": "a" * 40, "dirty": True})
    monkeypatch.setattr(relay, "ship_export_tool", lambda *_args: None)
    monkeypatch.setattr(relay, "probe_checkpoint", lambda *_args: {
        "bytes": 2048, "model_config": "configs/revo2.yaml"})
    monkeypatch.setattr(relay, "thor_preflight", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(relay, "bundle_manifest_exists", lambda *_args: True)
    monkeypatch.setattr(relay, "probe_bundle", lambda *_args: dirty_bundle_report())
    monkeypatch.setattr(relay, "export_bundle", lambda *_args: pytest.fail("bundle re-exported"))
    monkeypatch.setattr(relay, "upload_bundle", lambda *_args: {})
    monkeypatch.setattr(relay, "open_ssh_credentials", lambda *_args: {})
    monkeypatch.setattr(relay, "pull_release", lambda *_args: {})
    monkeypatch.setattr(relay, "probe_selection", lambda *_args: selection_report())
    monkeypatch.setattr(relay, "build_receipt", lambda *_args, **_kwargs: {
        "service": {"bundle": "/release/bundle"}})

    result = relay.deploy(args)

    assert result["ok"] is True
    assert result["code"]["dirty"] is True
    assert result["bundle"]["adapter_dirty"] is True


def test_verify_existing_release_accepts_a_dirty_exporter(monkeypatch):
    args = service_args()
    monkeypatch.setattr(relay, "run_driver", lambda *_args, **_kwargs: dirty_bundle_report())
    monkeypatch.setattr(relay, "probe_selection", lambda *_args: selection_report())
    monkeypatch.setattr(relay, "build_receipt", lambda *_args, **_kwargs: {
        "service": {"bundle": "/release/bundle"}})

    result = relay.verify_existing_release(args, RELEASE)

    assert result["verify_only"] is True
    assert result["bundle"]["adapter_dirty"] is True


def test_repair_release_accepts_a_dirty_exporter(monkeypatch):
    args = service_args()
    monkeypatch.setattr(relay, "git_state", lambda _path: {"commit": "a" * 40, "dirty": True})
    monkeypatch.setattr(relay, "probe_checkpoint", lambda *_args: {
        "bytes": 2048, "model_config": "configs/revo2.yaml"})
    monkeypatch.setattr(relay, "probe_bundle", lambda *_args: dirty_bundle_report())
    monkeypatch.setattr(relay, "upload_bundle", lambda *_args: {})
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


def test_arguments_default_to_the_documented_hosts_and_bucket():
    args = relay.parse_arguments(["--checkpoint", "/c/checkpoints/step-540",
                                  "--thor-root", ROOT,
                                  "--backbone-config", "/configs/qwen/config.json"])
    assert args.thor_host == "mondo-thor"
    assert args.h100_host == "mondo-aliyun-h100"
    assert args.bucket == "md-ai-kit-train-sh"
    assert args.prefix == "models/thor_relay"
    assert args.sync_source is True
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
