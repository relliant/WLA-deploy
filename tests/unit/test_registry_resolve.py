"""CPU-only deployment contract tests using intentionally synthetic bundles.

No test can establish numerical parity, genuine training provenance, or serving
readiness. Failures in fail-closed assertions are implementation bugs, not xfails.
Only this file owns helpers; the shared fixtures remain unchanged.
"""
import builtins
import copy
from concurrent.futures import ThreadPoolExecutor
import hashlib
import importlib
import json
from pathlib import Path
import subprocess
import threading

import pytest

from md_wla_deploy import schemas
from md_wla_deploy.adapters.brainco import FLAGS, REQUIRED, inspect_bundle, validate_receipt
from md_wla_deploy.errors import Code, DeployError
from md_wla_deploy.io import atomic_json, digest, read_json, sha256
from md_wla_deploy.registry import Registry
from md_wla_deploy.resolve import resolve
from md_wla_deploy.verify import load_run, verify


def _refresh_manifest(bundle):
    """Rehash deliberate semantic changes so assertions reach adapter validation."""
    manifest = read_json(bundle / "bundle.json")
    manifest["files"] = {
        path.relative_to(bundle).as_posix(): {"bytes": path.stat().st_size, "sha256": sha256(path)}
        for path in bundle.rglob("*") if path.is_file() and path != bundle / "bundle.json"
    }
    atomic_json(bundle / "bundle.json", manifest)
    return manifest


def _edit_asset(bundle, filename, changes):
    asset = read_json(bundle / filename)
    asset.update(copy.deepcopy(changes))
    atomic_json(bundle / filename, asset)
    _refresh_manifest(bundle)
    return asset


def _resolve(deployment, tmp_path, name="run", checkpoint=None, **kwargs):
    registry, cp, runtime, site = deployment
    output = tmp_path / name
    snapshot = resolve(registry.root, checkpoint or cp["id"], runtime["id"], site["id"], output, **kwargs)
    return output, snapshot


def _rewrite_resolved(run, snapshot):
    """Reseal adversarial edits to exercise validation beyond the outer hash."""
    atomic_json(run / "resolved.json", snapshot)
    atomic_json(run / "seal.json", {"schema": "wla.deploy.seal.v1", "resolved_sha256": sha256(run / "resolved.json")})


def _parallel(count, callback):
    barrier = threading.Barrier(count)

    def execute(index):
        barrier.wait(timeout=10)
        return callback(index)

    with ThreadPoolExecutor(max_workers=count) as pool:
        return list(pool.map(execute, range(count)))


def test_three_models_share_one_resolution_and_verification_logic(deployment, bundle_factory, identity, tmp_path):
    registry, first, runtime, site = deployment
    checkpoints = [first]
    for name, job, step, source in (("brainco-job61877-step10000", 61877, 10000, "9" * 40),
                                    ("brainco-future-step20000", 70000, 20000, "a" * 40)):
        model_identity = copy.deepcopy(identity)
        model_identity["origin"].update(job=job, step=step)
        model_identity["predecessor"] = checkpoints[-1]["id"]
        bundle = bundle_factory(name, source=source)
        checkpoint = registry.register(bundle, name, model_identity)
        checkpoints.append(checkpoint)
        site["bundles"][checkpoint["bundle_id"]] = bundle.name
    atomic_json(registry.root / "configs/sites/cpu-test.json", site)
    assert [cp["id"] for cp in registry.list()] == sorted(cp["id"] for cp in checkpoints)
    assert len({cp["bundle_id"] for cp in checkpoints}) == 3
    for cp in checkpoints:
        run, snapshot = _resolve(deployment, tmp_path, f"run-{cp['id']}", checkpoint=cp["id"])
        assert snapshot["checkpoint"] == cp
        assert snapshot["runtime"] == runtime
        assert snapshot["site"] == site
        report = verify(run, scope="metadata", record=False)
        assert report["passed"] is True
        assert report["ready_for_serve"] is False
        assert report["source_provenance_verified"] is False
        lock = read_json(run / "source-lock.json")
        assert lock["assets"]["bundle"] == cp["bundle_id"]
        assert lock["assets"]["training_source"] == cp["training_source"]


def test_duplicate_checkpoint_id_is_immutable(deployment, bundle_factory, identity):
    registry, cp, _, _ = deployment
    before = (registry.root / "configs/checkpoints/test-a.json").read_bytes()
    with pytest.raises(DeployError, match="already exists"):
        registry.register(bundle_factory("other", source="9" * 40), cp["id"], identity)
    assert (registry.root / "configs/checkpoints/test-a.json").read_bytes() == before
    assert registry.get("checkpoints", cp["id"]) == cp


def test_concurrent_duplicate_registration_has_one_winner(bundle_factory, identity, tmp_path):
    registry, bundle = Registry(tmp_path / "registry"), bundle_factory()

    def register(_):
        try:
            return registry.register(bundle, "same-id", copy.deepcopy(identity))
        except DeployError:
            return None

    records = _parallel(8, register)
    winners = [record for record in records if record is not None]
    assert len(winners) == 1
    assert registry.list() == winners
    assert not list((registry.root / "configs/checkpoints").glob(".staging-*"))


