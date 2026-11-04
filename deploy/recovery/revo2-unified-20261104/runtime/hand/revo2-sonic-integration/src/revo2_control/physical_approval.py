"""Immutable approval artifact for evidence-bound physical skeleton control."""

from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import re
import stat
from typing import Any, Mapping

from .sonic_contract import CANONICAL_SIDE_ORDER


PHYSICAL_APPROVAL_SCHEMA = "revo2.physical_approval.v3"
PHYSICAL_APPROVAL_VERSION = 3
PHYSICAL_APPROVAL_STATEMENT = (
    "I approve this evidence-bound configuration for the listed physical topology."
)
_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}\Z")
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_COMMIT = re.compile(r"[0-9a-f]{40}\Z")


class PhysicalApprovalError(ValueError):
    """An approval artifact is malformed, mutable, or not evidence-bound."""


def _mapping(value: Any, path: str) -> dict[str, Any]:
    if type(value) is not dict:
        raise PhysicalApprovalError(f"{path} must be a JSON object")
    return value


def _exact(value: Mapping[str, Any], expected: set[str], path: str) -> None:
    if set(value) != expected:
        raise PhysicalApprovalError(
            f"{path} fields mismatch: "
            f"missing={sorted(expected - set(value))}, "
            f"unknown={sorted(set(value) - expected)}"
        )


def _text(value: Any, path: str) -> str:
    if type(value) is not str or not value or "\x00" in value:
        raise PhysicalApprovalError(f"{path} must be a non-empty string")
    return value


def _sha256(value: Any, path: str) -> str:
    text = _text(value, path)
    if not _SHA256.fullmatch(text):
        raise PhysicalApprovalError(f"{path} must be a lowercase SHA-256")
    return text


def _absolute(value: Any, path: str) -> str:
    text = _text(value, path)
    target = Path(text)
    if not target.is_absolute() or ".." in target.parts:
        raise PhysicalApprovalError(f"{path} must be absolute without '..'")
    return text


def canonical_physical_approval_bytes(value: Mapping[str, Any]) -> bytes:
    try:
        return (
            json.dumps(
                dict(value),
                allow_nan=False,
                ensure_ascii=True,
                sort_keys=True,
                separators=(",", ":"),
            )
            + "\n"
        ).encode("ascii")
    except (TypeError, ValueError, UnicodeEncodeError) as exc:
        raise PhysicalApprovalError(
            f"physical approval is not canonical JSON: {exc}"
        ) from exc


