#!/usr/bin/env python3
"""Bounded, NumPy-only Job61877 Thor recorded-evidence verifier.

Usage: --protocol FILE --protocol-receipt FILE --trace DIR --local-parity DIR
       --thor-parity DIR --output NEW_DIR [--thor-sidecar FILE]

The pre-prediction receipt (provided, NEVER created by this verifier) must have:
  schema: wla.deploy.thor_protocol_ordering.v1
  protocol_sha256, bundle_id, trace_sha256, attested_by (nonempty string),
  frozen_at, recorded_at (timezone-aware ISO-8601),
  before_thor_predictions: true
Thor report.json must supply protocol_sha256, protocol_receipt_sha256,
first_prediction_at and timestamp_scope. Alternatively a supplied sidecar must
supply those fields, bundle_id, trace_sha256 and report_sha256 (hash of Thor
report.json). timestamp_scope must equal:
  entry to compare_deployment, immediately before invoking any recorded-input prediction; not a GPU-kernel timestamp
Its exact provided text is retained in the output ordering attestation.
Conflicting report and sidecar
fields fail. Ordering uses the provided receipt and prediction phase boundary;
it is not proof from file modification times or an independently authenticated
clock, nor the time of the first GPU kernel.

Replay's processor NPZ contains native_<tensor>/adapter_<tensor>; sample NPZ
contains dataset_call, target_free, same_path_repeat and, when persisted, motion,
left_radians, right_radians; local additionally has checkpoint_dataset_call.
Replay DOES NOT persist normalized state. Thor must additionally persist a
normalized_state [4,64] FP32 key in each prediction NPZ, or the sidecar must have
per_sample entries with matching source_indices and normalized_state_file
(relative to Thor parity, NPZ containing ONLY normalized_state). Optional
input_file in each sidecar entry binds a byte-identical persisted trace NPZ.
Missing normalized-state evidence fails closed; state is never reconstructed
using unverified normalization assets. Historical prediction/processor hashes
are not invented: the result records hashes of the bytes inspected NOW.

Exit 0 means this bounded numerical/provenance check passed; exit 1 means fail.
This is not HTTP protocol/latency acceptance, robot acceptance, or an independent
reference from the original training runtime (local was RTX5880 / torch 2.8).
No torch/md_wla imports, network, GPU, model, or large checkpoint hashing.
"""
from __future__ import annotations

import argparse
from datetime import datetime
import hashlib
import io
import json
import math
from pathlib import Path, PurePosixPath
import zipfile

import numpy as np

BUNDLE_ID = "960350b67dd45ae16c441ba2523dd89c3adba1deafe2991eb681c1c8ae5ee032"
TRACE_SHA256 = "5a3f96881b85a7aa518a4671d81d59e67ae9eed1a4352ee7d9df118cd9131f60"
TRAINING_SOURCE = "95cfdf86194a148684fb8971d4c12a112b26c655"
PREDICTION_TIMESTAMP_SCOPE = (
    "entry to compare_deployment, immediately before invoking any recorded-input prediction; "
    "not a GPU-kernel timestamp"
)
GROUPS = {"motion": (0, 64), "left": (65, 71), "right": (72, 78)}
DECODED = {"motion": (30, 64), "left_radians": (30, 6), "right_radians": (30, 6)}
RAW_KEYS = {"dataset_call", "target_free", "same_path_repeat"}
PROCESSOR_REQUIRED = {"input_ids", "attention_mask", "mm_token_type_ids",
                      "pixel_values_videos", "video_grid_thw"}
TRACE_KEYS = {"frames_rgb", "raw_state43", "expected_state", "history_times_ns",
              "action_dim_mask", "time_mask", "fixed_noise"}
MAX_FILE_BYTES = 64 * 1024 * 1024
MAX_NPZ_BYTES = 128 * 1024 * 1024
MAX_TOTAL_BYTES = 1024 * 1024 * 1024