@pytest.mark.parametrize("bad_id", ["../outside", "/absolute", "Uppercase", "a/b", "a\\b", "", "a" * 129])
def test_unsafe_identifiers_are_rejected(bad_id):
    with pytest.raises(DeployError):
        schemas.identifier(bad_id)


def test_missing_predecessor_is_not_silently_registered(bundle_factory, identity, tmp_path):
    identity["predecessor"] = "missing"
    registry = Registry(tmp_path / "registry")
    with pytest.raises(DeployError):
        registry.register(bundle_factory(), "child", identity)
    assert registry.list() == []


def test_alias_requires_explicit_opt_in_and_never_chains(deployment):
    registry, cp, _, _ = deployment
    registry.set_alias("stable", cp["id"])
    with pytest.raises(DeployError, match="allow-alias"):
        registry.select("stable")
    assert registry.select("stable", allow_alias=True) == cp
    with pytest.raises(DeployError):
        registry.set_alias("chained", "stable")
    with pytest.raises(DeployError):
        registry.set_alias("missing-target", "missing")
    assert registry.aliases() == {"stable": cp["id"]}


def test_alias_and_registration_names_cannot_collide(deployment, bundle_factory, identity):
    registry, cp, _, _ = deployment
    with pytest.raises(DeployError, match="collides"):
        registry.set_alias(cp["id"], cp["id"])
    registry.set_alias("stable", cp["id"])
    with pytest.raises(DeployError, match="used as alias"):
        registry.register(bundle_factory("another"), "stable", identity)
    assert registry.select("stable", allow_alias=True) == cp


def test_alias_resolution_requires_opt_in_before_output_creation(deployment, tmp_path):
    registry, cp, _, _ = deployment
    registry.set_alias("stable", cp["id"])
    with pytest.raises(DeployError, match="allow-alias"):
        _resolve(deployment, tmp_path, checkpoint="stable")
    assert not (tmp_path / "run").exists()


def test_alias_change_after_pinning_and_worker_receipt_does_not_retarget_run(
        deployment, bundle_factory, identity, tmp_path):
    registry, cp, _, site = deployment
    other_bundle = bundle_factory("replacement", source="9" * 40)
    other = registry.register(other_bundle, "replacement", identity)
    site["bundles"][other["bundle_id"]] = other_bundle.name
    atomic_json(registry.root / "configs/sites/cpu-test.json", site)
    registry.set_alias("stable", cp["id"])
    run, snapshot = _resolve(deployment, tmp_path, checkpoint="stable", allow_alias=True)
    before = {path.name: path.read_bytes() for path in run.iterdir() if path.is_file()}
    receipt = {"bundle_id": cp["bundle_id"], "training_source": cp["training_source"],
               "belief": "baseline", "sampling_steps": 4, "noise_dtype": "float32",
               "robot_command_sockets": 0, "mode": "no_robot",
               "torch_version": snapshot["runtime"]["dependencies"]["torch"]}
    # Receipt validation is the adapter's startup boundary; no real worker is launched.
    validate_receipt(receipt, snapshot)
    registry.set_alias("stable", other["id"])
    validate_receipt(receipt, load_run(run))
    assert load_run(run)["checkpoint"] == cp
    assert load_run(run)["requested_checkpoint"] == "stable"
    assert {path.name: path.read_bytes() for path in run.iterdir() if path.is_file()} == before
    changed_receipt = dict(receipt, bundle_id=other["bundle_id"], training_source=other["training_source"])
    with pytest.raises(DeployError):
        validate_receipt(changed_receipt, snapshot)
    _, next_snapshot = _resolve(deployment, tmp_path, "next-run", checkpoint="stable", allow_alias=True)
    assert next_snapshot["checkpoint"] == other


def test_alias_change_mid_resolution_cannot_change_already_selected_model(
        deployment, bundle_factory, identity, tmp_path, monkeypatch):
    registry, cp, _, site = deployment
    other_bundle = bundle_factory("other-bundle", source="9" * 40)
    other = registry.register(other_bundle, "other-model", identity)
    site["bundles"][other["bundle_id"]] = other_bundle.name
    atomic_json(registry.root / "configs/sites/cpu-test.json", site)
    registry.set_alias("stable", cp["id"])
    selected, continue_resolve = threading.Event(), threading.Event()
    original_select = Registry.select

    def pause_after_selection(self, name, **kwargs):
        result = original_select(self, name, **kwargs)
        selected.set()
        assert continue_resolve.wait(timeout=10)
        return result

    monkeypatch.setattr(Registry, "select", pause_after_selection)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(_resolve, deployment, tmp_path, checkpoint="stable", allow_alias=True)
        try:
            assert selected.wait(timeout=10)
            registry.set_alias("stable", other["id"])
        finally:
            continue_resolve.set()
        run, snapshot = future.result(timeout=10)
    assert snapshot["checkpoint"] == cp
    assert load_run(run)["checkpoint"] == cp
    assert registry.select("stable", allow_alias=True) == other
    assert verify(run, record=False)["passed"] is True


def test_concurrent_distinct_alias_updates_do_not_lose_entries(deployment):
    registry, cp, _, _ = deployment
    _parallel(16, lambda index: registry.set_alias(f"alias-{index}", cp["id"]))
    assert registry.aliases() == {f"alias-{index}": cp["id"] for index in range(16)}


