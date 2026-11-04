#!/usr/bin/env python3
"""Build and verify an immutable, locally installable Revo2 release wheel.

This script never installs into the invoking interpreter.  It builds from a
temporary ``git archive`` and verifies the result in a disposable virtualenv.
Both build and install are explicitly network-free.
"""

from __future__ import annotations

import argparse
import base64
import csv
import hashlib
import io
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tarfile
import tempfile
from typing import Any, Sequence
import venv
import zipfile

BUILD_METADATA_NAME = "revo2_build_metadata.json"
BUILD_METADATA_SCHEMA = "revo2.build_metadata.v1"
VERSION_SCHEMA = "revo2.physical_agent_version.v2"
_COMMIT_PATTERN = re.compile(r"[0-9a-f]{40}\Z")


class ReleaseWheelError(RuntimeError):
    """The release artifact or its local provenance could not be proved."""


def _run(
    command: Sequence[str],
    *,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        tuple(command),
        cwd=cwd,
        env=env,
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def _git(root: Path, *args: str) -> str:
    return _run(("git", "-C", str(root), *args)).stdout.strip()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _record_digest(payload: bytes) -> str:
    encoded = base64.urlsafe_b64encode(hashlib.sha256(payload).digest())
    return encoded.rstrip(b"=").decode()


def _exact_commit(value: Any, *, label: str) -> str:
    if type(value) is not str or _COMMIT_PATTERN.fullmatch(value) is None:
        raise ReleaseWheelError(
            f"{label} must be exactly 40 lowercase hexadecimal characters"
        )
    return value


def _repository_state(root: Path) -> tuple[str, int]:
    top_level = Path(_git(root, "rev-parse", "--show-toplevel")).resolve()
    if top_level != root.resolve():
        raise ReleaseWheelError("script must belong to the git checkout root")
    dirty = _git(root, "status", "--porcelain=v1", "--untracked-files=all")
    if dirty:
        raise ReleaseWheelError("release wheel requires a clean git checkout")
    commit = _exact_commit(_git(root, "rev-parse", "HEAD"), label="git source commit")
    timestamp_text = _git(root, "show", "-s", "--format=%ct", commit)
    try:
        timestamp = int(timestamp_text)
    except ValueError as exc:
        raise ReleaseWheelError("git commit timestamp is not an integer") from exc
    if timestamp < 315532800:  # ZIP cannot represent dates before 1980-01-01.
        timestamp = 315532800
    return commit, timestamp


def _extract_git_archive(root: Path, commit: str, destination: Path) -> None:
    archive = destination.parent / "source.tar"
    _run(
        (
            "git",
            "-C",
            str(root),
            "archive",
            "--format=tar",
            f"--output={archive}",
            commit,
        )
    )
    destination.mkdir(mode=0o700)
    with tarfile.open(archive, "r:") as handle:
        members = handle.getmembers()
        for member in members:
            path = Path(member.name)
            if path.is_absolute() or ".." in path.parts:
                raise ReleaseWheelError("git archive contains an unsafe path")
            if not (member.isdir() or member.isreg()):
                raise ReleaseWheelError(
                    "release source archive may contain only directories and "
                    "regular files"
                )
        handle.extractall(destination)


def _read_wheel_metadata(wheel: Path) -> tuple[str, dict[str, Any]]:
    if not wheel.is_file() or wheel.suffix != ".whl":
        raise ReleaseWheelError(f"not a wheel artifact: {wheel}")
    with zipfile.ZipFile(wheel) as archive:
        names = archive.namelist()
        metadata_names = [
            name for name in names if name.endswith(f".dist-info/{BUILD_METADATA_NAME}")
        ]
        if len(metadata_names) != 1:
            raise ReleaseWheelError(
                "wheel must contain exactly one build metadata file"
            )
        metadata_name = metadata_names[0]
        dist_info = metadata_name.rsplit("/", 1)[0]
        record_name = f"{dist_info}/RECORD"
        if record_name not in names:
            raise ReleaseWheelError("wheel has no RECORD")
        raw_metadata = archive.read(metadata_name)
        try:
            metadata = json.loads(raw_metadata)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ReleaseWheelError("wheel build metadata is invalid JSON") from exc
        if type(metadata) is not dict or set(metadata) != {"schema", "source_commit"}:
            raise ReleaseWheelError("wheel build metadata has unexpected fields")
        canonical = (
            json.dumps(metadata, sort_keys=True, separators=(",", ":")) + "\n"
        ).encode()
        if raw_metadata != canonical:
            raise ReleaseWheelError("wheel build metadata is not canonical JSON")
        if metadata["schema"] != BUILD_METADATA_SCHEMA:
            raise ReleaseWheelError("wheel build metadata schema is unsupported")
        record_rows = list(csv.reader(io.StringIO(archive.read(record_name).decode())))
        rows = [row for row in record_rows if row and row[0] == metadata_name]
        if len(rows) != 1 or len(rows[0]) != 3:
            raise ReleaseWheelError("build metadata has no unique RECORD row")
        expected_hash = "sha256=" + _record_digest(raw_metadata)
        if rows[0][1] != expected_hash or rows[0][2] != str(len(raw_metadata)):
            raise ReleaseWheelError("build metadata does not match its RECORD entry")
    source_commit = _exact_commit(
        metadata["source_commit"], label="wheel build metadata source_commit"
    )
    return source_commit, metadata


def verify_release_wheel(wheel: Path, expected_commit: str) -> dict[str, Any]:
    expected_commit = _exact_commit(expected_commit, label="expected_commit")
    embedded_commit, _metadata = _read_wheel_metadata(wheel)
    if embedded_commit != expected_commit:
        raise ReleaseWheelError(
            f"wheel source commit {embedded_commit!r} != expected {expected_commit!r}"
        )
    wheel_sha256 = _sha256_file(wheel)
    with tempfile.TemporaryDirectory(prefix="revo2-wheel-verify-") as temp_text:
        temp = Path(temp_text)
        environment = os.environ.copy()
        environment.pop("PYTHONPATH", None)
        environment.update(
            {
                "PIP_DISABLE_PIP_VERSION_CHECK": "1",
                "PIP_NO_INDEX": "1",
                "PYTHONNOUSERSITE": "1",
            }
        )
        venv_dir = temp / "venv"
        venv.EnvBuilder(with_pip=True, clear=True).create(venv_dir)
        python = venv_dir / "bin" / "python"
        _run(
            (
                str(python),
                "-m",
                "pip",
                "install",
                "--no-index",
                "--no-deps",
                "--disable-pip-version-check",
                # Older pip only records an archive hash when the local URI
                # supplies it. It also verifies this digest during installation.
                f"{wheel.resolve().as_uri()}#sha256={wheel_sha256}",
            ),
            env=environment,
        )
        version = _run(
            (
                str(python),
                "-I",
                "-m",
                "revo2_control.sonic_physical_agent",
                "--artifact-version-json",
            ),
            env=environment,
        )
        try:
            packet = json.loads(version.stdout)
        except json.JSONDecodeError as exc:
            raise ReleaseWheelError(
                "agent version command did not return JSON"
            ) from exc
        required = {
            "schema": VERSION_SCHEMA,
            "source_commit": expected_commit,
            "wheel_sha256": wheel_sha256,
            "install_mode": "wheel",
            "pythonpath_empty": True,
            "wheel_hash_evidence": "direct_url_archive_hash",
            "source_commit_evidence": "build_metadata",
        }
        for key, expected in required.items():
            if packet.get(key) != expected:
                raise ReleaseWheelError(
                    f"installed agent evidence {key!r} is {packet.get(key)!r}, "
                    f"expected {expected!r}"
                )
    return {
        "schema": "revo2.release_wheel_verification.v1",
        "wheel": str(wheel.resolve()),
        "wheel_sha256": wheel_sha256,
        "source_commit": expected_commit,
        "temporary_venv": True,
        "network_used": False,
        "verified": True,
    }


def _absolute_without_resolving(path: Path) -> Path:
    """Return an absolute lexical path while retaining evidence of symlinks."""
    return Path(os.path.abspath(os.fspath(path)))


def _is_inside(path: Path, parent: Path) -> bool:
    return path == parent or parent in path.parents


def _open_output_directory(path: Path) -> int:
    """Open/create an absolute directory without following any path symlink."""
    if not path.is_absolute():
        raise ReleaseWheelError("release output directory must be absolute")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC | os.O_NOFOLLOW
    current_fd = os.open(path.anchor, flags)
    try:
        for component in path.parts[1:]:
            try:
                next_fd = os.open(component, flags, dir_fd=current_fd)
            except FileNotFoundError:
                try:
                    os.mkdir(component, mode=0o700, dir_fd=current_fd)
                except FileExistsError:
                    # Another actor won the create race.  The O_NOFOLLOW open
                    # below still proves that the winner created a directory.
                    pass
                next_fd = os.open(component, flags, dir_fd=current_fd)
            os.close(current_fd)
            current_fd = next_fd
    except OSError as exc:
        os.close(current_fd)
        raise ReleaseWheelError(
            f"release output path must contain only real directories: {path}"
        ) from exc

    directory_stat = os.fstat(current_fd)
    if directory_stat.st_uid != os.geteuid():
        os.close(current_fd)
        raise ReleaseWheelError("release output directory must be owned by this user")
    if directory_stat.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
        os.close(current_fd)
        raise ReleaseWheelError(
            "release output directory must not be group- or world-writable"
        )
    return current_fd


def _assert_directory_identity(path: Path, directory_fd: int) -> None:
    """Fail if a path component was exchanged after the directory was opened."""
    comparison_fd = _open_output_directory(path)
    try:
        expected = os.fstat(directory_fd)
        observed = os.fstat(comparison_fd)
        if (expected.st_dev, expected.st_ino) != (observed.st_dev, observed.st_ino):
            raise ReleaseWheelError(
                "release output directory changed during publication"
            )
    finally:
        os.close(comparison_fd)


def _entry_exists(directory_fd: int, name: str) -> bool:
    try:
        os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
    except FileNotFoundError:
        return False
    return True


def _unlink_if_inode_matches(
    directory_fd: int, name: str, expected: os.stat_result
) -> None:
    """Clean up only the temporary inode created by this invocation."""
    try:
        observed = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
    except FileNotFoundError:
        return
    if stat.S_ISREG(observed.st_mode) and (observed.st_dev, observed.st_ino) == (
        expected.st_dev,
        expected.st_ino,
    ):
        os.unlink(name, dir_fd=directory_fd)
        os.fsync(directory_fd)


def _publish_release_artifact(
    source: Path,
    output_dir: Path,
    expected_sha256: str,
    *,
    checkout_root: Path,
) -> Path:
    """Durably publish *source* without ever replacing an existing pathname."""
    output_dir = _absolute_without_resolving(output_dir)
    checkout_root = checkout_root.resolve(strict=True)
    if _is_inside(output_dir, checkout_root):
        raise ReleaseWheelError("release output directory must be outside the checkout")

    source_stat = source.lstat()
    if source.is_symlink() or not stat.S_ISREG(source_stat.st_mode):
        raise ReleaseWheelError("staged release artifact must be a regular file")

    directory_fd = _open_output_directory(output_dir)
    try:
        _assert_directory_identity(output_dir, directory_fd)
        destination_name = source.name
        temporary_name = source.name + ".tmp"
        if _entry_exists(directory_fd, destination_name):
            raise ReleaseWheelError(
                f"release destination already exists: {destination_name}"
            )
        if _entry_exists(directory_fd, temporary_name):
            raise ReleaseWheelError(
                f"release temporary artifact already exists: {temporary_name}"
            )

        open_flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC | os.O_NOFOLLOW
        try:
            temporary_fd = os.open(
                temporary_name, open_flags, 0o600, dir_fd=directory_fd
            )
        except FileExistsError as exc:
            raise ReleaseWheelError(
                f"release temporary artifact appeared during publication: "
                f"{temporary_name}"
            ) from exc

        temporary_stat = os.fstat(temporary_fd)
        digest = hashlib.sha256()
        try:
            with (
                source.open("rb") as reader,
                os.fdopen(temporary_fd, "wb", closefd=True) as writer,
            ):
                for chunk in iter(lambda: reader.read(1024 * 1024), b""):
                    writer.write(chunk)
                    digest.update(chunk)
                writer.flush()
                os.fsync(writer.fileno())
        except BaseException:
            _unlink_if_inode_matches(directory_fd, temporary_name, temporary_stat)
            raise

        if digest.hexdigest() != expected_sha256:
            _unlink_if_inode_matches(directory_fd, temporary_name, temporary_stat)
            raise ReleaseWheelError(
                "copied release artifact failed SHA-256 verification"
            )

        observed_temp = os.stat(
            temporary_name, dir_fd=directory_fd, follow_symlinks=False
        )
        if not stat.S_ISREG(observed_temp.st_mode) or (
            observed_temp.st_dev,
            observed_temp.st_ino,
        ) != (temporary_stat.st_dev, temporary_stat.st_ino):
            raise ReleaseWheelError(
                "release temporary artifact changed during publication"
            )

        try:
            os.link(
                temporary_name,
                destination_name,
                src_dir_fd=directory_fd,
                dst_dir_fd=directory_fd,
                follow_symlinks=False,
            )
        except FileExistsError as exc:
            _unlink_if_inode_matches(directory_fd, temporary_name, temporary_stat)
            raise ReleaseWheelError(
                f"release destination appeared during publication: {destination_name}"
            ) from exc

        # Make both links durable before deleting the private temporary name;
        # then make the final one-name state durable as a separate transaction.
        os.fsync(directory_fd)
        os.unlink(temporary_name, dir_fd=directory_fd)
        os.fsync(directory_fd)
        _assert_directory_identity(output_dir, directory_fd)

        published_fd = os.open(
            destination_name,
            os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW,
            dir_fd=directory_fd,
        )
        try:
            published_stat = os.fstat(published_fd)
            if not stat.S_ISREG(published_stat.st_mode) or (
                published_stat.st_dev,
                published_stat.st_ino,
            ) != (temporary_stat.st_dev, temporary_stat.st_ino):
                raise ReleaseWheelError(
                    "published release artifact identity could not be proved"
                )
        finally:
            os.close(published_fd)
        return output_dir / destination_name
    finally:
        os.close(directory_fd)


def build_release_wheel(root: Path, output_dir: Path) -> dict[str, Any]:
    root = root.resolve(strict=True)
    output_dir = _absolute_without_resolving(output_dir)
    if _is_inside(output_dir, root):
        raise ReleaseWheelError("release output directory must be outside the checkout")
    commit, commit_timestamp = _repository_state(root)
    with tempfile.TemporaryDirectory(prefix="revo2-wheel-build-") as temp_text:
        temp = Path(temp_text)
        source = temp / "source"
        staging = temp / "wheel"
        staging.mkdir(mode=0o700)
        _extract_git_archive(root, commit, source)
        environment = os.environ.copy()
        environment.pop("PYTHONPATH", None)
        environment.update(
            {
                "REVO2_RELEASE_BUILD": "1",
                "REVO2_SOURCE_COMMIT": commit,
                "SOURCE_DATE_EPOCH": str(commit_timestamp),
                "PYTHONHASHSEED": "0",
                "PYTHONNOUSERSITE": "1",
                "PIP_DISABLE_PIP_VERSION_CHECK": "1",
                "PIP_NO_INDEX": "1",
                "TZ": "UTC",
            }
        )
        _run(
            (
                sys.executable,
                "-m",
                "build",
                "--wheel",
                "--no-isolation",
                "--outdir",
                str(staging),
                str(source),
            ),
            env=environment,
        )
        wheels = list(staging.glob("*.whl"))
        if len(wheels) != 1:
            raise ReleaseWheelError("release build did not produce exactly one wheel")
        verification = verify_release_wheel(wheels[0], commit)
        destination = _publish_release_artifact(
            wheels[0],
            output_dir,
            verification["wheel_sha256"],
            checkout_root=root,
        )
        verification["wheel"] = str(destination)
        return verification


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    build = subparsers.add_parser("build", help="build from a clean committed HEAD")
    build.add_argument(
        "--out-dir",
        type=Path,
        required=True,
        help="artifact output directory outside the checkout",
    )
    verify = subparsers.add_parser("verify", help="verify a wheel in a temporary venv")
    verify.add_argument("wheel", type=Path)
    verify.add_argument("--expected-commit", required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "build":
            root = Path(__file__).resolve().parents[1]
            result = build_release_wheel(root, args.out_dir)
        else:
            result = verify_release_wheel(args.wheel.resolve(), args.expected_commit)
    except (ReleaseWheelError, subprocess.CalledProcessError, OSError) as exc:
        print(
            json.dumps(
                {
                    "schema": "revo2.release_wheel_error.v1",
                    "ok": False,
                    "error": f"{type(exc).__name__}: {exc}",
                },
                sort_keys=True,
                separators=(",", ":"),
            ),
            file=sys.stderr,
        )
        return 2
    print(json.dumps(result, sort_keys=True, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