def validate_physical_approval(value: Any) -> dict[str, Any]:
    document = _mapping(value, "approval")
    _exact(
        document,
        {
            "schema",
            "version",
            "approved",
            "approval_id",
            "issued_at_utc",
            "approver",
            "active_sides",
            "code",
            "skeleton",
            "hands",
            "commissioning",
        },
        "approval",
    )
    if document["schema"] != PHYSICAL_APPROVAL_SCHEMA:
        raise PhysicalApprovalError("approval.schema is unsupported")
    if (
        type(document["version"]) is not int
        or document["version"] != PHYSICAL_APPROVAL_VERSION
    ):
        raise PhysicalApprovalError("approval.version is unsupported")
    if document["approved"] is not True:
        raise PhysicalApprovalError("approval.approved must be exactly true")
    approval_id = _text(document["approval_id"], "approval.approval_id")
    if not _IDENTIFIER.fullmatch(approval_id):
        raise PhysicalApprovalError("approval.approval_id is invalid")
    issued_at = _text(document["issued_at_utc"], "approval.issued_at_utc")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", issued_at):
        raise PhysicalApprovalError(
            "approval.issued_at_utc must use YYYY-MM-DDTHH:MM:SSZ"
        )
    approver = _mapping(document["approver"], "approval.approver")
    _exact(approver, {"name", "role", "statement"}, "approval.approver")
    _text(approver["name"], "approval.approver.name")
    _text(approver["role"], "approval.approver.role")
    if approver["statement"] != PHYSICAL_APPROVAL_STATEMENT:
        raise PhysicalApprovalError(
            "approval.approver.statement is not the required explicit statement"
        )
    sides = document["active_sides"]
    if type(sides) is not list or not sides:
        raise PhysicalApprovalError("approval.active_sides must be a non-empty list")
    canonical = [side for side in CANONICAL_SIDE_ORDER if side in sides]
    if sides != canonical or len(set(sides)) != len(sides):
        raise PhysicalApprovalError(
            "approval.active_sides must be a canonical unique subset"
        )
    code = _mapping(document["code"], "approval.code")
    _exact(code, {"sonic_commit", "revo2_commit"}, "approval.code")
    for key in ("sonic_commit", "revo2_commit"):
        if type(code[key]) is not str or not _COMMIT.fullmatch(code[key]):
            raise PhysicalApprovalError(f"approval.code.{key} is invalid")
    skeleton = _mapping(document["skeleton"], "approval.skeleton")
    _exact(
        skeleton,
        {
            "capture_tree_sha256",
            "bundle_tree_sha256",
            "strict_identity_sha256",
        },
        "approval.skeleton",
    )
    for key in skeleton:
        _sha256(skeleton[key], f"approval.skeleton.{key}")
    hands = _mapping(document["hands"], "approval.hands")
    _exact(hands, set(sides), "approval.hands")
    for side in sides:
        hand = _mapping(hands[side], f"approval.hands.{side}")
        _exact(
            hand,
            {
                "hand_serial",
                "hardware_type",
                "baudrate",
                "slave_id",
                "adapter_serial",
                "adapter_id_path",
                "adapter_vid",
                "adapter_pid",
            },
            f"approval.hands.{side}",
        )
        _text(hand["hand_serial"], f"approval.hands.{side}.hand_serial")
        _text(hand["hardware_type"], f"approval.hands.{side}.hardware_type")
        for key in ("adapter_serial", "adapter_id_path"):
            if type(hand[key]) is not str:
                raise PhysicalApprovalError(
                    f"approval.hands.{side}.{key} must be a string"
                )
        if not hand["adapter_serial"] and not hand["adapter_id_path"]:
            raise PhysicalApprovalError(
                f"approval.hands.{side} lacks a stable adapter identity"
            )
        for key in ("adapter_vid", "adapter_pid"):
            if (
                type(hand[key]) is not str
                or not re.fullmatch(r"[0-9a-f]{4}", hand[key])
            ):
                raise PhysicalApprovalError(
                    f"approval.hands.{side}.{key} must be four lowercase hex digits"
                )
        if type(hand["baudrate"]) is not int or hand["baudrate"] != 460800:
            raise PhysicalApprovalError(
                f"approval.hands.{side}.baudrate must be 460800"
            )
        if (
            type(hand["slave_id"]) is not int
            or not 1 <= hand["slave_id"] <= 247
        ):
            raise PhysicalApprovalError(
                f"approval.hands.{side}.slave_id is invalid"
            )
    commissioning = _mapping(
        document["commissioning"], "approval.commissioning"
    )
    _exact(commissioning, set(sides), "approval.commissioning")
    for side in sides:
        evidence = _mapping(
            commissioning[side], f"approval.commissioning.{side}"
        )
        _exact(
            evidence,
            {
                "summary_path",
                "summary_sha256",
                "evidence_path",
                "evidence_sha256",
                "config_path",
                "config_sha256",
                "passed",
            },
            f"approval.commissioning.{side}",
        )
        for key in ("summary_path", "evidence_path", "config_path"):
            _absolute(
                evidence[key],
                f"approval.commissioning.{side}.{key}",
            )
        for key in ("summary_sha256", "evidence_sha256", "config_sha256"):
            _sha256(
                evidence[key],
                f"approval.commissioning.{side}.{key}",
            )
        if evidence["passed"] is not True:
            raise PhysicalApprovalError(
                f"approval.commissioning.{side}.passed must be exactly true"
            )
    return deepcopy(document)


