"""JSON persistence for :mod:`revo2_control.hand_calibration`."""
from __future__ import annotations

import json
import math
import os
import tempfile

from .hand_calibration_constants import (
    CURRENT_SDK_POSITION_SIGNAL_VERSION,
    CURRENT_SIGNAL_VERSION,
    _MIN_THUMB_OPP_SWING_RAD,
)
from .hand_calibration_model import HandCalibration
from .hand_calibration_thumb import (
    _invalidate_thumb_bend,
    _invalidate_thumb_opposition,
    _sanitize_current_signal_calibration,
)


def default_calibration_path(side: str = "right") -> str:
    """Per-user calibration path shared across repo checkouts."""
    return os.path.join(
        os.path.expanduser("~"), ".config", "revo2",
        f"calibration_{side}.json")


def _serialize_palm_basis(pb):
    if pb is None:
        return None
    out = {
        "palm_normal": list(pb["palm_normal"]),
        "up": list(pb["up"]),
        "lateral": list(pb["lateral"]),
        "rms_coplanarity_err": float(pb.get("rms_coplanarity_err", 0.0)),
        "wrist_off_identity_rad": float(pb.get("wrist_off_identity_rad", 0.0)),
    }
    if pb.get("source") is not None:
        out["source"] = str(pb["source"])
    return out


def _deserialize_palm_basis(d):
    if d is None:
        return None
    out = {
        "palm_normal": tuple(float(x) for x in d["palm_normal"]),
        "up": tuple(float(x) for x in d["up"]),
        "lateral": tuple(float(x) for x in d["lateral"]),
        "rms_coplanarity_err": float(d.get("rms_coplanarity_err", 0.0)),
        "wrist_off_identity_rad": float(d.get("wrist_off_identity_rad", 0.0)),
    }
    if d.get("source") is not None:
        out["source"] = str(d["source"])
    return out


def _serialize_vec3(v):
    if v is None:
        return None
    return [float(v[0]), float(v[1]), float(v[2])]


def _deserialize_vec3(v):
    if v is None:
        return None
    return (float(v[0]), float(v[1]), float(v[2]))


def _calibration_to_dict(c: HandCalibration) -> dict:
    return {
        "side": c.side,
        "signal_version": c.signal_version,
        "sdk_position_signal_version": c.sdk_position_signal_version,
        "has_rest": c._has_rest,
        "has_full_opposition": c._has_full_opposition,
        "has_full_fist": c._has_full_fist,
        "has_thumb_bend": c._has_thumb_bend,
        "has_sdk_position_rest": c._has_sdk_position_rest,
        "has_sdk_position_full_opposition": c._has_sdk_position_full_opposition,
        "palm_basis": _serialize_palm_basis(c.palm_basis),
        "rest_quats": [list(q) for q in c.rest_quats],
        "rest_az_rad": c.rest_az_rad,
        "full_opp_az_rad": c.full_opp_az_rad,
        "gain": c.gain,
        "finger_zero_rad": dict(c.finger_zero_rad),
        "finger_full_rad": dict(c.finger_full_rad),
        "thumb_rel_zero_vec": _serialize_vec3(c.thumb_rel_zero_vec),
        "thumb_opp_axis": _serialize_vec3(c.thumb_opp_axis),
        "thumb_opp_full_vec": _serialize_vec3(c.thumb_opp_full_vec),
        "thumb_flex_full_vec": _serialize_vec3(c.thumb_flex_full_vec),
        "thumb_bend_full_vec": _serialize_vec3(c.thumb_bend_full_vec),
        "thumb_flex_axis": _serialize_vec3(c.thumb_flex_axis),
        "thumb_flex_full_rad": c.thumb_flex_full_rad,
        "thumb_tip_rest_vec": _serialize_vec3(c.thumb_tip_rest_vec),
        "thumb_tip_full_opp_vec": _serialize_vec3(c.thumb_tip_full_opp_vec),
        "thumb_tip_full_bend_vec": _serialize_vec3(c.thumb_tip_full_bend_vec),
        "thumb_tip_full_bend_az_rad": c.thumb_tip_full_bend_az_rad,
        "thumb_task_flex_axis": _serialize_vec3(c.thumb_task_flex_axis),
        "thumb_task_flex_full_span": c.thumb_task_flex_full_span,
        "pinch_ref_d": c.pinch_ref_d,
        "has_pinch": c._has_pinch,
        "sdk_position_rest_az_rad": c.sdk_position_rest_az_rad,
        "sdk_position_full_opp_az_rad": c.sdk_position_full_opp_az_rad,
        "sdk_position_finger_zero_rad": dict(c.sdk_position_finger_zero_rad),
        "sdk_position_finger_full_rad": dict(c.sdk_position_finger_full_rad),
    }