class EvidenceError(ValueError):
    """Invalid, incomplete, unsafe, or inconsistent evidence."""


def require(condition, message):
    if not condition:
        raise EvidenceError(message)


def safe_path(path, *, directory=False, new=False):
    """Check every component BEFORE resolution; reject '..' and symlinks."""
    path = Path(path).absolute()
    require(".." not in path.parts, f"unsafe path: {path}")
    for part in (path, *path.parents):
        require(not part.is_symlink(), f"symlink rejected: {part}")
    if new:
        require(not path.exists(), f"output must be a NEW directory: {path}")
    else:
        require(path.is_dir() if directory else path.is_file(), f"missing evidence: {path}")
    return path


def child_path(root, name):
    require(isinstance(name, str) and name and "\\" not in name, "unsafe evidence filename")
    relative = PurePosixPath(name)
    require(not relative.is_absolute() and all(p not in {".", ".."} for p in name.split("/"))
            and not any(not p for p in name.split("/")), f"unsafe evidence filename: {name}")
    return safe_path(root.joinpath(*relative.parts))


class Reader:
    def __init__(self):
        self.files = {}
        self.total = 0

    def bytes(self, path, role):
        path = safe_path(path)
        require(path.stat().st_size <= MAX_FILE_BYTES, f"file exceeds bounded scope: {path}")
        with path.open("rb") as handle:
            data = handle.read(MAX_FILE_BYTES + 1)
        require(len(data) <= MAX_FILE_BYTES, f"file exceeds bounded scope: {path}")
        self.total += len(data)
        require(self.total <= MAX_TOTAL_BYTES, "evidence exceeds total bounded scope")
        digest = hashlib.sha256(data).hexdigest()
        old = self.files.get(str(path))
        require(old is None or old["sha256"] == digest, f"evidence changed while reading: {path}")
        self.files[str(path)] = {"sha256": digest, "bytes": len(data), "role": role}
        return data, digest

    def json(self, path, role):
        data, digest = self.bytes(path, role)
        def pairs(items):
            result = {}
            for key, value in items:
                require(key not in result, f"duplicate JSON key: {key}")
                result[key] = value
            return result
        try:
            value = json.loads(data, object_pairs_hook=pairs,
                               parse_constant=lambda x: (_ for _ in ()).throw(EvidenceError(f"nonfinite JSON: {x}")))
        except (ValueError, UnicodeError) as exc:
            raise EvidenceError(f"invalid JSON {path}: {exc}") from exc
        require(isinstance(value, dict), f"JSON must be an object: {path}")
        return value, digest

    def npz(self, path, role):
        data, digest = self.bytes(path, role)
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                entries = archive.infolist()
                require(0 < len(entries) <= 64, f"empty/oversized NPZ key coverage: {path}")
                require(len({e.filename for e in entries}) == len(entries), "duplicate NPZ keys")
                require(all(e.filename.endswith(".npy") and "/" not in e.filename
                            and "\\" not in e.filename and not e.flag_bits & 1 for e in entries),
                        "unsafe NPZ members")
                require(sum(e.file_size for e in entries) <= MAX_NPZ_BYTES, "NPZ decompression bound exceeded")
                # Check NPY headers before NumPy can allocate from a malicious
                # shape declaration that exceeds the actual bounded ZIP payload.
                for entry in entries:
                    with archive.open(entry) as member:
                        version = np.lib.format.read_magic(member)
                        require(version in {(1, 0), (2, 0)}, "unsupported NPY header version")
                        read_header = (np.lib.format.read_array_header_1_0 if version == (1, 0)
                                       else np.lib.format.read_array_header_2_0)
                        dimensions, _, dtype = read_header(member, max_header_size=10000)
                        require(dtype.kind in "buif" and all(type(n) is int and n > 0 for n in dimensions),
                                "empty/nonnumeric NPY header")
                        payload_bytes = math.prod(dimensions) * dtype.itemsize
                        require(payload_bytes > 0 and payload_bytes <= MAX_NPZ_BYTES
                                and member.tell() + payload_bytes == entry.file_size,
                                "NPY declared shape exceeds or differs from bounded payload")
            with np.load(io.BytesIO(data), allow_pickle=False) as archive:
                arrays = {key: archive[key] for key in archive.files}
            for key, value in arrays.items():
                require(value.size > 0 and value.dtype.kind in "buif" and np.isfinite(value).all(),
                        f"nonfinite, empty, or nonnumeric array {path}:{key}")
            return arrays, digest
        except (ValueError, OSError, zipfile.BadZipFile, EOFError) as exc:
            raise EvidenceError(f"invalid NPZ {path}: {exc}") from exc