def test_alias_readers_only_observe_complete_atomic_documents(deployment, bundle_factory, identity):
    registry, cp, _, _ = deployment
    other = registry.register(bundle_factory("other", source="9" * 40), "other", identity)
    registry.set_alias("stable", cp["id"])
    started, done = threading.Event(), threading.Event()
    observed = []

    def reader():
        started.set()
        while not done.is_set():
            aliases = registry.aliases()
            assert set(aliases) == {"stable"}
            assert aliases["stable"] in {cp["id"], other["id"]}
            pinned = registry.select("stable", allow_alias=True)
            assert pinned in (cp, other)
            observed.append(pinned["bundle_id"])

    with ThreadPoolExecutor(max_workers=5) as pool:
        future = pool.submit(reader)
        assert started.wait(timeout=10)
        try:
            writers = [pool.submit(lambda offset=i: [registry.set_alias("stable", (cp, other)[(offset + j) % 2]["id"])
                                                     for j in range(10)]) for i in range(4)]
            for writer in writers:
                writer.result(timeout=20)
        finally:
            done.set()
        future.result(timeout=10)
    assert observed


@pytest.mark.parametrize("kind", ["identity", "checkpoint", "runtime", "site", "aliases"])
@pytest.mark.parametrize("mutation", ["future-schema", "extra-field", "missing-field"])
def test_outer_schema_versions_and_fields_are_strict(kind, mutation, deployment, identity):
    _, cp, runtime, site = deployment
    values = {"identity": identity, "checkpoint": cp, "runtime": runtime, "site": site,
              "aliases": {"schema": "wla.deploy.aliases.v1", "aliases": {}}}
    value = copy.deepcopy(values[kind])
    if mutation == "future-schema":
        value["schema"] = f"wla.deploy.{kind}.v999"
    elif mutation == "extra-field":
        value["unreviewed_field"] = True
    else:
        del value["schema"]
    with pytest.raises(DeployError):
        if kind == "aliases":
            schemas.schema(value, "aliases", {"aliases"})
        else:
            getattr(schemas, kind)(value)


@pytest.mark.parametrize("kind", ["identity", "runtime"])
def test_unsupported_families_are_explicitly_rejected(kind, deployment, identity):
    value = copy.deepcopy(identity if kind == "identity" else deployment[2])
    value["family"] = "another-family-v1"
    with pytest.raises(DeployError) as error:
        getattr(schemas, kind)(value)
    assert error.value.code == Code.UNSUPPORTED


@pytest.mark.parametrize("field,value", [("prompt_format", "source-static-v1"), ("weights", "ema"),
                                          ("belief", "recurrent"), ("active_slots", [0, 1]),
                                          ("history_order", "newest-first"), ("sampling_steps", 8),
                                          ("outer_autocast", True), ("state_shape", [4, 43]),
                                          ("native_hz", True)])
def test_unsupported_inference_contracts_reject_registration(field, value, bundle_factory, identity, tmp_path):
    identity["contract"][field] = value
    with pytest.raises(DeployError) as error:
        Registry(tmp_path / "registry").register(bundle_factory(), "model", identity)
    assert error.value.code == Code.UNSUPPORTED


@pytest.mark.parametrize("field,changes", [("contract", {"unreviewed_mask": []}),
                                           ("origin", {"unexpected": True}),
                                           ("provenance", {"verified_by_name": "human"})])
def test_nested_identity_extra_fields_are_rejected(identity, field, changes):
    identity[field].update(changes)
    with pytest.raises(DeployError):
        schemas.identity(identity)


@pytest.mark.parametrize("record", ["manifest", "sampler", "codec"])
def test_bundle_unknown_schema_or_semantic_fields_are_rejected(bundle_factory, record):
    bundle = bundle_factory()
    if record == "codec":
        _edit_asset(bundle, "codec.json", {"unreviewed_mask": []})
    else:
        manifest = read_json(bundle / "bundle.json")
        if record == "manifest":
            manifest["schema"] = "brainco.g1.bundle.v999"
        else:
            manifest["sampler"]["unexpected"] = True
        atomic_json(bundle / "bundle.json", manifest)
    with pytest.raises(DeployError):
        inspect_bundle(bundle, scope="full")


def test_bundle_manifest_extra_fields_are_rejected(bundle_factory):
    bundle = bundle_factory()
    manifest = read_json(bundle / "bundle.json")
    manifest["unsupported_override"] = True
    atomic_json(bundle / "bundle.json", manifest)
    with pytest.raises(DeployError, match="unknown fields"):
        inspect_bundle(bundle)


@pytest.mark.parametrize("dirty_field", ["adapter_dirty", "source_dirty"])
def test_dirty_exporter_or_training_source_is_rejected(bundle_factory, dirty_field):
    bundle = bundle_factory()
    if dirty_field == "adapter_dirty":
        manifest = read_json(bundle / "bundle.json")
        manifest[dirty_field] = True
        atomic_json(bundle / "bundle.json", manifest)
    else:
        _edit_asset(bundle, "revisions.json", {dirty_field: True})
    with pytest.raises(DeployError) as error:
        inspect_bundle(bundle)
    assert error.value.code == Code.UNSUPPORTED