def load_physical_approval(
    path: str | os.PathLike[str], *, expected_sha256: str
) -> dict[str, Any]:
    if type(expected_sha256) is not str or not _SHA256.fullmatch(expected_sha256):
        raise PhysicalApprovalError("expected_sha256 is invalid")
    target = Path(path)
    if not target.is_absolute() or ".." in target.parts:
        raise PhysicalApprovalError(
            "physical approval path must be absolute without '..'"
        )
    expected_uid = os.geteuid()
    try:
        parent = target.parent.lstat()
        metadata = target.lstat()
    except OSError as exc:
        raise PhysicalApprovalError(
            f"cannot inspect physical approval: {exc}"
        ) from exc
    if (
        not stat.S_ISDIR(parent.st_mode)
        or parent.st_uid != expected_uid
        or stat.S_IMODE(parent.st_mode) != 0o700
    ):
        raise PhysicalApprovalError(
            "physical approval parent must be owner-owned mode 0700"
        )
    if (
        stat.S_ISLNK(metadata.st_mode)
        or not stat.S_ISREG(metadata.st_mode)
        or metadata.st_uid != expected_uid
        or stat.S_IMODE(metadata.st_mode) != 0o600
    ):
        raise PhysicalApprovalError(
            "physical approval must be owner-owned regular mode 0600"
        )
    if metadata.st_size > 64 * 1024:
        raise PhysicalApprovalError("physical approval exceeds 64 KiB")
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    descriptor = None
    try:
        descriptor = os.open(target, flags)
        opened = os.fstat(descriptor)
        if (
            (opened.st_dev, opened.st_ino)
            != (metadata.st_dev, metadata.st_ino)
            or stat.S_IMODE(opened.st_mode) != 0o600
        ):
            raise PhysicalApprovalError(
                "physical approval changed while opening"
            )
        chunks: list[bytes] = []
        remaining = 64 * 1024 + 1
        while remaining:
            chunk = os.read(descriptor, min(remaining, 16 * 1024))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        raw = b"".join(chunks)
        after = os.fstat(descriptor)
        if (
            after.st_size != opened.st_size
            or after.st_mtime_ns != opened.st_mtime_ns
            or after.st_ctime_ns != opened.st_ctime_ns
        ):
            raise PhysicalApprovalError(
                "physical approval changed while reading"
            )
    except OSError as exc:
        raise PhysicalApprovalError(
            f"cannot securely read physical approval: {exc}"
        ) from exc
    finally:
        if descriptor is not None:
            os.close(descriptor)
    if len(raw) > 64 * 1024:
        raise PhysicalApprovalError("physical approval exceeds 64 KiB")
    if hashlib.sha256(raw).hexdigest() != expected_sha256:
        raise PhysicalApprovalError("physical approval SHA-256 mismatch")
    try:
        value = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PhysicalApprovalError(
            f"physical approval is not valid JSON: {exc}"
        ) from exc
    if type(value) is not dict or raw != canonical_physical_approval_bytes(value):
        raise PhysicalApprovalError(
            "physical approval bytes are not canonical JSON"
        )
    return validate_physical_approval(value)


def write_physical_approval(
    path: str | os.PathLike[str], value: Mapping[str, Any]
) -> str:
    document = validate_physical_approval(dict(value))
    raw = canonical_physical_approval_bytes(document)
    target = Path(path)
    if not target.is_absolute() or ".." in target.parts:
        raise PhysicalApprovalError("approval output must be absolute without '..'")
    parent = target.parent
    metadata = parent.lstat()
    if (
        not stat.S_ISDIR(metadata.st_mode)
        or metadata.st_uid != os.geteuid()
        or stat.S_IMODE(metadata.st_mode) != 0o700
    ):
        raise PhysicalApprovalError(
            "approval output parent must be owner-owned mode 0700"
        )
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_CLOEXEC", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(target, flags, 0o600)
    try:
        os.fchmod(descriptor, 0o600)
        view = memoryview(raw)
        while view:
            written = os.write(descriptor, view)
            if written <= 0:
                raise OSError("short approval write")
            view = view[written:]
        os.fdatasync(descriptor)
    finally:
        os.close(descriptor)
    parent_descriptor = os.open(
        parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
    )
    try:
        os.fsync(parent_descriptor)
    finally:
        os.close(parent_descriptor)
    return hashlib.sha256(raw).hexdigest()


__all__ = [
    "PHYSICAL_APPROVAL_SCHEMA",
    "PHYSICAL_APPROVAL_STATEMENT",
    "PHYSICAL_APPROVAL_VERSION",
    "PhysicalApprovalError",
    "canonical_physical_approval_bytes",
    "load_physical_approval",
    "validate_physical_approval",
    "write_physical_approval",
]
