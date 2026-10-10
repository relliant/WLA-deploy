"""Compile outer model/runtime/host records into legacy strict BrainCo schemas."""
from copy import deepcopy
import re
from .errors import Code, require
from .schemas import fields, hash_value


def validate_lock(lock):
    fields(lock, {"schema", "formal", "components", "assets", "environment_digest"}, label="source-lock")
    require(lock["schema"] == "brainco.g1.source_lock.v1" and lock["formal"] is False,
            "First release accepts only non-formal no-robot source locks", Code.UNSUPPORTED)
    fields(lock["components"], {"md_wla", "sonic", "revo2"}, label="components")
    for component in lock["components"].values():
        fields(component, {"repository", "source_commit", "dirty", "pushed", "artifact_sha256"}, label="component")
        require(isinstance(component["repository"], str) and component["repository"]
                and not re.search(r"https?://[^/]*@", component["repository"]), "Credential-bearing repository rejected")
        hash_value(component["source_commit"], 40)
        if component["artifact_sha256"] is not None:
            hash_value(component["artifact_sha256"])
        require(type(component["dirty"]) is bool and type(component["pushed"]) is bool, "Invalid source state")
    revisions = {"training_source", "backbone_revision", "dataset_revision"}
    fields(lock["assets"], revisions | {"bundle", "weights", "normalization", "split", "decoder", "sdk_wheel", "calibration"},
           label="locked assets")
    for key, value in lock["assets"].items():
        if value is not None:
            hash_value(value, 40 if key in revisions else 64)
    if lock["environment_digest"] is not None:
        hash_value(lock["environment_digest"])
    return lock


def compile_lock(checkpoint, runtime, template):
    lock = deepcopy(validate_lock(template))
    component = lock["components"]["md_wla"]
    require(component["source_commit"] == runtime["source"]
            and component["artifact_sha256"] == runtime["wheel_sha256"] and component["dirty"] is False,
            "Source-lock md_wla component differs from selected runtime", Code.INTEGRITY)
    lock["assets"].update(bundle=checkpoint["bundle_id"], training_source=checkpoint["training_source"],
                          backbone_revision=checkpoint["backbone_revision"], dataset_revision=checkpoint["dataset_revision"],
                          split=checkpoint["split_hash"], weights=checkpoint["files"]["model.safetensors"]["sha256"],
                          normalization=checkpoint["files"]["normalization.json"]["sha256"])
    # External decoder/SDK/calibration claims are preserved, never promoted to verified.
    return validate_lock(lock)


def compile_profile(paths, site):
    return {"schema": "brainco.g1.profile.v1", "mode": "recorded_shadow", "roles": {
        "model_worker": {"host": site["id"], **{key: paths[key] for key in
                            ("python", "bundle", "model_path", "environment_receipt")}},
        "observations": {"source": "recorded_trace", "trace": paths["trace"]},
        "action_clock": {"host": site["id"], "control_hz": 50},
        "sonic_controller": None, "physical_agent": None, "camera": None, "body_state": None},
        "endpoints": dict.fromkeys(("policy_http", "body_pose", "body_status", "hand_command", "hand_feedback"))}