def _load_core_calibration_fields(c: HandCalibration, d: dict,
                                  loaded_version: int) -> None:
    c.signal_version = loaded_version
    c.rest_quats = [tuple(float(x) for x in q) for q in d.get("rest_quats", [])]
    c.rest_az_rad = float(d.get("rest_az_rad", 0.0))
    c.full_opp_az_rad = float(d.get("full_opp_az_rad", 0.0))
    c.gain = float(d.get("gain", 0.0))
    c.finger_zero_rad = {
        str(k): float(v) for k, v in d.get("finger_zero_rad", {}).items()
    }
    c.finger_full_rad = {
        str(k): float(v) for k, v in d.get("finger_full_rad", {}).items()
    }
    c._has_rest = bool(d.get("has_rest", False))
    c._has_full_opposition = bool(d.get("has_full_opposition", False))
    c._has_full_fist = bool(d.get("has_full_fist", False))
    c._has_thumb_bend = bool(d.get("has_thumb_bend", False))
    c.pinch_ref_d = float(d.get("pinch_ref_d", 0.0))
    c._has_pinch = bool(d.get("has_pinch", False))
    c.palm_basis = _deserialize_palm_basis(d.get("palm_basis"))


def _load_thumb_calibration_fields(c: HandCalibration, d: dict) -> None:
    c.thumb_rel_zero_vec = _deserialize_vec3(d.get("thumb_rel_zero_vec"))
    c.thumb_opp_axis = _deserialize_vec3(d.get("thumb_opp_axis"))
    c.thumb_opp_full_vec = _deserialize_vec3(d.get("thumb_opp_full_vec"))
    c.thumb_flex_full_vec = _deserialize_vec3(d.get("thumb_flex_full_vec"))
    c.thumb_bend_full_vec = _deserialize_vec3(d.get("thumb_bend_full_vec"))
    c.thumb_flex_axis = _deserialize_vec3(d.get("thumb_flex_axis"))
    c.thumb_flex_full_rad = float(d.get("thumb_flex_full_rad", 0.0))
    c.thumb_tip_rest_vec = _deserialize_vec3(d.get("thumb_tip_rest_vec"))
    c.thumb_tip_full_opp_vec = _deserialize_vec3(d.get("thumb_tip_full_opp_vec"))
    c.thumb_tip_full_bend_vec = _deserialize_vec3(
        d.get("thumb_tip_full_bend_vec"))
    c.thumb_tip_full_bend_az_rad = float(
        d.get("thumb_tip_full_bend_az_rad", 0.0))
    c.thumb_task_flex_axis = _deserialize_vec3(d.get("thumb_task_flex_axis"))
    c.thumb_task_flex_full_span = float(
        d.get("thumb_task_flex_full_span", 0.0))


def _load_sdk_position_fields(c: HandCalibration, d: dict) -> None:
    # Files written before the canonical left/right convention are SDK signal
    # v1.  The side-specific migration below decides which anchors remain
    # compatible; do not silently default a missing field to current.
    c.sdk_position_signal_version = int(
        d.get("sdk_position_signal_version", 1))
    c.sdk_position_rest_az_rad = float(
        d.get("sdk_position_rest_az_rad", 0.0))
    c.sdk_position_full_opp_az_rad = float(
        d.get("sdk_position_full_opp_az_rad", 0.0))
    c.sdk_position_finger_zero_rad = {
        str(k): float(v)
        for k, v in d.get("sdk_position_finger_zero_rad", {}).items()
    }
    c.sdk_position_finger_full_rad = {
        str(k): float(v)
        for k, v in d.get("sdk_position_finger_full_rad", {}).items()
    }
    if "has_sdk_position_rest" in d:
        c._has_sdk_position_rest = bool(d.get("has_sdk_position_rest", False))
    else:
        c._has_sdk_position_rest = bool(
            c._has_rest
            and c.sdk_position_finger_zero_rad
            and math.isfinite(c.sdk_position_rest_az_rad)
        )
    if "has_sdk_position_full_opposition" in d:
        c._has_sdk_position_full_opposition = bool(
            d.get("has_sdk_position_full_opposition", False))
    else:
        c._has_sdk_position_full_opposition = bool(
            c._has_full_opposition
            and c._has_sdk_position_rest
            and math.isfinite(c.sdk_position_full_opp_az_rad)
            and abs(c.sdk_position_full_opp_az_rad
                    - c.sdk_position_rest_az_rad) >= _MIN_THUMB_OPP_SWING_RAD
        )