def number(value):
    return type(value) in (int, float) and math.isfinite(value)


def validate_protocol(protocol):
    require(protocol.get("schema") == "wla.deploy.thor_acceptance_protocol.v1", "wrong protocol schema")
    require(protocol.get("checkpoint") == {"job": 61877, "step": 55000, "weights": "raw",
            "bundle_id": BUNDLE_ID, "training_source": TRAINING_SOURCE}, "wrong checkpoint protocol identity")
    require(protocol.get("inputs") == {"minimum_anchors": 8, "trace_sha256": TRACE_SHA256,
                                      "fixed_noise": "unchanged recorded FP32"}, "wrong protocol input identity/coverage")
    cross = protocol.get("cross_device", {})
    require(set(cross) == {"processor_tensors", "normalized_state", "raw_and_decoded_action_groups", "failure_rule"}
            and cross.get("failure_rule") == "Any nonzero difference fails; never relax thresholds after observing results."
            and cross.get("processor_tensors") == "exact equality"
            and cross.get("normalized_state") == {"rtol": 0, "atol": 1e-6}
            and number(cross["normalized_state"]["rtol"]) and number(cross["normalized_state"]["atol"])
            and cross.get("raw_and_decoded_action_groups") == {"max_abs": 0}
            and number(cross["raw_and_decoded_action_groups"]["max_abs"]),
            "altered cross-device thresholds")
    same = protocol.get("same_device", {})
    require(set(same) == {"processor_tensors", "raw_and_decoded_action_groups", "required", "DCP_reference"}
            and same.get("DCP_reference") == "Already compared locally; original DCP is not copied to Thor due to disk budget; no claim of Thor DCP comparison."
            and same.get("processor_tensors") == "exact equality"
            and same.get("raw_and_decoded_action_groups") == {"max_abs": 0}
            and number(same["raw_and_decoded_action_groups"]["max_abs"])
            and same.get("required") == ["dataset_to_target_free", "repeat", "direct_to_HTTP"],
            "altered same-device thresholds/coverage")
    latency = protocol.get("latency", {})
    require(latency.get("control_cycle_budget", "missing") is None
            and latency.get("control_cycle_acceptance_claimed") is False
            and latency.get("report") == ["cold_start", "p50", "p95", "p99", "memory"],
            "latency must remain measurement only")
    require(protocol.get("authorization") == {"no_robot": True, "actuation": False,
                                               "stop_other_services": False}
            and protocol.get("formal_D2_complete") is False, "wrong authorization/acceptance scope")


def timestamp(value, label):
    require(isinstance(value, str), f"missing provided {label}")
    try:
        date = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise EvidenceError(f"invalid provided {label}") from exc
    require(date.tzinfo is not None and date.utcoffset() is not None, f"{label} must include timezone")
    return date


