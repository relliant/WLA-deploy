#!/usr/bin/env python3
"""Build and verify the offline CPython 3.10/aarch64 G1 wheelhouse.

The target wheels are selected by pip from the official PyPI index, but every
accepted byte string is fixed by ``--require-hashes``.  Verification resolves
the same lock with ``--no-index`` so a transferred directory is proven usable
without network access before it is installed on the robot.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
from typing import Mapping, Sequence


ROOT = Path(__file__).resolve().parents[1]
LOCK = ROOT / "requirements-g1-physical-cp310-aarch64.lock"
PYPI_INDEX = "https://pypi.org/simple"
TARGET_PLATFORMS = (
    "manylinux_2_31_aarch64",
    "manylinux_2_28_aarch64",
    "manylinux_2_26_aarch64",
    "manylinux_2_17_aarch64",
    "manylinux2014_aarch64",
)
TARGET_ABIS = ("cp310", "abi3")
_SUBPROCESS_ENV_ALLOWLIST = frozenset(
    {
        "HOME",
        "LANG",
        "LC_ALL",
        "LC_CTYPE",
        "NO_PROXY",
        "PATH",
        "SSL_CERT_DIR",
        "SSL_CERT_FILE",
        "TEMP",
        "TMP",
        "TMPDIR",
        "http_proxy",
        "https_proxy",
        "no_proxy",
        "HTTP_PROXY",
        "HTTPS_PROXY",
    }
)
_LOCK_LINE = re.compile(
    r"(?P<name>[A-Za-z0-9_.-]+)==(?P<version>[A-Za-z0-9_.+-]+) "
    r"--hash=sha256:(?P<sha256>[0-9a-f]{64})\Z"
)


class WheelhouseError(RuntimeError):
    """The runtime lock or wheelhouse is incomplete or unverifiable."""


@dataclass(frozen=True, slots=True)
class Artifact:
    distribution: str
    version: str
    filename: str
    sha256: str


ARTIFACTS = (
    Artifact(
        "bc-stark-sdk",
        "2.0.2",
        "bc_stark_sdk-2.0.2-cp39-abi3-manylinux_2_31_aarch64.whl",
        "2dc22763bd1ad43c50413d5ceb69e334d1e3829378f0224ec6fe8508bfda41c2",
    ),
    Artifact(
        "msgpack",
        "1.2.1",
        "msgpack-1.2.1-cp310-cp310-manylinux2014_aarch64.manylinux_2_17_aarch64.manylinux_2_28_aarch64.whl",
        "1dabedcd0f23559f3596428c6589c1cd8c6eaed3a0d720795b07b0225d769203",
    ),
    Artifact(
        "pip",
        "26.1.1",
        "pip-26.1.1-py3-none-any.whl",
        "99cb1c2899893b075ff56e4ed0af55669a955b49ad7fb8d8603ecdaf4ed653fb",
    ),
    Artifact(
        "pyzmq",
        "27.1.0",
        "pyzmq-27.1.0-cp310-cp310-manylinux_2_26_aarch64.manylinux_2_28_aarch64.whl",
        "bf7b38f9fd7b81cb6d9391b2946382c8237fd814075c6aa9c3b746d53076023b",
    ),
)


def _normalise_distribution(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _validate_lock() -> None:
    try:
        lines = LOCK.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise WheelhouseError(f"cannot read runtime lock: {exc}") from exc
    parsed: dict[str, tuple[str, str]] = {}
    for line_number, raw_line in enumerate(lines, start=1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        match = _LOCK_LINE.fullmatch(line)
        if match is None:
            raise WheelhouseError(
                f"lock line {line_number} is not one exact version plus SHA-256"
            )
        name = _normalise_distribution(match.group("name"))
        if name in parsed:
            raise WheelhouseError(f"duplicate locked distribution {name!r}")
        parsed[name] = (match.group("version"), match.group("sha256"))

    expected = {
        _normalise_distribution(item.distribution): (item.version, item.sha256)
        for item in ARTIFACTS
    }
    if parsed != expected:
        raise WheelhouseError(
            "runtime lock does not exactly match the reviewed G1 artifacts"
        )


def _pip_download_command(
    destination: Path, *, offline_wheelhouse: Path | None = None
) -> list[str]:
    command = [
        sys.executable,
        "-I",
        "-B",
        "-m",
        "pip",
        "--isolated",
        "--disable-pip-version-check",
        "--no-input",
        "download",
        "--dest",
        str(destination),
        "--require-hashes",
        "--only-binary=:all:",
        "--implementation",
        "cp",
        "--python-version",
        "310",
    ]
    for abi in TARGET_ABIS:
        command.extend(("--abi", abi))
    for platform in TARGET_PLATFORMS:
        command.extend(("--platform", platform))
    if offline_wheelhouse is None:
        command.extend(("--index-url", PYPI_INDEX))
    else:
        command.extend(("--no-index", "--find-links", str(offline_wheelhouse)))
    command.extend(("-r", str(LOCK)))
    return command


def _pip_subprocess_environment(
    source: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Return only non-executable ambient settings needed by binary downloads.

    ``-I`` protects Python import resolution after startup, but the dynamic
    loader evaluates ``LD_*`` before Python can process that flag.  An
    allowlist also prevents pip/Python configuration variables from weakening
    the explicit command-line policy.
    """
    source = os.environ if source is None else source
    environment = {
        key: value for key, value in source.items() if key in _SUBPROCESS_ENV_ALLOWLIST
    }
    environment.update(
        {
            "PIP_DISABLE_PIP_VERSION_CHECK": "1",
            "PIP_NO_INPUT": "1",
            "PYTHONNOUSERSITE": "1",
        }
    )
    return environment


