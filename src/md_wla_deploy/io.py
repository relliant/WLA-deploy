"""Canonical identities, durable atomic writes, and Linux advisory locks."""
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import tempfile

from .errors import Code, DeployError, require


def now():
    return datetime.now(timezone.utc).isoformat()


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def sha256(path):
    h = hashlib.sha256()
    try:
        with Path(path).open("rb") as stream:
            for chunk in iter(lambda: stream.read(4 * 1024 * 1024), b""):
                h.update(chunk)
    except FileNotFoundError as exc:
        raise DeployError(f"Missing file: {path}", Code.MISSING) from exc
    return h.hexdigest()


def read_json(path):
    try:
        def unique(pairs):
            result = {}
            for key, value in pairs:
                require(key not in result, f"Duplicate JSON key: {key}")
                result[key] = value
            return result
        return json.loads(Path(path).read_text(), object_pairs_hook=unique,
                          parse_constant=lambda x: (_ for _ in ()).throw(ValueError(x)))
    except FileNotFoundError as exc:
        raise DeployError(f"Missing JSON file: {path}", Code.MISSING) from exc
    except (ValueError, UnicodeError) as exc:
        raise DeployError(f"Invalid JSON at {path}: {exc}") from exc


def atomic_json(path, value, *, exclusive=False):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = canonical(value) + b"\n"
    fd, name = tempfile.mkstemp(prefix=".staging-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if exclusive:
            try:
                os.link(name, path)
            except FileExistsError as exc:
                raise DeployError(f"Immutable output already exists: {path}") from exc
        else:
            os.replace(name, path)
        directory_fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        Path(name).unlink(missing_ok=True)


@contextmanager
def locked(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def safe_file(root, relative):
    require(isinstance(relative, str), "Asset path must be a string")
    part = PurePosixPath(relative)
    require(relative and not part.is_absolute() and ".." not in part.parts
            and "\\" not in relative and str(part) == relative,
            f"Unsafe asset path: {relative}", Code.INTEGRITY)
    root = Path(root).resolve()
    path = root.joinpath(*part.parts)
    require(path.resolve().is_relative_to(root), f"Asset link escapes root: {relative}", Code.INTEGRITY)
    require(path.is_file(), f"Missing asset: {path}", Code.MISSING)
    return path