@pytest.mark.parametrize("revision", ["source", "backbone"])
def test_manifest_and_embedded_source_roles_must_agree(bundle_factory, revision):
    bundle = bundle_factory()
    _edit_asset(bundle, "revisions.json", {revision: "e" * 40})
    with pytest.raises(DeployError) as error:
        inspect_bundle(bundle)
    assert error.value.code == Code.INTEGRITY


@pytest.mark.parametrize("changes", [{"brainco_prompt_format": "source-static-v1"},
                                      {"new_prompt_format": "unknown"},
                                      {"belief": {"mode": "recurrent"}},
                                      {"belief": {"mode": "baseline", "hidden_state": True}},
                                      {"state_history_frames": 8}, {"outer_autocast": True},
                                      {"action_architecture": "unreviewed-expert"},
                                      {"video": {"max_long_edge": 640, "crop": "center"}}])
def test_bundle_unknown_inference_semantics_are_rejected(bundle_factory, changes):
    bundle = bundle_factory()
    _edit_asset(bundle, "resolved_config.json", changes)
    with pytest.raises(DeployError) as error:
        inspect_bundle(bundle)
    assert error.value.code == Code.UNSUPPORTED


@pytest.mark.parametrize("changes", [{"use_ema": True}, {"weights": "ema"}, {"ema": {"enabled": True}},
                                      {"action_mask": [0, 1]}, {"belief_mode": "recurrent"},
                                      {"action_expert_mask": "causal"}],
                         ids=["use-ema", "ema-weights", "ema-config", "action-mask", "belief-mode", "expert-mask"])
def test_new_inference_keys_cannot_be_mistaken_for_training_only_parameters(bundle_factory, changes):
    bundle = bundle_factory()
    _edit_asset(bundle, "resolved_config.json", changes)
    with pytest.raises(DeployError):
        inspect_bundle(bundle)


@pytest.mark.parametrize("section,value", [("weights", "ema"), ("name", "heun"),
                                            ("noise_dtype", "bfloat16"), ("steps", 8)])
def test_unsupported_bundle_sampler_is_rejected(bundle_factory, section, value):
    bundle = bundle_factory()
    manifest = read_json(bundle / "bundle.json")
    manifest["sampler"][section] = value
    atomic_json(bundle / "bundle.json", manifest)
    with pytest.raises(DeployError) as error:
        inspect_bundle(bundle)
    assert error.value.code == Code.UNSUPPORTED


def test_codec_mask_changes_are_rejected_even_with_valid_hashes(bundle_factory):
    bundle = bundle_factory()
    _edit_asset(bundle, "codec.json", {"active_slots": list(range(128))})
    with pytest.raises(DeployError) as error:
        inspect_bundle(bundle)
    assert error.value.code == Code.UNSUPPORTED


def test_job61877_new_training_parameters_survive_registration_and_resolution(
        deployment, bundle_factory, identity, tmp_path):
    registry, _, _, site = deployment
    bundle = bundle_factory("job61877", source="9" * 40)
    training = {"sampling_strategy": {"name": "balanced", "ratio": 0.75}, "target_epochs": 7,
                "learning_rate": 2e-5, "optimizer": {"name": "adamw", "weight_decay": 0.01}}
    config = _edit_asset(bundle, "resolved_config.json", training)
    before = (bundle / "resolved_config.json").read_bytes()
    identity["origin"].update(job=61877, step=10000)
    cp = registry.register(bundle, "brainco-job61877-step10000", identity)
    site["bundles"][cp["bundle_id"]] = bundle.name
    atomic_json(registry.root / "configs/sites/cpu-test.json", site)
    run, snapshot = _resolve(deployment, tmp_path, checkpoint=cp["id"])
    assert inspect_bundle(bundle)["assets"]["resolved_config"] == config
    assert (bundle / "resolved_config.json").read_bytes() == before
    assert snapshot["checkpoint"]["files"]["resolved_config.json"]["sha256"] == sha256(bundle / "resolved_config.json")
    assert verify(run, record=False)["passed"] is True


@pytest.mark.parametrize("required", sorted(name for name in REQUIRED if name.startswith("processor/")))
@pytest.mark.parametrize("remove_from_manifest", [True, False])
def test_every_processor_asset_is_required(bundle_factory, required, remove_from_manifest):
    bundle = bundle_factory()
    (bundle / required).unlink()
    if remove_from_manifest:
        _refresh_manifest(bundle)
    with pytest.raises(DeployError) as error:
        inspect_bundle(bundle)
    assert error.value.code == Code.MISSING


@pytest.mark.parametrize("scope", ["metadata", "full"])
@pytest.mark.parametrize("asset", ["model.safetensors", "processor/tokenizer.json", "resolved_config.json"])
def test_all_asset_sizes_are_checked_in_every_scope(bundle_factory, scope, asset):
    bundle = bundle_factory()
    with (bundle / asset).open("ab") as stream:
        stream.write(b"extra")
    with pytest.raises(DeployError) as error:
        inspect_bundle(bundle, scope=scope)
    assert error.value.code == Code.INTEGRITY