def _run_pip(command: Sequence[str]) -> None:
    try:
        subprocess.run(
            tuple(command),
            check=True,
            env=_pip_subprocess_environment(),
        )
    except (OSError, subprocess.CalledProcessError) as exc:
        raise WheelhouseError(f"pip wheelhouse resolution failed: {exc}") from exc


def _require_real_directory(path: Path, *, secure: bool) -> None:
    try:
        mode = path.lstat().st_mode
    except OSError as exc:
        raise WheelhouseError(f"cannot inspect wheelhouse {path}: {exc}") from exc
    if path.is_symlink() or not stat.S_ISDIR(mode):
        raise WheelhouseError("wheelhouse must be a real directory, not a symlink")
    if secure and mode & 0o022:
        raise WheelhouseError("wheelhouse must not be group/world writable")


def _canonical_manifest(directory: Path) -> str:
    entries = [
        (item.sha256, item.filename)
        for item in sorted(ARTIFACTS, key=lambda value: value.filename)
    ]
    entries.append((_sha256_file(LOCK), LOCK.name))
    return "".join(f"{digest}  {name}\n" for digest, name in entries)


def _verify_files(directory: Path, *, require_manifest: bool) -> None:
    _require_real_directory(directory, secure=True)
    expected_names = {item.filename for item in ARTIFACTS} | {LOCK.name}
    if require_manifest:
        expected_names.add("SHA256SUMS")
    try:
        actual_names = {entry.name for entry in directory.iterdir()}
    except OSError as exc:
        raise WheelhouseError(f"cannot list wheelhouse: {exc}") from exc
    if actual_names != expected_names:
        missing = sorted(expected_names - actual_names)
        unexpected = sorted(actual_names - expected_names)
        raise WheelhouseError(
            f"wheelhouse file set mismatch; missing={missing}, unexpected={unexpected}"
        )

    for artifact in ARTIFACTS:
        path = directory / artifact.filename
        mode = path.lstat().st_mode
        if path.is_symlink() or not stat.S_ISREG(mode):
            raise WheelhouseError(f"artifact is not a regular file: {path.name}")
        actual_hash = _sha256_file(path)
        if actual_hash != artifact.sha256:
            raise WheelhouseError(
                f"SHA-256 mismatch for {path.name}: {actual_hash}"
            )

    copied_lock = directory / LOCK.name
    mode = copied_lock.lstat().st_mode
    if copied_lock.is_symlink() or not stat.S_ISREG(mode):
        raise WheelhouseError("copied runtime lock is not a regular file")
    if copied_lock.read_bytes() != LOCK.read_bytes():
        raise WheelhouseError("copied runtime lock differs from the source lock")

    if require_manifest:
        manifest = directory / "SHA256SUMS"
        mode = manifest.lstat().st_mode
        if manifest.is_symlink() or not stat.S_ISREG(mode):
            raise WheelhouseError("SHA256SUMS is not a regular file")
        if manifest.read_text(encoding="utf-8") != _canonical_manifest(directory):
            raise WheelhouseError("SHA256SUMS is not canonical for the locked files")