def _clear_sdk_position_calibration(c: HandCalibration) -> None:
    c._has_sdk_position_rest = False
    c._has_sdk_position_full_opposition = False
    c.sdk_position_rest_az_rad = 0.0
    c.sdk_position_full_opp_az_rad = 0.0
    c.sdk_position_finger_zero_rad = {}
    c.sdk_position_finger_full_rad = {}


def _migrate_sdk_position_signal(c: HandCalibration) -> None:
    loaded = c.sdk_position_signal_version
    current = CURRENT_SDK_POSITION_SIGNAL_VERSION
    if loaded == current:
        return
    # v1 -> v2 changed only the LEFT lateral/azimuth convention, with the exact
    # relation new_az = -old_az.  Migrate those two opposition anchors in place;
    # SDK curl readings and every quaternion calibration field remain valid.
    # Unknown old/future versions are fail-safe because their semantics are not
    # known to this code.
    if loaded == 1:
        if c.side == "left":
            c.sdk_position_rest_az_rad = -c.sdk_position_rest_az_rad
            c.sdk_position_full_opp_az_rad = \
                -c.sdk_position_full_opp_az_rad
    else:
        _clear_sdk_position_calibration(c)
    c.sdk_position_signal_version = current


def _migrate_v4_to_current_rest_state(c: HandCalibration) -> None:
    # v4-v7 stored signal-specific thumb/palm rest data from a previous
    # solver and often a previous glove fit.  Under v8, keeping that C/rest
    # makes the GUI claim "rest yes" while V/B/G are fitted to the wrong
    # zero.  Force live users to restart from C.  The offline diagnostic
    # fitter still accepts a base calibration explicitly and restores G/N
    # after capturing a fresh rest clip.
    c._has_rest = False
    c.rest_az_rad = 0.0
    c.palm_basis = None
    c.thumb_tip_rest_vec = None
    c.finger_zero_rad = {}
    c._has_full_fist = False
    c.finger_full_rad = {}
    c._has_sdk_position_rest = False
    c._has_sdk_position_full_opposition = False
    c.sdk_position_rest_az_rad = 0.0
    c.sdk_position_full_opp_az_rad = 0.0
    c.sdk_position_finger_zero_rad = {}
    c.sdk_position_finger_full_rad = {}
    _invalidate_thumb_opposition(c)
    _invalidate_thumb_bend(c)
    c.signal_version = CURRENT_SIGNAL_VERSION


def _drop_legacy_thumb_finger_entries(c: HandCalibration) -> None:
    # Thumb-specific finger_full_rad entries used the old thumb signal
    # (MCP-only at v1, CMC swing + MCP at v2) so they're stale; drop.
    # Long-finger entries are signal-neutral (raw _rel_bone_angle on
    # node pairs that don't touch the thumb chain) and we keep them.
    for jn in (f"{c.side}_thumb_proximal_joint",
               f"{c.side}_thumb_distal_joint"):
        c.finger_full_rad.pop(jn, None)
        c.finger_zero_rad.pop(jn, None)   # old zero had a CMC-swing term


def _migrate_pre_v4_signal_state(c: HandCalibration) -> None:
    # ANY pre-v3 capture had its thumb signal scalars measured against
    # a different axis (palm-plane azimuth at v1; identity-rig palm
    # normal at v2). Under the v3 per-user palm normal, those captured
    # rest_az / gain / per-joint full readings would point along a
    # rotated axis and produce wrong joint angles. Reset all per-
    # signal state and force the user to recapture.
    c._has_full_opposition = False
    c.gain = 0.0
    c.full_opp_az_rad = 0.0
    c._has_thumb_bend = False
    c._has_full_fist = False
    # REST itself is signal-specific: rest_az_rad was measured against the
    # PRE-v4 opposition signal family (palm-plane azimuth at v1, swing-twist
    # twist at v2/v3, all typically ~0), NOT the v4 task-space azimuth. If
    # we leave _has_rest=True with that stale rest_az_rad, a returning user
    # sees "rest yes", presses V, and capture_full_opposition fits the gain
    # against a rest that means nothing under v4 -- so a STRAIGHT hand can
    # command the metacarpal to full opposition. Invalidate rest and zero
    # its azimuth so the user is forced to re-press C under v4 math.
    c._has_rest = False
    c.rest_az_rad = 0.0
    _drop_legacy_thumb_finger_entries(c)
    # palm_basis didn't exist before v3, so it's None for pre-v3 captures.
    # The user pressing C again will populate it.
    c.palm_basis = None
    c.signal_version = CURRENT_SIGNAL_VERSION