def validate_ordering(receipt, receipt_hash, protocol_hash, report, sidecar, report_hash):
    require(receipt.get("schema") == "wla.deploy.thor_protocol_ordering.v1"
            and receipt.get("before_thor_predictions") is True
            and isinstance(receipt.get("attested_by"), str) and receipt["attested_by"].strip(),
            "missing explicit protocol ordering attestation")
    for key, expected in (("protocol_sha256", protocol_hash), ("bundle_id", BUNDLE_ID),
                          ("trace_sha256", TRACE_SHA256)):
        require(receipt.get(key) == expected, f"protocol receipt {key} mismatch")
    provenance = report if sidecar is None else sidecar
    if sidecar is not None:
        require(sidecar.get("report_sha256") == report_hash, "sidecar Thor report hash mismatch")
        for key in ("protocol_sha256", "protocol_receipt_sha256", "first_prediction_at", "timestamp_scope"):
            if key in report:
                require(report[key] == sidecar.get(key), f"conflicting report/sidecar {key}")
    for key, expected in (("protocol_sha256", protocol_hash), ("protocol_receipt_sha256", receipt_hash),
                          ("bundle_id", BUNDLE_ID), ("trace_sha256", TRACE_SHA256)):
        require(provenance.get(key) == expected, f"Thor provenance {key} mismatch")
    require(provenance.get("timestamp_scope") == PREDICTION_TIMESTAMP_SCOPE,
            "missing/unsupported timestamp_scope: explicit recorded-prediction phase boundary required")
    frozen = timestamp(receipt.get("frozen_at"), "protocol frozen_at")
    recorded = timestamp(receipt.get("recorded_at"), "receipt recorded_at")
    first = timestamp(provenance.get("first_prediction_at"), "Thor prediction phase boundary")
    require(frozen <= recorded < first,
            "protocol ordering receipt must precede Thor predictions' declared phase boundary")
    return {"provided_receipt": receipt, "receipt_sha256": receipt_hash,
            "first_prediction_at": provenance["first_prediction_at"],
            "timestamp_scope": provenance["timestamp_scope"],
            "validation": "provided ordering attestation checked against declared prediction phase boundary; "
                          "not independent timing/authentication proof or a GPU-kernel timestamp"}


def metrics_groups(groups, label):
    require(isinstance(groups, dict) and set(groups) == set(GROUPS), f"missing/unknown groups: {label}")
    for name, (start, stop) in GROUPS.items():
        metric = groups[name]
        require(isinstance(metric, dict) and number(metric.get("max_abs")) and metric["max_abs"] == 0
                and number(metric.get("rmse")) and metric["rmse"] == 0
                and type(metric.get("coordinates")) is int and metric["coordinates"] == 30 * (stop-start),
                f"nonzero/nonfinite/incomplete same-device metrics: {label}:{name}")


def validate_report(report, trace, *, local):
    label = "local" if local else "Thor"
    require(report.get("schema") == "brainco.g1.parity.v1" and report.get("bundle_id") == BUNDLE_ID
            and report.get("trace_sha256") == TRACE_SHA256, f"wrong {label} report identity")
    require(type(report.get("samples")) is int and report["samples"] == len(trace)
            and report.get("same_device_parity_passed") is True, f"wrong {label} sample count/parity status")
    rows = report.get("per_sample")
    require(isinstance(rows, list) and len(rows) == len(trace), f"missing {label} anchors")
    reference = report.get("reference_checkpoint", {})
    if local:
        verification = reference.get("inference_source_verification", {})
        require(reference.get("status") == "compared" and reference.get("training_source") == TRAINING_SOURCE
                and verification.get("passed") is True, "local reference/source verification missing")
        files = verification.get("files")
        closures = verification.get("builder_closures")
        require(isinstance(files, list) and files and all(isinstance(x, dict) and x.get("passed") is True
                and isinstance(x.get("path"), str) and x["path"] and not PurePosixPath(x["path"]).is_absolute()
                and ".." not in PurePosixPath(x["path"]).parts and "\\" not in x["path"]
                and isinstance(x.get("sha256"), str) and len(x["sha256"]) == 64
                and all(c in "0123456789abcdef" for c in x["sha256"]) for x in files),
                "local source file verification incomplete")
        require(isinstance(closures, dict) and set(closures) == {"cli/train.py", "training/brainco_action.py"}
                and all(isinstance(x, dict)
                and x.get("passed") is True and x.get("definitions") and x.get("changed") == []
                for x in closures.values()), "local builder closure verification incomplete")
    else:
        require(reference == {"status": "not_requested"}, "Thor checkpoint must be not_requested")
    for index, (row, anchor) in enumerate(zip(rows, trace)):
        require(isinstance(row, dict) and row.get("source_indices") == anchor["source_indices"],
                f"wrong {label} anchor identity at {index}")
        require(row.get("processor_inputs_equal") is True and row.get("passed") is True
                and row.get("server_status") == "ok", f"failed {label} sample {index}")
        for key in ("dataset_call_vs_target_free", "same_path_repeat", "direct_vs_http"):
            metrics_groups(row.get(key), f"{label}:{index}:{key}")
        if local:
            metrics_groups(row.get("dcp_vs_bundle"), f"local:{index}:dcp_vs_bundle")
        else:
            require("dcp_vs_bundle" not in row, "Thor must not invent checkpoint comparison")


