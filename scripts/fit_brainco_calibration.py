#!/usr/bin/env python3
"""Emit a ``brainco.revo2.calibration.v1`` hand calibration for the 6-DOF Revo2 hand.

Reads a strict measurement record for the hand's own SDK motor feedback
(``position_norm``, normalized ``0..1``). Both the SDK channels and the training
hand joints carry the same six names in normalized ``0..1``, so the calibration
is the identity ``feedback_matrix`` (6x6 identity) plus a zero ``feedback_bias``
consumed by ``md_wla.deploy.brainco.hand_mapping.HandMapping``.

This is a fitting/exporter only. It opens no devices, sends no robot commands,
does not contact any service, and does not mark anything "live". Output is
written only under ``experiments/``. The produced manifest is self-validated
against the exact ``brainco.revo2.calibration.v1`` contract (names, units,
schema, status, per-side device identity, rank-6 invertibility, provenance).

Exit 0: manifest written and self-validated; 2: input or fit invalid.

Input measurement record (strict JSON: no NaN/Inf, no duplicate keys)::

    {
      "schema": "brainco.revo2.measurement_record.v1",
      "sdk_channels": ["thumb_flex", "thumb_opposition", "index", "middle",
                        "ring", "pinky"],
      "training_joints": ["thumb_flex", "thumb_opposition", "index", "middle",
                          "ring", "pinky"],
      "sdk_units": "normalized_0_1",
      "training_units": "normalized_0_1",
      "sides": {
        "left":  {"device_id": "BCXTL...",
                  "samples": [{"position_norm": [6 numbers in [0,1]],
                               "joint_norm": [6 numbers in [0,1]]}, ...]},
        "right": {"device_id": "BCXTR...", "samples": [...]}
      }
    }

Every sample is one synchronous observation of a single hand: the six SDK
feedback channels and the six same-named training joints. The hand is a 6-DOF
dexterous hand and both sides are normalized ``0..1``, so the calibration is
the identity:

    joint_norm[i] = position_norm[i]      (feedback_matrix = I, feedback_bias = 0)

The recorded training values are compared with the SDK positions and the
residual is reported, but no matrix is fitted.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import re

import numpy as np

SDK_CHANNELS = ("thumb_flex", "thumb_opposition", "index", "middle", "ring", "pinky")
# 6-DOF dexterous hand: the training joints are the same six degrees of freedom.
TRAINING_JOINTS = SDK_CHANNELS
SCHEMA = "brainco.revo2.calibration.v1"
RECORD_SCHEMA = "brainco.revo2.measurement_record.v1"

MIN_SAMPLES = 1           # identity mapping; one sample is enough to check names/units
WARN_SAMPLES = 50         # warn below this; recommend sweeping the workspace
MIN_CHANNEL_RANGE = 0.3   # warn if a feedback channel is not exercised enough
MAX_FILE_BYTES = 50_000_000


class FitError(ValueError):
    pass


def _require(condition, message):
    if not condition:
        raise FitError(message)


def _digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _regular_bytes(path: Path) -> bytes:
    path = Path(path).absolute()
    _require(path.is_file(), f"not a regular file: {path}")
    raw = path.read_bytes()
    _require(len(raw) <= MAX_FILE_BYTES, f"input too large: {path}")
    return raw


def _no_duplicates(pairs):
    result = {}
    for key, value in pairs:
        _require(key not in result, f"duplicate JSON key: {key}")
        result[key] = value
    return result


def _decode_json(raw: bytes) -> object:
    def reject_constant(value):
        raise FitError(f"non-finite JSON constant: {value}")

    def finite_float(value):
        number = float(value)
        _require(math.isfinite(number), "non-finite JSON number")
        return number

    return json.loads(raw, object_pairs_hook=_no_duplicates,
                      parse_constant=reject_constant, parse_float=finite_float)


def _float64_row(value, size, label):
    _require(type(value) in (list, tuple), f"{label} must be a list")
    _require(len(value) == size, f"{label} must have {size} values")
    out = []
    for index, item in enumerate(value):
        _require(type(item) in (int, float), f"{label}[{index}] must be a number")
        number = float(item)
        _require(math.isfinite(number), f"{label}[{index}] must be finite")
        out.append(number)
    return out


def _parse_record(raw: bytes, sha256: str) -> dict:
    record = _decode_json(raw)
    _require(isinstance(record, dict), "measurement record must be a JSON object")
    _require(record.get("schema") == RECORD_SCHEMA, "unsupported measurement record schema")
    _require(tuple(record.get("sdk_channels", ())) == SDK_CHANNELS, "sdk_channels mismatch")
    _require(tuple(record.get("training_joints", ())) == TRAINING_JOINTS, "training_joints mismatch")
    _require(record.get("sdk_units") == "normalized_0_1", "sdk_units must be normalized_0_1")
    _require(record.get("training_units") == "normalized_0_1", "training_units must be normalized_0_1")
    sides = record.get("sides")
    _require(isinstance(sides, dict) and set(sides) == {"left", "right"},
             "sides must identify exactly left and right")
    for side in ("left", "right"):
        entry = sides[side]
        _require(isinstance(entry, dict), f"{side} side must be an object")
        device_id = entry.get("device_id")
        _require(type(device_id) is str and device_id, f"{side} device_id must be nonempty str")
        samples = entry.get("samples")
        _require(type(samples) is list and samples, f"{side} samples must be nonempty")
        parsed = []
        for index, sample in enumerate(samples):
            _require(isinstance(sample, dict), f"{side} sample {index} must be an object")
            position_norm = _float64_row(sample.get("position_norm"), 6, f"{side} sample {index} position_norm")
            joint_norm = _float64_row(sample.get("joint_norm"), 6, f"{side} sample {index} joint_norm")
            _require(all(0.0 <= v <= 1.0 for v in position_norm),
                     f"{side} sample {index} position_norm must be in [0,1]")
            _require(all(0.0 <= v <= 1.0 for v in joint_norm),
                     f"{side} sample {index} joint_norm must be in [0,1]")
            parsed.append((position_norm, joint_norm))
        _require(len(parsed) >= MIN_SAMPLES,
                 f"{side} needs at least {MIN_SAMPLES} samples, got {len(parsed)}")
        entry["samples"] = parsed
    _require(sides["left"]["device_id"] != sides["right"]["device_id"],
             "left and right device_id must differ")
    record["_sha256"] = sha256
    return record


def _fit_side(entry) -> dict:
    samples = entry["samples"]
    positions = np.asarray([p for p, _ in samples], dtype=np.float64)
    joints = np.asarray([q for _, q in samples], dtype=np.float64)
    count = positions.shape[0]

    # 6-DOF hand, identical normalized channel names on both sides: the
    # calibration is the identity. Recorded training values must equal the SDK
    # positions; any residual is reported but never absorbed by a fitted matrix.
    matrix = np.eye(6, dtype=np.float64)
    bias = np.zeros(6, dtype=np.float64)

    residual = joints - positions
    rmse = np.sqrt(np.mean(residual ** 2, axis=0))
    max_abs = float(np.max(np.abs(residual)))
    ss_res = np.sum(residual ** 2, axis=0)
    ss_tot = np.sum((joints - joints.mean(axis=0)) ** 2, axis=0)
    r2 = [float(1.0 - res / tot) if tot > 0.0 else None for res, tot in zip(ss_res, ss_tot)]

    rank = 6
    condition = 1.0

    channel_ranges = (positions.max(axis=0) - positions.min(axis=0)).tolist()

    warnings = []
    if count < WARN_SAMPLES:
        warnings.append(f"only {count} samples; recommend >= {WARN_SAMPLES} sweeping the workspace")
    if min(channel_ranges) < MIN_CHANNEL_RANGE:
        warnings.append(f"some feedback channel range < {MIN_CHANNEL_RANGE}; identity mapping may be unverified")

    return dict(device_id=entry["device_id"], sample_count=count, rank=rank,
                condition=condition, matrix=matrix, bias=bias,
                rmse=rmse.tolist(), r2=r2, max_abs_error=max_abs,
                channel_ranges=channel_ranges,
                inverse_violations=0, warnings=warnings)


def _canonical_json(value) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _build_manifest(record, left_fit, right_fit, status, provenance) -> dict:
    sides = {
        "left": {"device_id": left_fit["device_id"],
                 "feedback_matrix": left_fit["matrix"].tolist(),
                 "feedback_bias": left_fit["bias"].tolist()},
        "right": {"device_id": right_fit["device_id"],
                  "feedback_matrix": right_fit["matrix"].tolist(),
                  "feedback_bias": right_fit["bias"].tolist()},
    }
    manifest = {
        "schema": SCHEMA,
        "sdk_channels": list(SDK_CHANNELS),
        "training_joints": list(TRAINING_JOINTS),
        "sdk_units": "normalized_0_1",
        "training_units": "normalized_0_1",
        "status": status,
        "sides": sides,
    }
    if status == "physical_verified":
        manifest["provenance"] = provenance
    return manifest


def _validate_manifest(manifest) -> None:
    """Mirror HandMapping.from_manifest so the caller knows it round-trips."""
    if (manifest.get("schema") != SCHEMA
            or tuple(manifest.get("sdk_channels", ())) != SDK_CHANNELS
            or tuple(manifest.get("training_joints", ())) != TRAINING_JOINTS
            or manifest.get("sdk_units") != "normalized_0_1"
            or manifest.get("training_units") != "normalized_0_1"):
        raise FitError("manifest names, units or schema differ from the contract")
    if manifest.get("status") not in {"synthetic", "physical_verified"}:
        raise FitError("manifest status must be synthetic or physical_verified")
    sides = manifest.get("sides", {})
    if set(sides) != {"left", "right"}:
        raise FitError("manifest must identify both physical sides")
    for side in ("left", "right"):
        values = sides[side]
        if type(values.get("device_id")) is not str or not values["device_id"]:
            raise FitError(f"{side} device_id must be nonempty str")
        matrix = np.asarray(values["feedback_matrix"], dtype=np.float64)
        bias = np.asarray(values["feedback_bias"], dtype=np.float64)
        if matrix.shape != (6, 6) or bias.shape != (6,):
            raise FitError(f"{side} matrix/bias shape differs")
        if not np.isfinite(matrix).all() or not np.isfinite(bias).all():
            raise FitError(f"{side} matrix/bias must be finite")
        if np.linalg.matrix_rank(matrix) != 6:
            raise FitError(f"{side} matrix is not invertible")
    if manifest.get("status") == "physical_verified":
        provenance = manifest.get("provenance", {})
        hashes = ("sdk_revision", "collection_urdf_sha256", "measurement_record_sha256")
        for key in hashes:
            value = str(provenance.get(key, ""))
            width = 40 if key == "sdk_revision" else 64
            if re.fullmatch(r"[0-9a-f]{%d}" % width, value) is None:
                raise FitError(f"provenance {key} must be a {width}-hex string")
        expected = {side: list(TRAINING_JOINTS) for side in ("left", "right")}
        if provenance.get("verified_training_joints") != expected:
            raise FitError("provenance verified_training_joints mismatch")
        if type(provenance.get("verifier")) is not str or not provenance["verifier"]:
            raise FitError("provenance verifier must be nonempty")
        if sides["left"]["device_id"] == sides["right"]["device_id"]:
            raise FitError("left and right device_id must differ")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--measurement-record", type=Path, required=True,
                        help="strict measurement record JSON (schema brainco.revo2.measurement_record.v1)")
    parser.add_argument("--status", choices=("synthetic", "physical_verified"), required=True,
                        help="synthetic = clearly-labelled diagnostic only; physical_verified = measured provenance")
    parser.add_argument("--sdk-revision", default="", help="40-hex SDK revision (required for physical_verified)")
    parser.add_argument("--collection-urdf-sha256", default="", help="64-hex URDF used during collection (required for physical_verified)")
    parser.add_argument("--verifier", default="", help="verifier name (required for physical_verified)")
    parser.add_argument("--output", type=Path, required=True, help="fresh output directory under experiments/")
    args = parser.parse_args(argv)

    output = Path(args.output).absolute()
    _require("experiments" in output.parts, "output must be under experiments/")
    _require(not output.exists(), "output directory already exists; choose a fresh attempt")
    output.mkdir(parents=True, exist_ok=False)

    try:
        raw = _regular_bytes(args.measurement_record)
        record = _parse_record(raw, _digest(raw))

        if args.status == "physical_verified":
            _require(re.fullmatch(r"[0-9a-f]{40}", args.sdk_revision),
                     "--sdk-revision must be a 40-hex string for physical_verified")
            _require(re.fullmatch(r"[0-9a-f]{64}", args.collection_urdf_sha256),
                     "--collection-urdf-sha256 must be a 64-hex string for physical_verified")
            _require(bool(args.verifier.strip()), "--verifier must be nonempty for physical_verified")

        left_fit = _fit_side(record["sides"]["left"])
        right_fit = _fit_side(record["sides"]["right"])

        provenance = None
        if args.status == "physical_verified":
            provenance = {
                "sdk_revision": args.sdk_revision.lower(),
                "collection_urdf_sha256": args.collection_urdf_sha256.lower(),
                "measurement_record_sha256": record["_sha256"],
                "verified_training_joints": {side: list(TRAINING_JOINTS)
                                             for side in ("left", "right")},
                "verifier": args.verifier.strip(),
            }

        manifest = _build_manifest(record, left_fit, right_fit, args.status, provenance)
        _validate_manifest(manifest)
        calibration_id = _digest(_canonical_json(manifest).encode())

        report = dict(
            schema="md_wla_brainco.hand_calibration_fit.v1",
            status=args.status,
            calibration_id=calibration_id,
            measurement_record_sha256=record["_sha256"],
            physical_control_ready=False,
            robot_commands_sent=0, devices_opened=False, services_changed=False,
            left=dict(sample_count=left_fit["sample_count"], rank=left_fit["rank"],
                      condition=left_fit["condition"], rmse=left_fit["rmse"],
                      r2=left_fit["r2"], max_abs_error=left_fit["max_abs_error"],
                      channel_ranges=left_fit["channel_ranges"],
                      inverse_violations=left_fit["inverse_violations"],
                      warnings=left_fit["warnings"]),
            right=dict(sample_count=right_fit["sample_count"], rank=right_fit["rank"],
                       condition=right_fit["condition"], rmse=right_fit["rmse"],
                       r2=right_fit["r2"], max_abs_error=right_fit["max_abs_error"],
                       channel_ranges=right_fit["channel_ranges"],
                       inverse_violations=right_fit["inverse_violations"],
                       warnings=right_fit["warnings"]),
        )
        (output / "manifest.json").write_text(
            json.dumps(manifest, indent=2, allow_nan=False) + "\n")
        (output / "fit_report.json").write_text(
            json.dumps(report, indent=2, allow_nan=False) + "\n")
    except (FitError, OSError, ValueError, KeyError, TypeError, json.JSONDecodeError) as error:
        report = dict(schema="md_wla_brainco.hand_calibration_fit.v1",
                      status=args.status, ok=False,
                      physical_control_ready=False, robot_commands_sent=0,
                      devices_opened=False, services_changed=False,
                      error=f"{type(error).__name__}: {error}")
        (output / "fit_report.json").write_text(
            json.dumps(report, indent=2, allow_nan=False) + "\n")
        print(f"FIT FAILED: {error}")
        return 2

    print(f"calibration_id: {calibration_id}")
    print(f"status: {args.status}")
    for side in ("left", "right"):
        fit = report[side]
        print(f"{side}: n={fit['sample_count']} rank={fit['rank']} "
              f"cond={fit['condition']:.3g} max_abs_err={fit['max_abs_error']:.3g} "
              f"rmse={[round(v, 6) for v in fit['rmse']]}")
        for warning in fit["warnings"]:
            print(f"  warn[{side}]: {warning}")
    print(f"wrote manifest.json + fit_report.json under {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
