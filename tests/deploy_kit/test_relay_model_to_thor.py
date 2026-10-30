"""Local-only checks for the OSS model relay.

Nothing here contacts a host or an OSS bucket: the signing, path, unit-file and
space rules are exercised in-process against throwaway directories, so every
refusal path is covered without SSH or credentials.
"""
import base64
import hashlib
import importlib.util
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

TEMPLATE = (KIT.parents[1] / "deploy" / "md_wla-thor.service").read_text()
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


# ----------------------------------------------------------------------- unit file

def test_unit_template_parses_into_one_bundle_and_one_model_path():
    paths = relay.unit_paths(TEMPLATE)
    # The template names whichever model is current, so assert the shape only.
    assert "/releases/" in paths["bundle"] and paths["bundle"].endswith("/bundle")
    assert "/releases/" in paths["model_path"] and paths["model_path"].endswith("/backbone")
    assert set(paths) == {"bundle", "model_path", "episodes", "dirty_source"}


def test_unit_template_without_both_flags_is_refused():
    with pytest.raises(relay.RelayError):
        relay.unit_paths(TEMPLATE.replace("--model-path", "--other-path"))


def test_render_unit_rewrites_only_the_model_paths():
    rendered = relay.render_unit(TEMPLATE, f"{ROOT}/releases/{RELEASE}/bundle",
                                 f"{ROOT}/releases/shared/backbone",
                                 relay.unit_paths(TEMPLATE)["episodes"],
                                 relay.unit_paths(TEMPLATE)["dirty_source"])
    paths = relay.unit_paths(rendered)
    assert paths["bundle"] == f"{ROOT}/releases/{RELEASE}/bundle"
    assert paths["model_path"] == f"{ROOT}/releases/shared/backbone"
    assert relay.unit_paths(rendered)["episodes"] == relay.unit_paths(TEMPLATE)["episodes"]
    assert "MD_WLA_CANONICAL_BODY_DIAGNOSTICS=1" in rendered


def test_render_unit_can_install_a_new_episode_waiver():
    waiver = "f" * 64
    rendered = relay.render_unit(TEMPLATE, "/b", "/m", waiver,
                                 relay.unit_paths(TEMPLATE)["dirty_source"])
    assert f"MD_WLA_ALLOW_MISSING_REVO2_EPISODES={waiver}" in rendered


def test_render_unit_keeps_an_approval_line_it_was_not_given():
    # Approvals are identity-scoped: a value naming another checkpoint is inert,
    # and the template documents why it stays.
    rendered = relay.render_unit(TEMPLATE, "/b", "/m")
    assert "MD_WLA_ALLOW_MISSING_REVO2_EPISODES" in rendered
    assert "MD_WLA_ALLOW_DIRTY_REVO2_SOURCE" in rendered
    assert "MD_WLA_CANONICAL_BODY_DIAGNOSTICS=1" in rendered


def test_render_unit_sets_the_dirty_source_approval():
    identity = "d" * 64
    rendered = relay.render_unit(TEMPLATE, "/b", "/m", None, identity)
    assert f"MD_WLA_ALLOW_DIRTY_REVO2_SOURCE={identity}" in rendered


def test_render_unit_refuses_a_waiver_the_template_cannot_carry():
    stripped = "\n".join(line for line in TEMPLATE.splitlines()
                         if "MD_WLA_ALLOW_MISSING_REVO2_EPISODES" not in line) + "\n"
    with pytest.raises(relay.RelayError):
        relay.render_unit(stripped, "/b", "/m", "a" * 64)


def test_installed_unit_that_only_differs_in_paths_is_not_drift():
    installed = relay.render_unit(TEMPLATE, f"{ROOT}/releases/other/bundle",
                                  f"{ROOT}/releases/shared/backbone")
    assert relay.unit_drift(installed, TEMPLATE) is None


def test_installed_unit_without_the_new_approval_line_is_not_drift():
    # The host still runs the previous model, whose unit carries no dirty-source
    # line; adopting the template must not look like an operator edit.
    installed = relay.render_unit(TEMPLATE, f"{ROOT}/releases/old/bundle",
                                  f"{ROOT}/releases/old/backbone", None, None)
    assert relay.unit_drift(installed, TEMPLATE) is None


def test_template_comments_are_not_drift():
    # A unit installed before the template gained its explanatory comments is not
    # an operator edit: only directives count.
    installed = "\n".join(
        line for line in TEMPLATE.splitlines()
        if not line.strip().startswith("#")
        and "MD_WLA_ALLOW_DIRTY_REVO2_SOURCE" not in line) + "\n"
    assert relay.unit_drift(installed, TEMPLATE) is None


def test_a_real_extra_directive_is_still_drift():
    installed = TEMPLATE.replace("KillMode=mixed", "KillMode=mixed\nLimitNOFILE=65535")
    assert relay.unit_drift(installed, TEMPLATE) is not None


def test_installed_unit_with_an_extra_setting_is_drift():
    installed = TEMPLATE.replace("TimeoutStopSec=60", "TimeoutStopSec=90")
    assert relay.unit_drift(installed, TEMPLATE) is not None


def test_unit_without_both_flags_is_reported_as_drift():
    assert relay.unit_drift("[Service]\nExecStart=/bin/true\n", TEMPLATE) is not None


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


def test_servable_bundle_check_passes_a_clean_export():
    assert relay.require_servable_bundle({"adapter_dirty": False}, "/b") is None
    assert relay.require_servable_bundle({}, "/b") is None


def test_servable_bundle_check_stops_a_dirty_export_before_the_upload():
    with pytest.raises(relay.RelayError) as raised:
        relay.require_servable_bundle({"adapter_dirty": True}, "/work/bundle")
    assert "adapter_dirty" in str(raised.value)
    assert "/work/bundle" in str(raised.value)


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
                                  "--thor-root", ROOT])
    assert relay.work_dir_for(args) == "/root/md_wla_relay/md_wla-revo2-c-step540"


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


def test_arguments_default_to_the_documented_hosts_and_bucket():
    args = relay.parse_arguments(["--checkpoint", "/c/checkpoints/step-540",
                                  "--thor-root", ROOT])
    assert args.thor_host == "mondo-thor"
    assert args.h100_host == "mondo-aliyun-h100"
    assert args.bucket == "md-ai-kit-train-sh"
    assert args.prefix == "models/thor_relay"
    assert args.sync_source is True
    assert args.stage_only is False
    assert args.allow_dirty_exporter is False
    assert args.allow_dirty_training_source is None


def test_rollback_requires_both_paths():
    with pytest.raises(relay.RelayError):
        relay.rollback(relay.parse_arguments(["--thor-root", ROOT, "--rollback"]))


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