def shape(array, expected, label, dtype=None):
    require(array.shape == expected and (dtype is None or array.dtype == dtype), f"shape/dtype mismatch: {label}")


def compare(a, b, label, *, atol=0):
    require(a.shape == b.shape and a.dtype == b.dtype and a.size > 0, f"shape/dtype mismatch: {label}")
    equal = bool(np.array_equal(a, b))
    if a.dtype.kind in "bui":
        # Subtract as Python integers: uint64 wraps and float64 can hide
        # unequal integers above 2**53, neither is acceptable for exact tensors.
        error = np.fromiter((abs(int(right) - int(left)) for left, right in zip(a.flat, b.flat)),
                            dtype=np.float64, count=a.size)
    else:
        with np.errstate(over="ignore", invalid="ignore"):
            error = np.abs(b.astype(np.float64) - a.astype(np.float64))
    require(np.isfinite(error).all(), f"difference exceeds finite metric range: {label}")
    maximum = float(error.max())
    rmse = maximum * float(np.sqrt(np.mean((error / maximum) ** 2))) if maximum else 0.0
    return {"comparison": label, "coordinates": int(a.size), "max_abs": maximum,
            "rmse": rmse, "numerically_equal": equal,
            "passed": equal if atol == 0 else bool(np.all(error <= atol)), "rtol": 0, "atol": atol}


def raw_groups(a, b, label):
    return [compare(a[:30, start:stop], b[:30, start:stop], f"{label}:{name}")
            for name, (start, stop) in GROUPS.items()]


def validate_trace_arrays(arrays, index):
    require(set(arrays) == TRACE_KEYS, "trace contains missing/unknown input groups")
    for key, expected, dtype in (("raw_state43", (4,43), np.float32), ("expected_state", (4,64), np.float32),
            ("history_times_ns", (4,), np.int64), ("action_dim_mask", (50,128), np.bool_),
            ("time_mask", (50,), np.bool_), ("fixed_noise", (1,50,128), np.float32)):
        shape(arrays[key], expected, f"trace:{index}:{key}", dtype)
    frames = arrays["frames_rgb"]
    require(frames.ndim == 4 and frames.shape[0] == 4 and frames.shape[-1] == 3
            and min(frames.shape[1:3]) > 0 and frames.dtype == np.uint8, "trace RGB shape/dtype mismatch")
    dims = np.zeros((50,128), dtype=np.bool_)
    for start, stop in GROUPS.values():
        dims[:30,start:stop] = True
    require(np.array_equal(arrays["action_dim_mask"], dims)
            and np.array_equal(arrays["time_mask"], np.arange(50) < 30), "trace valid slots/steps altered")
    times = arrays["history_times_ns"]
    require(np.all(times >= 0) and np.all(times[1:] >= times[:-1]), "trace timestamps invalid")