def verify_wheelhouse(directory: Path, *, resolve_offline: bool = True) -> dict[str, object]:
    _validate_lock()
    directory = directory.expanduser()
    if not directory.is_absolute():
        raise WheelhouseError("wheelhouse path must be absolute")
    _verify_files(directory, require_manifest=True)
    if resolve_offline:
        with tempfile.TemporaryDirectory(prefix="revo2-wheelhouse-verify-") as temp:
            _run_pip(
                _pip_download_command(Path(temp), offline_wheelhouse=directory)
            )
    return {
        "schema": "revo2.g1_physical_wheelhouse.v1",
        "ok": True,
        "python": "cp310",
        "platform": "linux_aarch64_glibc_2_31",
        "artifacts": {
            item.distribution: {"version": item.version, "sha256": item.sha256}
            for item in ARTIFACTS
        },
    }


def download_wheelhouse(directory: Path) -> dict[str, object]:
    _validate_lock()
    directory = directory.expanduser()
    if not directory.is_absolute():
        raise WheelhouseError("output path must be absolute")
    parent = directory.parent
    _require_real_directory(parent, secure=False)
    if os.path.lexists(directory):
        raise WheelhouseError("output path already exists; choose a new directory")
    try:
        directory.mkdir(mode=0o700)
    except OSError as exc:
        raise WheelhouseError(f"cannot create output directory: {exc}") from exc

    try:
        _run_pip(_pip_download_command(directory))
        destination_lock = directory / LOCK.name
        with LOCK.open("rb") as source, destination_lock.open("xb") as destination:
            for chunk in iter(lambda: source.read(1024 * 1024), b""):
                destination.write(chunk)
        destination_lock.chmod(0o600)
        _verify_files(directory, require_manifest=False)
        manifest = directory / "SHA256SUMS"
        with manifest.open("x", encoding="utf-8", newline="\n") as handle:
            handle.write(_canonical_manifest(directory))
        manifest.chmod(0o600)
        return verify_wheelhouse(directory)
    except BaseException:
        # Preserve a failed, non-reusable directory as evidence.  A subsequent
        # build must choose a fresh output path instead of masking the failure.
        marker = directory / "INCOMPLETE"
        if not marker.exists():
            try:
                marker.write_text("wheelhouse creation did not complete\n", encoding="utf-8")
                marker.chmod(0o600)
            except OSError:
                pass
        raise


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Build or verify the locked G1 physical-agent wheelhouse"
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    download = subparsers.add_parser("download")
    download.add_argument("--out-dir", type=Path, required=True)
    verify = subparsers.add_parser("verify")
    verify.add_argument("wheelhouse", type=Path)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "download":
            packet = download_wheelhouse(args.out_dir)
        else:
            packet = verify_wheelhouse(args.wheelhouse)
    except WheelhouseError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(packet, sort_keys=True, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