@pytest.mark.parametrize("asset", ["resolved_config.json", "model.safetensors", "processor/tokenizer.json"])
def test_full_scope_detects_same_size_hash_corruption(bundle_factory, asset):
    bundle = bundle_factory()
    path = bundle / asset
    data = path.read_bytes()
    path.write_bytes(bytes([data[0] ^ 1]) + data[1:])
    with pytest.raises(DeployError) as error:
        inspect_bundle(bundle, scope="full")
    assert error.value.code == Code.INTEGRITY


def test_metadata_scope_hashes_semantics_but_does_not_claim_full_weight_integrity(bundle_factory):
    bundle = bundle_factory()
    path = bundle / "model.safetensors"
    data = path.read_bytes()
    path.write_bytes(bytes([data[0] ^ 1]) + data[1:])
    assert inspect_bundle(bundle, scope="metadata")["scope"] == "metadata"
    with pytest.raises(DeployError):
        inspect_bundle(bundle, scope="full")


def test_registration_always_checks_full_hashes(bundle_factory, identity, tmp_path):
    bundle = bundle_factory()
    path = bundle / "processor/tokenizer.json"
    path.write_bytes(b"[]\n")  # Same length as canonical empty-object fixture.
    assert path.stat().st_size == read_json(bundle / "bundle.json")["files"]["processor/tokenizer.json"]["bytes"]
    with pytest.raises(DeployError) as error:
        Registry(tmp_path / "registry").register(bundle, "model", identity)
    assert error.value.code == Code.INTEGRITY


@pytest.mark.parametrize("path", ["../outside.json", "/tmp/outside.json", "a/../../outside.json",
                                   "processor/../codec.json", "./codec.json", "processor//tokenizer.json",
                                   "processor\\tokenizer.json"])
def test_manifest_path_traversal_and_noncanonical_paths_are_rejected(bundle_factory, path):
    bundle = bundle_factory()
    manifest = read_json(bundle / "bundle.json")
    manifest["files"][path] = {"bytes": 0, "sha256": "0" * 64}
    atomic_json(bundle / "bundle.json", manifest)
    with pytest.raises(DeployError) as error:
        inspect_bundle(bundle)
    assert error.value.code == Code.INTEGRITY


@pytest.mark.parametrize("kind", ["listed-file", "unlisted-file", "directory", "dangling"])
def test_bundle_escaping_and_dangling_symlinks_are_rejected(bundle_factory, tmp_path, kind):
    bundle = bundle_factory()
    outside = tmp_path / "outside"
    outside.mkdir()
    target = outside / "asset.json"
    target.write_bytes((bundle / "processor/tokenizer.json").read_bytes())
    if kind == "listed-file":
        link = bundle / "processor/tokenizer.json"
        link.unlink()
        link.symlink_to(target)
    elif kind == "directory":
        (bundle / "escape").symlink_to(outside, target_is_directory=True)
    else:
        (bundle / "escape").symlink_to(target if kind == "unlisted-file" else outside / "absent")
    with pytest.raises(DeployError) as error:
        inspect_bundle(bundle)
    assert error.value.code == Code.INTEGRITY


def test_unlisted_asset_is_rejected(bundle_factory):
    bundle = bundle_factory()
    (bundle / "unexpected.bin").write_bytes(b"unexpected")
    with pytest.raises(DeployError) as error:
        inspect_bundle(bundle)
    assert error.value.code == Code.INTEGRITY


@pytest.mark.parametrize("locator_kind", ["parent-traversal", "escaping-symlink"])
def test_site_bundle_binding_cannot_escape_artifact_root(deployment, tmp_path, locator_kind):
    registry, cp, _, site = deployment
    artifact_root = tmp_path / "restricted-artifacts"
    artifact_root.mkdir()
    site["artifact_root"] = str(artifact_root)
    if locator_kind == "escaping-symlink":
        (artifact_root / "link").symlink_to(tmp_path / "bundle", target_is_directory=True)
        site["bundles"][cp["bundle_id"]] = "link"
    else:
        site["bundles"][cp["bundle_id"]] = "../bundle"
    atomic_json(registry.root / "configs/sites/cpu-test.json", site)
    with pytest.raises(DeployError) as error:
        _resolve(deployment, tmp_path)
    assert error.value.code == Code.INTEGRITY
    assert not (tmp_path / "run").exists()


def test_resolution_directory_cannot_be_overwritten(deployment, tmp_path):
    run, snapshot = _resolve(deployment, tmp_path)
    before = {path.name: path.read_bytes() for path in run.iterdir()}
    with pytest.raises(DeployError, match="already exists"):
        _resolve(deployment, tmp_path)
    assert load_run(run) == snapshot
    assert {path.name: path.read_bytes() for path in run.iterdir()} == before


def test_concurrent_resolution_publishes_one_complete_immutable_directory(deployment, tmp_path):
    def perform(_):
        try:
            return _resolve(deployment, tmp_path)[1]
        except DeployError as error:
            assert "already exists" in str(error)
            return None

    results = _parallel(6, perform)
    winners = [result for result in results if result is not None]
    assert len(winners) == 1
    run = tmp_path / "run"
    assert load_run(run) == winners[0]
    assert {path.name for path in run.iterdir()} == {
        "resolved.json", "profile.yaml", "source-lock.json", "seal.json", "resolution-receipt.json"}
    assert not list(tmp_path.glob(".resolve-*"))