def _migrate_loaded_calibration(c: HandCalibration, loaded_version: int) -> None:
    if loaded_version < CURRENT_SIGNAL_VERSION and loaded_version >= 4:
        _migrate_v4_to_current_rest_state(c)
    elif loaded_version < CURRENT_SIGNAL_VERSION:
        _migrate_pre_v4_signal_state(c)
    _migrate_sdk_position_signal(c)
    _sanitize_current_signal_calibration(c)


def _dict_to_calibration(d: dict, *, migrate: bool = True) -> HandCalibration:
    # Backward-compatible: missing keys (older JSON before fist support) ->
    # safe defaults; has_full_fist defaults to False and finger_full_rad
    # defaults to {} so the apply path falls through to the rest-only branch.
    c = HandCalibration(side=str(d.get("side", "right")))
    # Default to CURRENT_SIGNAL_VERSION if the field is missing -- absence
    # was the original (un-versioned) format which dates from after v1; for
    # an explicit OLDER version, invalidate per-signal state below.
    loaded_version = int(d.get("signal_version", CURRENT_SIGNAL_VERSION))
    _load_core_calibration_fields(c, d, loaded_version)
    _load_thumb_calibration_fields(c, d)
    _load_sdk_position_fields(c, d)
    if not migrate:
        return c

    _migrate_loaded_calibration(c, loaded_version)
    return c


def save_calibration(c: HandCalibration, path: str, *,
                     expected_side: str | None = None,
                     require_current_signal: bool = False) -> None:
    """Atomically persist one calibration as an owner-only JSON file.

    Existing callers keep their original two-argument behaviour. Safety-critical
    capture UIs can additionally bind the destination identity with
    ``expected_side`` and reject non-current signal documents before any path is
    touched.
    """
    if expected_side is not None:
        if expected_side not in ("left", "right"):
            raise ValueError(
                "expected_side must be 'left' or 'right', got {!r}".format(
                    expected_side))
        if c.side != expected_side:
            raise ValueError(
                "refusing to save {} calibration as {}".format(
                    c.side, expected_side))
    if require_current_signal and c.signal_version != CURRENT_SIGNAL_VERSION:
        raise ValueError(
            "refusing to save signal_version={}, expected current v{}".format(
                c.signal_version, CURRENT_SIGNAL_VERSION))

    target = os.path.abspath(path)
    parent = os.path.dirname(target)
    os.makedirs(parent, exist_ok=True)
    document = _calibration_to_dict(c)
    fd, temporary = tempfile.mkstemp(
        prefix=".{}-".format(os.path.basename(target)),
        suffix=".tmp",
        dir=parent,
    )
    try:
        with os.fdopen(fd, "w") as stream:
            json.dump(document, stream, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, target)
        # Persist the directory entry as well as the file contents. Directory
        # fsync is supported on the Linux targets used by Revo2/Orin.
        directory_fd = os.open(parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    except BaseException:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
        raise


def load_calibration(path: str, side: str = "right",
                     *, migrate: bool = True,
                     fail_soft: bool = True) -> HandCalibration:
    """Load a HandCalibration from JSON, returning a fresh object on failure."""
    if not os.path.exists(path):
        return HandCalibration(side=side)
    try:
        with open(path) as f:
            d = json.load(f)
    except (OSError, json.JSONDecodeError):
        return HandCalibration(side=side)
    try:
        return _dict_to_calibration(d, migrate=migrate)
    except (AttributeError, IndexError, KeyError, OverflowError,
            TypeError, ValueError):
        if not fail_soft:
            raise
        # GUI/replay callers are deliberately fail-soft: a syntactically valid
        # but malformed file must not prevent the live preview from starting.
        # Command sources perform their own strict identity/readiness checks.
        return HandCalibration(side=side)