def verify(protocol, protocol_receipt, trace_dir, local_dir, thor_dir, *, thor_sidecar=None):
    """Return a JSON-serializable fail-closed result, without writing evidence."""
    reader = Reader()
    result = {"schema": "wla.deploy.thor_offline_evidence.v1", "passed": False,
              "bundle_id": BUNDLE_ID, "trace_sha256": TRACE_SHA256,
              "thresholds": {"action_max_abs": 0, "processor": "exact equality",
                             "normalized_state": {"rtol": 0, "atol": 1e-6}},
              "samples": [], "errors": [], "files": reader.files,
              "scope": "current small recorded evidence bytes only; no model/large payload verification",
              "limitations": ["Local reference is RTX5880 / torch 2.8, not independently reproduced original training runtime.",
                  "Ordering is a supplied receipt attestation against a declared prediction phase boundary, not independent clock/authentication proof or a GPU-kernel timestamp.",
                  "Legacy NPZ hashes are calculated now, not declared or proven historical hashes.",
                  "This verifier does not accept latency, HTTP session semantics, robot control or task success.",
                  "Direct-to-HTTP same-device metrics and source verification are validated report assertions; hand decoding is not independently reconstructed without normalization assets."],
              "latency_acceptance_claimed": False, "formal_D2_complete": False}
    try:
        trace_dir = safe_path(trace_dir, directory=True)
        local_dir = safe_path(local_dir, directory=True)
        thor_dir = safe_path(thor_dir, directory=True)
        require(local_dir != thor_dir, "local and Thor evidence directories must differ")
        selected, protocol_hash = reader.json(protocol, "selected_protocol")
        result["protocol_sha256"] = protocol_hash
        validate_protocol(selected)
        receipt, receipt_hash = reader.json(protocol_receipt, "provided_pre_prediction_receipt")
        trace, trace_hash = reader.json(trace_dir / "trace.json", "trace_manifest")
        require(trace_hash == TRACE_SHA256, "trace manifest SHA mismatch")
        require(trace.get("schema") == "brainco.g1.trace.v1" and trace.get("bundle_id") == BUNDLE_ID
                and trace.get("training_source") == TRAINING_SOURCE and trace.get("input_parity_passed") is True,
                "wrong trace identity/input parity")
        anchors = trace.get("samples")
        require(isinstance(anchors, list) and len(anchors) == 8, "exactly eight individual anchors required")
        require(len({json.dumps(x.get("source_indices"), sort_keys=True) for x in anchors}) == 8,
                "duplicate trace anchors")
        require({x.get("source_indices", {}).get("task") for x in anchors}
                == {f"brainco-{n}" for n in (12,13,14,15)}, "missing task anchors")
        require(all(sum(x["source_indices"]["task"] == f"brainco-{n}" for x in anchors) == 2
                    for n in (12,13,14,15)), "two anchors per task required")
        local_report, _ = reader.json(local_dir / "report.json", "local_report")
        thor_report, thor_report_hash = reader.json(thor_dir / "report.json", "thor_report")
        sidecar = None
        if thor_sidecar is not None:
            sidecar, _ = reader.json(thor_sidecar, "thor_provenance_sidecar")
        result["protocol_ordering_attestation"] = validate_ordering(
            receipt, receipt_hash, protocol_hash, thor_report, sidecar, thor_report_hash)
        validate_report(local_report, anchors, local=True)
        validate_report(thor_report, anchors, local=False)
        result["reference_checkpoint"] = {"local": "compared", "Thor": "not_requested",
            "local_inference_source_verification": "validated recorded assertion, not rehashed source files"}
        side_rows = None if sidecar is None else sidecar.get("per_sample")
        if side_rows is not None:
            require(isinstance(side_rows, list) and len(side_rows) == 8, "sidecar anchor coverage mismatch")
        for index, anchor in enumerate(anchors):
            require(anchor.get("file") == f"sample-{index:03d}.npz", "unsafe/noncanonical trace sample filename")
            inputs, input_hash = reader.npz(child_path(trace_dir, anchor["file"]), "persisted_trace_inputs")
            require(input_hash == anchor.get("sha256"), f"trace input SHA mismatch: {index}")
            validate_trace_arrays(inputs, index)
            require(anchor["source_indices"].get("history_valid") == [True] * 4, "incomplete anchor history")
            local, local_hash = reader.npz(local_dir / f"sample-{index:03d}.npz", "local_predictions")
            thor, thor_hash = reader.npz(thor_dir / f"sample-{index:03d}.npz", "thor_predictions")
            for label, values in (("local", local), ("Thor", thor)):
                allowed = RAW_KEYS | set(DECODED) | {"normalized_state"}
                if label == "local":
                    allowed.add("checkpoint_dataset_call")
                require(RAW_KEYS <= set(values) <= allowed, f"missing/unknown {label} prediction groups")
                require((set(values) & set(DECODED)) in (set(), set(DECODED)), f"missing {label} decoded groups")
                for key in RAW_KEYS | ({"checkpoint_dataset_call"} if label == "local" else set()):
                    require(key in values, f"missing {label} {key}")
                    shape(values[key], (50,128), f"{label}:{index}:{key}", np.float32)
                for key, expected in DECODED.items():
                    if key in values:
                        shape(values[key], expected, f"{label}:{index}:{key}", np.float32)
            require((set(local) & set(DECODED)) == (set(thor) & set(DECODED)), "decoded cross-device coverage mismatch")
            checks = []
            for key in sorted(RAW_KEYS):
                checks.extend(raw_groups(local[key], thor[key], f"cross_device:{key}"))
            for label, values in (("local", local), ("Thor", thor)):
                for key in ("dataset_call", "same_path_repeat"):
                    checks.extend(raw_groups(values["target_free"], values[key], f"{label}:same_device:{key}"))
            checks.extend(raw_groups(local["dataset_call"], local["checkpoint_dataset_call"], "local:checkpoint"))
            for key in DECODED:
                if key in local:
                    checks.append(compare(local[key], thor[key], f"cross_device:decoded:{key}"))
            if "motion" in local:
                # The motion transform is fixed in contract.py and has no
                # external normalization assets; hand mean/std are not here.
                for label, values in (("local", local), ("Thor", thor)):
                    decoded_motion = ((values["target_free"][:30,:64] + np.float32(1))
                                      * np.float32(31.0 / 32.0) - np.float32(1)).astype(np.float32)
                    checks.append(compare(decoded_motion, values["motion"], f"{label}:direct_vs_http:motion"))
            processor_hashes = {}
            processors = []
            for label, root in (("local", local_dir), ("Thor", thor_dir)):
                values, digest = reader.npz(root / f"processor-{index:03d}.npz", f"{label}_processor_inputs")
                processor_hashes[label] = digest
                native = {k[7:]: v for k, v in values.items() if k.startswith("native_")}
                adapter = {k[8:]: v for k, v in values.items() if k.startswith("adapter_")}
                require(PROCESSOR_REQUIRED <= set(native) == set(adapter)
                        and len(values) == len(native) + len(adapter), "missing/unknown processor tensor groups")
                for key in native:
                    checks.append(compare(native[key], adapter[key], f"{label}:processor:{key}"))
                processors.append(values)
            require(set(processors[0]) == set(processors[1]), "cross-device processor key mismatch")
            for key in processors[0]:
                checks.append(compare(processors[0][key], processors[1][key], f"cross_device:processor:{key}"))
            side_row = None if side_rows is None else side_rows[index]
            if side_row is not None:
                require(isinstance(side_row, dict) and side_row.get("source_indices") == anchor["source_indices"],
                        "sidecar anchor identity mismatch")
                if "input_file" in side_row:
                    _, digest = reader.npz(child_path(thor_dir, side_row["input_file"]), "Thor_persisted_inputs")
                    require(digest == input_hash, "Thor persisted input SHA mismatch")
            state = thor.get("normalized_state")
            if side_row is not None and "normalized_state_file" in side_row:
                values, _ = reader.npz(child_path(thor_dir, side_row["normalized_state_file"]), "Thor_normalized_state")
                require(set(values) == {"normalized_state"}, "unknown normalized-state evidence groups")
                if state is not None:
                    require(np.array_equal(state, values["normalized_state"]), "conflicting Thor state evidence")
                state = values["normalized_state"]
            require(state is not None, f"missing persisted Thor normalized state: {index}")
            shape(state, (4,64), f"Thor:{index}:normalized_state", np.float32)
            checks.append(compare(inputs["expected_state"], state, "Thor:normalized_state", atol=1e-6))
            if "normalized_state" in local:
                shape(local["normalized_state"], (4,64), "local:normalized_state", np.float32)
                checks.append(compare(inputs["expected_state"], local["normalized_state"], "local:normalized_state", atol=1e-6))
            result["samples"].append({"index": index, "source_indices": anchor["source_indices"],
                "input_sha256": input_hash, "local_prediction_sha256": local_hash,
                "thor_prediction_sha256": thor_hash, "processor_sha256": processor_hashes,
                "decoded_outputs_present": bool(set(local) & set(DECODED)),
                "checks": checks, "passed": all(x["passed"] for x in checks)})
        result["passed"] = all(x["passed"] for x in result["samples"])
        differences = [x for s in result["samples"] for x in s["checks"] if not x["numerically_equal"]]
        result["numerical_summary"] = {"anchors_checked": len(result["samples"]),
            "comparisons": sum(len(s["checks"]) for s in result["samples"]),
            "nonidentical_comparisons": len(differences),
            "failed_comparisons": sum(not x["passed"] for s in result["samples"] for x in s["checks"]),
            "max_observed_abs": max((x["max_abs"] for s in result["samples"] for x in s["checks"]), default=0),
            "conclusion": "numerically equal" if not differences else "numerical differences observed; frozen thresholds unchanged"}
        if not result["passed"]:
            result["errors"].append("persisted numerical comparisons failed frozen protocol thresholds")
    except (EvidenceError, KeyError, TypeError, OSError, AttributeError) as exc:
        result["errors"].append(f"{type(exc).__name__}: {exc}")
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    for flag in ("protocol", "protocol-receipt", "trace", "local-parity", "thor-parity", "output"):
        parser.add_argument("--" + flag, type=Path, required=True)
    parser.add_argument("--thor-sidecar", type=Path)
    args = parser.parse_args(argv)
    try:
        output = safe_path(args.output, new=True)
        roots = [safe_path(p, directory=True) for p in (args.trace, args.local_parity, args.thor_parity)]
        files = [safe_path(args.protocol), safe_path(args.protocol_receipt)]
        if args.thor_sidecar is not None:
            files.append(safe_path(args.thor_sidecar))
        require(all(output != p and output not in p.parents and p not in output.parents for p in roots),
                "output must be separate from all evidence directories")
        require(all(output not in p.parents for p in files), "output contains input evidence")
        output.mkdir(parents=True, exist_ok=False)
    except (EvidenceError, OSError) as exc:
        parser.error(str(exc))
    result = verify(args.protocol, args.protocol_receipt, args.trace, args.local_parity, args.thor_parity,
                    thor_sidecar=args.thor_sidecar)
    with (output / "result.json").open("x") as handle:
        json.dump(result, handle, indent=2, allow_nan=False)
        handle.write("\n")
    print(json.dumps({"passed": result["passed"], "anchors_checked": len(result["samples"]),
                      "errors": result["errors"], "result": str(output / "result.json")}, allow_nan=False))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