@pytest.mark.parametrize("file", ["resolved.json", "profile.yaml", "source-lock.json", "seal.json"])
def test_resolution_seal_and_compiled_documents_detect_tampering(deployment, tmp_path, file):
    run, _ = _resolve(deployment, tmp_path)
    value = read_json(run / file)
    if file == "seal.json":
        value["resolved_sha256"] = "0" * 64
    elif file == "profile.yaml":
        value["roles"]["model_worker"]["bundle"] = "/another/model"
    elif file == "source-lock.json":
        value["assets"]["bundle"] = "0" * 64
    else:
        value["port"] += 1
    atomic_json(run / file, value)
    with pytest.raises(DeployError) as error:
        load_run(run)
    assert error.value.code == Code.INTEGRITY


@pytest.mark.parametrize("mutation", ["unknown-schema", "extra-field", "unsafe-env", "unsafe-argv",
                                       "site-endpoint", "content-hash", "actuation", "relative-path"])
def test_resealed_snapshot_still_obeys_semantic_validation(deployment, tmp_path, mutation):
    run, snapshot = _resolve(deployment, tmp_path)
    if mutation == "unknown-schema":
        snapshot["schema"] = "wla.deploy.resolved.v999"
    elif mutation == "extra-field":
        snapshot["allow_robot"] = True
    elif mutation == "unsafe-env":
        snapshot["env"]["PYTHONPATH"] = "/attacker"
    elif mutation == "unsafe-argv":
        snapshot["argv"].remove("--no-robot")
    elif mutation == "site-endpoint":
        snapshot["port"] += 1
    elif mutation == "content-hash":
        snapshot["checkpoint"]["identity"]["origin"]["step"] += 1
    elif mutation == "actuation":
        snapshot["authorization"]["actuation"] = True
    else:
        snapshot["paths"]["python"] = "relative/bin/python"
    _rewrite_resolved(run, snapshot)
    with pytest.raises(DeployError):
        load_run(run)


def test_resealed_compiled_profile_cannot_change_launch_binding(deployment, tmp_path):
    run, snapshot = _resolve(deployment, tmp_path)
    profile = read_json(run / "profile.yaml")
    profile["roles"]["model_worker"]["bundle"] = "/another/model"
    atomic_json(run / "profile.yaml", profile)
    snapshot["compiled"]["profile"] = digest(profile)
    _rewrite_resolved(run, snapshot)
    with pytest.raises(DeployError, match="Profile no longer matches"):
        load_run(run)


@pytest.mark.parametrize("kind", ["runtime", "site"])
def test_model_runtime_and_site_records_stay_separate_and_runs_stay_pinned(deployment, tmp_path, kind):
    registry, cp, runtime, site = deployment
    run, snapshot = _resolve(deployment, tmp_path)
    cp_before = (registry.root / "configs/checkpoints/test-a.json").read_bytes()
    value = copy.deepcopy(runtime if kind == "runtime" else site)
    if kind == "runtime":
        value["dependencies"]["torch"] = "2.9.0+cpu"
    else:
        value["port"] += 1
    atomic_json(registry.root / f"configs/{kind}s/{value['id']}.json", value)
    assert (registry.root / "configs/checkpoints/test-a.json").read_bytes() == cp_before
    assert load_run(run) == snapshot
    _, next_snapshot = _resolve(deployment, tmp_path, "next-run")
    assert next_snapshot[kind] == value
    assert next_snapshot["checkpoint"] == cp
    assert "python" not in cp and "device" not in cp and "artifact_root" not in cp


def test_bundle_manifest_change_after_registration_is_rejected_before_resolution(deployment, tmp_path):
    _, _, _, site = deployment
    bundle = Path(site["artifact_root"]) / "bundle"
    _edit_asset(bundle, "resolved_config.json", {"target_epochs": 8})
    with pytest.raises(DeployError, match="Registered bundle identity changed") as error:
        _resolve(deployment, tmp_path)
    assert error.value.code == Code.INTEGRITY
    assert not (tmp_path / "run").exists()


@pytest.mark.parametrize("mode", ["live", "real_robot", "unknown"])
def test_resolution_only_allows_explicit_recorded_no_robot_mode(deployment, tmp_path, mode):
    with pytest.raises(DeployError) as error:
        _resolve(deployment, tmp_path, mode=mode)
    assert error.value.code == Code.UNSUPPORTED
    assert not (tmp_path / "run").exists()


@pytest.mark.parametrize("binding", ["bundles", "runtimes", "backbones"])
def test_missing_site_binding_fails_before_publishing_run(deployment, tmp_path, binding):
    registry, _, _, site = deployment
    site[binding] = {}
    atomic_json(registry.root / "configs/sites/cpu-test.json", site)
    with pytest.raises(DeployError) as error:
        _resolve(deployment, tmp_path)
    assert error.value.code == Code.MISSING
    assert not (tmp_path / "run").exists()


def test_resolution_never_inherits_pythonpath_credentials_or_dangerous_environment(deployment, tmp_path, monkeypatch):
    hostile = {"PYTHONPATH": "/attacker", "PYTHONHOME": "/attacker", "LD_PRELOAD": "/attacker/lib.so",
               "LD_LIBRARY_PATH": "/attacker", "CUDA_VISIBLE_DEVICES": "99", "AWS_SECRET_ACCESS_KEY": "secret",
               "HF_TOKEN": "secret", "MD_WLA_DIAGNOSTIC_ACTION_EXPERT_MASK": "1", "PATH": "/attacker/bin"}
    for key, value in hostile.items():
        monkeypatch.setenv(key, value)
    run, snapshot = _resolve(deployment, tmp_path)
    expected = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "PYTHONNOUSERSITE": "1", **FLAGS}
    assert snapshot["env"] == expected
    assert load_run(run)["env"] == expected
    assert snapshot["argv"][:4] == ["/never-execute/bin/python", "-I", "-B", "-m"]
    assert "--no-robot" in snapshot["argv"]
    assert "secret" not in json.dumps(snapshot)


@pytest.mark.parametrize("change", [{"PYTHONPATH": "/attacker"}, {"LD_PRELOAD": "/attacker/lib.so"},
                                     {"MD_WLA_DIAGNOSTIC_ACTION_EXPERT_MASK": "1"}])
def test_runtime_environment_cannot_add_dangerous_keys_or_change_architecture(deployment, tmp_path, change):
    registry, _, runtime, _ = deployment
    runtime["environment"] = dict(runtime["environment"], **change)
    atomic_json(registry.root / "configs/runtimes/runtime-a.json", runtime)
    with pytest.raises(DeployError):
        _resolve(deployment, tmp_path)
    assert not (tmp_path / "run").exists()


def test_metadata_import_resolve_and_verify_never_launch_runtime_or_import_torch(deployment, tmp_path, monkeypatch):
    original_import = builtins.__import__
    forbidden = {"torch", "numpy", "md_wla"}
    attempted = []

    def guarded_import(name, *args, **kwargs):
        if name.split(".", 1)[0] in forbidden:
            attempted.append(name)
            raise AssertionError(f"Metadata imported runtime dependency {name}")
        return original_import(name, *args, **kwargs)

    def forbid_process(*args, **kwargs):
        raise AssertionError("Metadata attempted to execute an interpreter or child process")

    monkeypatch.setattr(builtins, "__import__", guarded_import)
    monkeypatch.setattr(subprocess, "run", forbid_process)
    monkeypatch.setattr(subprocess, "Popen", forbid_process)
    for module in ("md_wla_deploy.schemas", "md_wla_deploy.adapters.brainco", "md_wla_deploy.registry",
                   "md_wla_deploy.resolve", "md_wla_deploy.verify"):
        importlib.reload(importlib.import_module(module))
    run, snapshot = _resolve(deployment, tmp_path)
    assert not Path(snapshot["paths"]["python"]).exists()
    report = verify(run, scope="metadata", record=False)
    assert report["passed"] is True
    assert report["artifact_integrity"] == "small_metadata_and_all_sizes"
    assert report["ready_for_serve"] is False
    assert attempted == []


def test_source_lock_is_generated_from_new_bundle_and_source_roles_are_distinct(
        deployment, bundle_factory, identity, tmp_path):
    registry, old, runtime, site = deployment
    bundle = bundle_factory("new-bundle", source="9" * 40)
    # Distinct split, normalization, and weights prevent accidental reuse of old lock assets.
    norm = read_json(bundle / "normalization.json")
    norm["split_hash"] = "a" * 64
    norm["hand"]["mean"][0] = 0.25
    unsigned = {key: value for key, value in norm.items() if key != "statistics_hash"}
    norm["statistics_hash"] = hashlib.sha256(
        (json.dumps(unsigned, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode()).hexdigest()
    atomic_json(bundle / "normalization.json", norm)
    config = read_json(bundle / "resolved_config.json")
    config.update(split_hash=norm["split_hash"], statistics_hash=norm["statistics_hash"])
    atomic_json(bundle / "resolved_config.json", config)
    atomic_json(bundle / "fingerprints.json", {"split": norm["split_hash"], "statistics": norm["statistics_hash"]})
    (bundle / "model.safetensors").write_bytes(b"new-synthetic-weights-not-a-real-model")
    _refresh_manifest(bundle)
    cp = registry.register(bundle, "new-model", identity)
    site["bundles"][cp["bundle_id"]] = bundle.name
    atomic_json(registry.root / "configs/sites/cpu-test.json", site)
    template_path = Path(site["source_lock_template"])
    template = read_json(template_path)
    template["assets"].update(bundle=old["bundle_id"], training_source=old["training_source"],
                              split=old["split_hash"], weights=old["files"]["model.safetensors"]["sha256"],
                              normalization=old["files"]["normalization.json"]["sha256"],
                              decoder="b" * 64, sdk_wheel="c" * 64, calibration="d" * 64)
    atomic_json(template_path, template)
    before = template_path.read_bytes()
    run, snapshot = _resolve(deployment, tmp_path, checkpoint=cp["id"])
    lock = read_json(run / "source-lock.json")
    for key, expected in {"bundle": cp["bundle_id"], "training_source": cp["training_source"],
                          "backbone_revision": cp["backbone_revision"], "dataset_revision": cp["dataset_revision"],
                          "split": cp["split_hash"], "weights": cp["files"]["model.safetensors"]["sha256"],
                          "normalization": cp["files"]["normalization.json"]["sha256"]}.items():
        assert lock["assets"][key] == expected
    for key in ("bundle", "split", "weights", "normalization", "training_source"):
        assert lock["assets"][key] != template["assets"][key]
    assert template_path.read_bytes() == before
    assert cp["training_source"] == "9" * 40
    assert cp["exporter_source"] == "5" * 40
    assert cp["dataset_revision"] == "3" * 40
    assert cp["backbone_revision"] == "2" * 40
    assert runtime["source"] == "6" * 40
    assert lock["components"]["md_wla"]["source_commit"] == runtime["source"]
    assert lock["components"]["md_wla"]["artifact_sha256"] == runtime["wheel_sha256"]
    assert snapshot["orchestration"]["kind"] == "source-tree-sha256"
    assert "registry.py" in snapshot["orchestration"]["files"]
    assert lock["assets"]["decoder"] == "b" * 64
    assert lock["assets"]["sdk_wheel"] == "c" * 64
    assert lock["assets"]["calibration"] == "d" * 64
    assert verify(run, record=False)["source_provenance_verified"] is False


@pytest.mark.parametrize("field,value", [("source_commit", "1" * 40), ("artifact_sha256", "0" * 64),
                                         ("dirty", True)])
def test_source_lock_runtime_identity_cannot_be_replaced_with_training_or_other_source(deployment, tmp_path, field, value):
    _, _, _, site = deployment
    template = read_json(site["source_lock_template"])
    template["components"]["md_wla"][field] = value
    atomic_json(site["source_lock_template"], template)
    with pytest.raises(DeployError) as error:
        _resolve(deployment, tmp_path)
    assert error.value.code == Code.INTEGRITY
    assert not (tmp_path / "run").exists()


@pytest.mark.parametrize("target", ["assets", "runtime"])
def test_resealed_source_lock_must_still_match_selected_bundle_and_runtime(deployment, tmp_path, target):
    run, snapshot = _resolve(deployment, tmp_path)
    lock = read_json(run / "source-lock.json")
    if target == "assets":
        lock["assets"]["normalization"] = "0" * 64
    else:
        lock["components"]["md_wla"]["source_commit"] = snapshot["checkpoint"]["training_source"]
    atomic_json(run / "source-lock.json", lock)
    snapshot["compiled"]["source_lock"] = digest(lock)
    _rewrite_resolved(run, snapshot)
    with pytest.raises(DeployError) as error:
        verify(run, scope="metadata", record=False)
    assert error.value.code == Code.INTEGRITY


def test_integrity_checks_never_promote_declared_provenance_or_runtime_readiness(deployment, tmp_path):
    registry, cp, runtime, _ = deployment
    run, snapshot = _resolve(deployment, tmp_path)
    report = verify(run, scope="metadata")
    assert report["passed"] is True
    assert report["ready_for_serve"] is False
    assert report["source_provenance_verified"] is False
    for record in (cp["identity"], runtime, snapshot["checkpoint"]["identity"], snapshot["runtime"]):
        assert record["provenance"] == {"status": "declared", "evidence": []}
    assert registry.get("checkpoints", cp["id"])["identity"]["provenance"]["status"] == "declared"
    assert registry.get("runtimes", runtime["id"])["provenance"]["status"] == "declared"
    receipt = read_json(run / "resolution-receipt.json")
    assert receipt["state"] == "resolved"
    assert receipt["scope"] == "metadata"
    assert receipt["source_provenance_verified"] is False
    reports = list((run / "verifications").glob("*/report.json"))
    assert len(reports) == 1
    assert read_json(reports[0]) == report


def test_verified_provenance_requires_content_addressed_evidence(identity):
    identity["provenance"] = {"status": "verified", "evidence": []}
    with pytest.raises(DeployError, match="requires content-addressed evidence"):
        schemas.identity(identity)


def test_verification_records_failure_without_false_success(deployment, tmp_path):
    run, snapshot = _resolve(deployment, tmp_path)
    path = Path(snapshot["paths"]["bundle"]) / "model.safetensors"
    path.write_bytes(path.read_bytes() + b"tampered")
    with pytest.raises(DeployError) as error:
        verify(run, scope="metadata")
    assert error.value.code == Code.INTEGRITY
    reports = list((run / "verifications").glob("*/report.json"))
    assert len(reports) == 1
    report = read_json(reports[0])
    assert report["passed"] is False
    assert report["ready_for_serve"] is False
    assert report["source_provenance_verified"] is False
    assert report["exit_code"] == Code.INTEGRITY


def test_verify_full_scope_cannot_be_misrepresented_as_metadata_success(deployment, tmp_path, monkeypatch):
    run, _ = _resolve(deployment, tmp_path)
    module = importlib.import_module("md_wla_deploy.verify")
    calls = []

    def runtime_probe(snapshot):
        calls.append(snapshot["runtime"]["id"])
        raise DeployError("Synthetic runtime is intentionally unavailable", Code.NOT_READY)

    monkeypatch.setattr(module, "verify_runtime", runtime_probe)
    with pytest.raises(DeployError, match="intentionally unavailable"):
        verify(run, scope="full")
    assert calls == ["runtime-a"]
    report = read_json(next((run / "verifications").glob("*/report.json")))
    assert report["scope"] == "full"
    assert report["passed"] is False
    assert report["ready_for_serve"] is False
