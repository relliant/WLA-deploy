#!/usr/bin/env python3
"""Selected, offline deployment packages; Python standard library only.

Build spec (all sources are explicit absolute LOCAL paths)::

    {"name": "thor-g1", "platform": {"machine": "aarch64",
       "python_abi": "cpython-310", "os": "Ubuntu 22.04", "jetpack": "6.x"},
     "entries": [{"source": "/local/code", "destination": "code"},
                 {"source": "/local/model", "destination": "assets/model",
                  "immutable": true, "dereference": false}],
     "components": [{"path": "/local/runtime.tar.gz",
                     "destination": "components/runtime.tar.gz"}],
     "requirements": {"system": ["matching JetPack, CUDA and driver"]},
     "site_config": {"robot_host": "configure-on-target"}}

Entries copy only selected trees, preserving executable modes. Symlinks must
resolve inside the explicitly selected sources AND the finished package. Links
are made relative to their mapped package targets. Explicit dereference=true is
for input assets only; it copies link targets, including external ones.
immutable=true allows hardlinks
for files >= --hardlink-min-bytes (64 MiB default). Shared source inodes are
NEVER chmodded or written; the caller must keep these source files immutable.
Components are copied/hardlinked archives, NOT implicitly extracted. Components
also accept immutable=true. Known credential/cache paths are omitted from
entries; an explicitly selected excluded root is an error. Component archives
containing excluded paths are rejected: recapture instead of packaging them.
JSON metadata must contain no secret values; common credential keys are rejected.
Path filters cannot recognize every secret embedded in arbitrarily named files;
source selections and metadata must be reviewed by the package author.

Capture path spec: {"paths": ["/absolute/runtime/.venv", "/absolute/assets"]}.
`capture --host ALIAS --paths paths.json --output component.tar.gz` performs one
read-only SSH attempt, streams nice(10) tar | gzip to a local sibling temporary
file, and publishes only on success. It never creates remote temporary files.
SSH config, known_hosts and identity default to ~/.ssh/{config,known_hosts,
id_ed25519}; override each explicitly. There is no automatic retry/resume of a
partial compressed stream: rerun the same command after resolving the error.

`verify --package DIR` validates strict metadata and every file/link/directory,
including modes, sizes, SHA256, unexpected paths and relocated link containment.
manifest.json is the trust root: save the printed manifest SHA256 independently
if authenticity against malicious replacement is required.

`restore-runtime --archive runtime.tar.gz --source-prefix home/nvidia/x/.venv
 --destination /new/.venv --python /usr/bin/python3.10 --expected-abi cpython-310`
requires aarch64 by default (--expected-machine exists for CPU tests). It probes
only the explicit target Python's stdlib, checks pyvenv.cfg version/ABI, safely
extracts ONLY the selected prefix into an owned sibling temporary directory,
creates a NEW venv using --without-pip, and overlays captured site-packages and
console scripts. Archived interpreter links/files and activation scripts are
excluded/rebuilt; lib64 -> lib is supported. No archived script is executed.
Text shebangs/.pth/console scripts are relocated. External .pth references and
executable .pth lines with external absolute paths require --relocations JSON
mapping old absolute paths to existing new absolute paths. Computed .pth search
paths cannot be safely inventoried and fail explicitly. Other executable .pth
code is retained but NOT executed or safety-certified by this tool.
Original prefix defaults to '/' + source-prefix; --original-prefix overrides it.
This is a same-OS/JetPack/architecture snapshot restore, not a cross-architecture
installer. CUDA, drivers and other system libraries must already match. No pip,
network, model import, GPU, service installation or activation is performed.
"""
from __future__ import annotations

import argparse
import ast
from collections import deque
import fnmatch
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import threading
import time


class DeploymentError(ValueError):
    """An input, integrity or deployment safety contract failed."""


MANIFEST = "manifest.json"
EXCLUDED = (
    ".git", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache",
    ".cache", ".ssh", ".aws", ".azure", ".docker", ".kube", ".gnupg",
    ".config/gcloud", ".config/pip", "pip/cache", "pip.conf", "pip.ini",
    ".git-credentials", ".gitconfig", ".huggingface", ".config/huggingface",
    ".netrc", ".pypirc", ".npmrc", ".env", ".env.*", "*private*.pem", "*key*.pem", "*.key",
    "id_rsa*", "id_ed25519*", "id_ecdsa*", "authorized_keys", "known_hosts",
    "credentials", "credentials.json", "credentials.yaml", "credentials.yml",
    "credentials.toml", "credentials.ini", "credentials.txt", "*.credentials",
    "secrets", "secrets.json", "secrets.yaml", "secrets.yml", "secrets.toml", "secrets.env",
)
SECRET_KEYS = {"password", "passwd", "secret", "secrets", "token", "api_key",
               "private_key", "access_token", "refresh_token", "client_secret",
               "ssh_identity", "identity_file", "authorization", "aws_access_key_id",
               "aws_secret_access_key"}


def fail(message):
    raise DeploymentError(message)


def load_json(path):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                fail(f"duplicate JSON key: {key}")
            result[key] = value
        return result
    with open(path, encoding="utf-8") as stream:
        return json.load(stream, object_pairs_hook=unique,
                         parse_constant=lambda value: fail(f"non-finite JSON number: {value}"))


def check_metadata(value):
    if isinstance(value, dict):
        for key, child in value.items():
            normalized = key.lower().replace("-", "_")
            if normalized in SECRET_KEYS or normalized.endswith(("_token", "_password", "_secret", "_private_key")):
                fail(f"credential metadata key is forbidden: {key}")
            check_metadata(child)
    elif isinstance(value, list):
        for child in value:
            check_metadata(child)
    elif isinstance(value, str) and "PRIVATE KEY-----" in value:
        fail("private key material is forbidden in metadata")


def relative(value):
    if not isinstance(value, str) or not value or "\\" in value or "\x00" in value:
        fail(f"invalid relative path: {value!r}")
    parts = value.split("/")
    if value.startswith("/") or any(p in ("", ".", "..") for p in parts):
        fail(f"unsafe relative path: {value!r}")
    return Path(*parts)


def absolute(value):
    if not isinstance(value, str) or not value.startswith("/") or "\x00" in value:
        fail(f"expected an absolute path: {value!r}")
    path = Path(value)
    if ".." in path.parts:
        fail(f"parent traversal in absolute path: {value!r}")
    return path


def contained(path, root):
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def excluded(path):
    text = Path(path).as_posix()
    parts = text.split("/")
    return any(fnmatch.fnmatchcase(part, pattern) for part in parts
               for pattern in EXCLUDED if "/" not in pattern) or any(
        pattern in text for pattern in EXCLUDED if "/" in pattern)


def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def link_hash(target):
    return hashlib.sha256(os.fsencode(target)).hexdigest()


def exists(path):
    return path.exists() or path.is_symlink()


def no_link_parents(path, root):
    current = path.parent
    while current != root:
        if not contained(current, root):
            fail(f"path escapes output: {path}")
        if current.is_symlink():
            fail(f"destination has symlink ancestor: {path}")
        current = current.parent


def copy_file(source, destination, immutable=False, threshold=64 * 1024 * 1024):
    mode = stat.S_IMODE(source.stat().st_mode)
    if mode & 0o6000:
        fail(f"setuid/setgid source is forbidden: {source}")
    if source.suffix.lower() == ".pem":
        if source.stat().st_size > 4 * 1024 * 1024:
            fail(f"oversized certificate file: {source}")
        if b"PRIVATE KEY" in source.read_bytes():
            fail(f"private key material is forbidden: {source}")
    if immutable and source.stat().st_size >= threshold:
        try:
            os.link(source, destination)
            return
        except OSError:
            pass
    shutil.copy2(source, destination)


def scan(root):
    """Enumerate without following links, including empty directories."""
    records = []
    for directory, dirs, files in os.walk(root, followlinks=False):
        for name in sorted(dirs + files):
            path = Path(directory) / name
            rel = path.relative_to(root).as_posix()
            if rel == MANIFEST:
                continue
            info = path.lstat()
            record = {"path": rel, "mode": stat.S_IMODE(info.st_mode)}
            if path.is_symlink():
                target = os.readlink(path)
                if os.path.isabs(target):
                    fail(f"absolute package symlink: {rel} -> {target}")
                try:
                    resolved = path.resolve(strict=True)
                except (OSError, RuntimeError) as exc:
                    fail(f"broken/cyclic package symlink: {rel}: {exc}")
                if not contained(resolved, root.resolve()):
                    fail(f"external package symlink: {rel} -> {target}")
                record.update(type="symlink", target=target,
                              size=len(os.fsencode(target)), sha256=link_hash(target))
            elif stat.S_ISREG(info.st_mode):
                record.update(type="file", size=info.st_size, sha256=sha256(path))
            elif stat.S_ISDIR(info.st_mode):
                record.update(type="directory", size=0)
            else:
                fail(f"special package file: {rel}")
            records.append(record)
    return sorted(records, key=lambda record: record["path"])


def build(spec_path, output, hardlink_min_bytes=64 * 1024 * 1024):
    spec = load_json(spec_path)
    allowed = {"name", "platform", "entries", "components", "requirements", "site_config"}
    if not isinstance(spec, dict) or set(spec) - allowed:
        fail("build spec must be an object with documented keys only")
    if not isinstance(spec.get("name"), str) or not spec["name"]:
        fail("spec.name must be a nonempty string")
    check_metadata(spec)
    if not isinstance(spec.get("requirements", {}), (dict, list)):
        fail("spec.requirements must be an object or list")
    for key in ("platform", "site_config"):
        if not isinstance(spec.get(key, {}), dict):
            fail(f"spec.{key} must be an object")
    mappings = []
    for key in ("entries", "components"):
        if not isinstance(spec.get(key, []), list):
            fail(f"spec.{key} must be a list")
        for item in spec.get(key, []):
            source_key = "source" if key == "entries" else "path"
            permitted = {source_key, "destination", "immutable"}
            if key == "entries":
                permitted.add("dereference")
            if not isinstance(item, dict) or set(item) - permitted:
                fail(f"invalid {key} mapping")
            for flag in ("immutable", "dereference"):
                if flag in item and not isinstance(item[flag], bool):
                    fail(f"{flag} must be boolean")
            source = absolute(item.get(source_key))
            destination = relative(item.get("destination"))
            if destination.parts[0] == MANIFEST or excluded(source) or excluded(destination):
                fail(f"reserved/excluded mapping: {source} -> {destination}")
            if not exists(source):
                fail(f"missing source: {source}")
            if key == "components":
                if source.is_symlink() or not source.is_file():
                    fail("components must be regular local archive files")
                with tarfile.open(source, "r:*") as archive:
                    for member in archive_members(archive):
                        if excluded(member.name):
                            fail(f"component contains excluded cache/credential path: {member.name}; recapture it")
            for _, previous, _ in mappings:
                if contained(destination, previous) or contained(previous, destination):
                    fail(f"overlapping destinations: {destination}, {previous}")
            mappings.append((source, destination, item))
    if not mappings:
        fail("spec must select at least one entry or component")
    output = Path(output).absolute()
    if exists(output):
        fail(f"output already exists: {output}")
    # Staging inside a selected source would recursively package its own output.
    for source, _, _ in mappings:
        if source.is_dir() and contained(output.resolve(), source.resolve()):
            fail("output cannot be inside a selected source")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=f".{output.name}.build-", dir=output.parent) as temp:
        staging = Path(temp) / "package"
        staging.mkdir()
        def mapped_link_target(target):
            for selected, selected_destination, _ in mappings:
                if selected.is_symlink():
                    continue
                resolved = selected.resolve()
                if selected.is_dir() and contained(target, resolved):
                    return staging / selected_destination / target.relative_to(resolved)
                if selected.is_file() and target == resolved:
                    return staging / selected_destination
            return None

        for source, destination, item in mappings:
            dest = staging / destination
            def install(src, dst, ancestors=frozenset()):
                if excluded(src.name):
                    return
                if src.is_symlink() and excluded(src.resolve(strict=True)):
                    fail(f"symlink resolves to excluded cache/credential path: {src}")
                no_link_parents(dst, staging)
                if exists(dst):
                    fail(f"duplicate destination: {dst}")
                dst.parent.mkdir(parents=True, exist_ok=True)
                if src.is_symlink() and not item.get("dereference", False):
                    target = src.resolve(strict=True)
                    mapped = mapped_link_target(target)
                    if mapped is None:
                        fail(f"external/unselected source symlink: {src}; use dereference for assets")
                    os.symlink(os.path.relpath(mapped, dst.parent), dst)
                elif src.is_dir():
                    real = src.resolve(strict=True)
                    if real in ancestors:
                        fail(f"cyclic dereferenced directory: {src}")
                    dst.mkdir()
                    for child in sorted(src.iterdir()):
                        # Include path-based cache exclusions (e.g. pip/cache).
                        if not excluded(child):
                            install(child, dst / child.name, ancestors | {real})
                    os.chmod(dst, stat.S_IMODE(src.stat().st_mode) & 0o777)
                elif src.is_file():
                    copy_file(src.resolve(), dst, item.get("immutable", False), hardlink_min_bytes)
                else:
                    fail(f"unsupported source type: {src}")
            install(source, dest)
        manifest = {"format": "portable-deployment-v1", "name": spec["name"],
                    "platform": spec.get("platform", {}),
                    "requirements": spec.get("requirements", {}),
                    "site_config": spec.get("site_config", {}),
                    "sources": [{"source": str(source), "destination": str(destination),
                                 "immutable": item.get("immutable", False),
                                 "dereference": item.get("dereference", False)}
                                for source, destination, item in mappings],
                    "files": scan(staging)}
        (staging / MANIFEST).write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
        verify(staging)
        if exists(output):
            fail(f"output appeared during build: {output}")
        os.rename(staging, output)
    print(f"BUILT {output} manifest_sha256={sha256(output / MANIFEST)} files={len(manifest['files'])}")
    return manifest


def verify(package):
    package = Path(package).absolute()
    if package.is_symlink() or not package.is_dir():
        fail("package must be a real directory")
    manifest_path = package / MANIFEST
    if manifest_path.is_symlink() or not manifest_path.is_file():
        fail("manifest must be a regular file")
    manifest = load_json(manifest_path)
    keys = {"format", "name", "platform", "requirements", "site_config", "sources", "files"}
    if not isinstance(manifest, dict) or set(manifest) != keys:
        fail("invalid manifest fields")
    if (manifest["format"] != "portable-deployment-v1" or
            not isinstance(manifest["name"], str) or not manifest["name"]):
        fail("invalid manifest format/name")
    if not isinstance(manifest["platform"], dict) or not isinstance(manifest["site_config"], dict):
        fail("invalid manifest platform/site_config")
    check_metadata(manifest)
    if not isinstance(manifest["requirements"], (dict, list)):
        fail("invalid manifest requirements")
    if (not isinstance(manifest["sources"], list) or not manifest["sources"] or
            not isinstance(manifest["files"], list) or not manifest["files"]):
        fail("invalid/empty manifest source/file lists")
    destinations = []
    for source in manifest["sources"]:
        if not isinstance(source, dict) or set(source) != {"source", "destination", "immutable", "dereference"}:
            fail("invalid source metadata")
        origin = absolute(source["source"])
        destination = relative(source["destination"])
        if excluded(origin) or excluded(destination) or destination.parts[0] == MANIFEST:
            fail("excluded/reserved source metadata")
        if any(contained(destination, prev) or contained(prev, destination) for prev in destinations):
            fail("overlapping source destinations in manifest")
        destinations.append(destination)
        if any(not isinstance(source[flag], bool) for flag in ("immutable", "dereference")):
            fail("invalid source flags")
    seen = set()
    for record in manifest["files"]:
        if not isinstance(record, dict):
            fail("invalid file metadata")
        rel = relative(record.get("path")).as_posix()
        kind = record.get("type")
        expected_keys = {"path", "type", "mode", "size"}
        if kind in ("file", "symlink"):
            expected_keys.add("sha256")
        if kind == "symlink":
            expected_keys.add("target")
        if kind not in ("file", "directory", "symlink") or set(record) != expected_keys:
            fail(f"invalid record schema: {rel}")
        if rel in seen or rel == MANIFEST or excluded(rel):
            fail(f"duplicate/reserved/excluded manifest path: {rel}")
        seen.add(rel)
        if type(record["mode"]) is not int or not 0 <= record["mode"] <= 0o7777:
            fail(f"invalid mode: {rel}")
        if type(record["size"]) is not int or record["size"] < 0:
            fail(f"invalid size: {rel}")
        if "sha256" in record and not re.fullmatch(r"[0-9a-f]{64}", str(record["sha256"])):
            fail(f"invalid hash: {rel}")
        if kind == "symlink" and not isinstance(record["target"], str):
            fail(f"invalid symlink target: {rel}")
    actual = scan(package)
    expected = sorted(manifest["files"], key=lambda record: record["path"])
    if actual != expected:
        by_path = {record["path"]: record for record in actual}
        expected_paths = {record["path"] for record in expected}
        missing = sorted(expected_paths - by_path.keys())[:8]
        extra = sorted(by_path.keys() - expected_paths)[:8]
        changed = [record["path"] for record in expected
                   if record["path"] in by_path and record != by_path[record["path"]]][:8]
        fail(f"integrity mismatch: missing={missing}, unlisted={extra}, changed={changed}")
    return manifest


def capture(host, paths_spec, output, ssh_config=None, known_hosts=None,
            identity=None, gzip_level=1):
    spec = load_json(paths_spec)
    if not isinstance(spec, dict) or set(spec) != {"paths"} or not isinstance(spec["paths"], list) or not spec["paths"]:
        fail("capture spec must contain only a nonempty paths list")
    roots = []
    for value in spec["paths"]:
        path = absolute(value)
        rel = path.as_posix().lstrip("/")
        relative(rel)
        if excluded(path):
            fail(f"excluded capture root: {path}")
        if any(contained(path, Path('/' + prev)) or contained(Path('/' + prev), path) for prev in roots):
            fail(f"overlapping capture root: {path}")
        roots.append(rel)
    if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.@-]*", host):
        fail("host must be a safe SSH alias")
    output = Path(output).absolute()
    if exists(output):
        fail(f"output already exists: {output}")
    output.parent.mkdir(parents=True, exist_ok=True)
    ssh_home = Path.home() / ".ssh"
    config = Path(ssh_config or ssh_home / "config").expanduser().absolute()
    known = Path(known_hosts or ssh_home / "known_hosts").expanduser().absolute()
    key = Path(identity or ssh_home / "id_ed25519").expanduser().absolute()
    tar_cmd = ["nice", "-n", "10", "tar", "-C", "/"]
    for pattern in EXCLUDED:
        tar_cmd.append(f"--exclude={pattern}")
    tar_cmd += ["-cf", "-", "--", *roots]
    pipeline = shlex.join(tar_cmd) + " | " + shlex.join(["nice", "-n", "10", "gzip", f"-{gzip_level}"])
    remote = "bash -o pipefail -c " + shlex.quote(pipeline)
    command = ["ssh", "-F", str(config), "-o", f"UserKnownHostsFile={known}",
               "-o", "StrictHostKeyChecking=yes", "-o", "BatchMode=yes",
               "-o", "ConnectTimeout=8", "-o", "ConnectionAttempts=1",
               "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=2",
               "-i", str(key), host, remote]
    errors = deque(maxlen=16)
    with tempfile.NamedTemporaryFile(prefix=f".{output.name}.capture-", dir=output.parent, delete=False) as stream:
        temp = Path(stream.name)
        process = None
        try:
            print(f"CAPTURE host={host} roots={len(roots)} attempt=1", flush=True)
            process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            def drain_errors():
                while True:
                    chunk = process.stderr.read(1024)
                    if not chunk:
                        break
                    errors.append(chunk)
            thread = threading.Thread(target=drain_errors, daemon=True)
            thread.start()
            digest, total, last_report, reports = hashlib.sha256(), 0, time.monotonic(), 0
            for chunk in iter(lambda: process.stdout.read(1024 * 1024), b""):
                stream.write(chunk)
                digest.update(chunk)
                total += len(chunk)
                now = time.monotonic()
                if now - last_report >= 30 and reports < 20:
                    print(f"CAPTURE bytes={total}", flush=True)
                    last_report, reports = now, reports + 1
            code = process.wait()
            thread.join()
            process.stdout.close()
            process.stderr.close()
            if code or not total:
                detail = b"".join(errors).decode("utf-8", errors="replace")[-8192:]
                fail(f"capture failed (SSH/tar exit {code}); no final archive retained. "
                     f"Fix the cause and rerun this command; no automatic retries. {detail}")
            stream.flush()
            os.fsync(stream.fileno())
            if exists(output):
                fail(f"output appeared during capture: {output}")
            os.rename(temp, output)
            print(f"CAPTURED {output} bytes={total} sha256={digest.hexdigest()}", flush=True)
        finally:
            if process is not None and process.poll() is None:
                process.kill()
                process.wait()
            temp.unlink(missing_ok=True)


def capture_git(host, repository, output, expected_commit=None, ssh_config=None, known_hosts=None, identity=None):
    """Stream a full HEAD bundle; no Git config, hooks, credentials or remote writes."""
    if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.@-]*", host):
        fail("host must be a safe SSH alias")
    repository = absolute(repository)
    output = Path(output).absolute()
    if exists(output):
        fail(f"output already exists: {output}")
    output.parent.mkdir(parents=True, exist_ok=True)
    home = Path.home() / ".ssh"
    command = ["ssh", "-F", str(ssh_config or home / "config"),
               "-o", "UserKnownHostsFile=" + str(known_hosts or home / "known_hosts"),
               "-o", "StrictHostKeyChecking=yes", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8",
               "-o", "ConnectionAttempts=1",
               "-o", "ServerAliveInterval=5", "-o", "ServerAliveCountMax=3",
               "-i", str(identity or home / "id_ed25519"), host,
               shlex.join(["nice", "-n", "10", "git", "-C", str(repository), "bundle", "create", "-", "HEAD"])]
    with tempfile.NamedTemporaryFile(prefix=".git-bundle-", dir=output.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            print(f"CAPTURE_GIT host={host} attempt=1", flush=True)
            result = subprocess.run(command, stdout=stream, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL)
            if result.returncode:
                fail(f"Git capture failed ({result.returncode}): {result.stderr[-4096:].decode(errors='replace')}")
            stream.flush()
            os.fsync(stream.fileno())
            validate_git_bundle(temporary, expected_commit)
            if exists(output):
                fail(f"output appeared during Git capture: {output}")
            os.rename(temporary, output)
            print(f"CAPTURED_GIT {output} bytes={output.stat().st_size} sha256={sha256(output)}", flush=True)
        finally:
            temporary.unlink(missing_ok=True)


def validate_git_bundle(path, expected_commit=None):
    """Check a full HEAD bundle, including its pack, using only owned local Git storage."""
    path = Path(path)
    if expected_commit is not None and not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", expected_commit):
        fail("expected Git commit must be the full 40- or 64-character object ID")
    object_format, head = "sha1", None
    # Unbuffered: the pack is handed to `git index-pack` through this exact file
    # descriptor, so no read-ahead may advance the descriptor past pack_offset.
    with path.open("rb", buffering=0) as stream:
        if stream.readline(4096) not in (b"# v2 git bundle\n", b"# v3 git bundle\n"):
            fail("Invalid Git bundle header")
        for _ in range(10000):
            line = stream.readline(4096)
            if line == b"\n":
                break
            if not line or not line.endswith(b"\n") or line.startswith(b"-"):
                fail("Git bundle is incomplete or requires external prerequisite commits")
            if line.startswith(b"@"):
                if line not in (b"@object-format=sha1\n", b"@object-format=sha256\n"):
                    fail("Unsupported Git bundle capability (full unfiltered bundle required)")
                object_format = line.split(b"=", 1)[1].strip().decode("ascii")
            else:
                match = re.fullmatch(rb"([0-9a-f]{40}|[0-9a-f]{64}) HEAD\n", line)
                if not match or head is not None:
                    fail("Git bundle must advertise exactly one HEAD")
                head = match[1].decode("ascii")
        else:
            fail("Oversized Git bundle header")
        if head is None or len(head) != (40 if object_format == "sha1" else 64):
            fail("Git bundle has no valid HEAD")
        if expected_commit and head != expected_commit:
            fail("Git bundle HEAD differs from requested source revision")
        pack_offset = stream.tell()
        if stream.read(4) != b"PACK":
            fail("Git bundle has no pack payload")
        stream.seek(pack_offset)
        # list-heads only parses the header; index-pack also detects truncated,
        # corrupt or thin payloads. Never use the user's repositories/config.
        env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
                   GIT_TERMINAL_PROMPT="0")
        with tempfile.TemporaryDirectory(prefix=".bundle-check-", dir=path.parent) as temporary:
            init = subprocess.run(["git", "init", "--bare", "--quiet", "--template=",
                                   f"--object-format={object_format}", temporary],
                                  env=env, capture_output=True)
            if init.returncode:
                fail(f"local Git validation initialization failed: {init.stderr[-2048:].decode(errors='replace')}")
            checked = subprocess.run(["git", "--git-dir=" + temporary, "index-pack", "--stdin", "--strict"],
                                     stdin=stream, env=env, capture_output=True)
            if checked.returncode:
                fail(f"malformed Git bundle pack: {checked.stderr[-2048:].decode(errors='replace')}")
            present = subprocess.run(["git", "--git-dir=" + temporary, "cat-file", "-t", head],
                                     env=env, capture_output=True)
            if present.returncode or present.stdout.strip() != b"commit":
                fail("Git bundle HEAD commit is absent from its pack")
    return head


def archive_members(archive):
    """Validate names/types globally before manual, link-last extraction."""
    members = archive.getmembers()
    seen = set()
    for member in members:
        name = member.name.rstrip("/")
        relative(name)
        if name in seen:
            fail(f"duplicate archive entry: {name}")
        seen.add(name)
        if not (member.isfile() or member.isdir() or member.issym() or member.islnk()):
            fail(f"dangerous archive entry type: {name}")
        if member.mode & 0o6000:
            fail(f"setuid/setgid archive entry: {name}")
        if member.isfile() and name.lower().endswith(".pem"):
            if member.size > 4 * 1024 * 1024:
                fail(f"oversized certificate archive entry: {name}")
            stream = archive.extractfile(member)
            if stream is None or b"PRIVATE KEY" in stream.read():
                fail(f"private key material is forbidden in archive: {name}")
    by_name = {member.name.rstrip("/"): member for member in members}
    link_names = {name for name, member in by_name.items() if member.issym() or member.islnk()}
    for name, member in by_name.items():
        if any(parent.as_posix() in link_names for parent in PurePosixPath(name).parents
               if str(parent) != "."):
            fail(f"archive entry has link ancestor: {name}")
        if member.issym():
            target = member.linkname
            interpreter = re.search(r"(?:^|/)bin/python(?:\d+(?:\.\d+)?)?$", name)
            system_python = (target.startswith("/") and ".." not in Path(target).parts and
                             re.fullmatch(r"python(?:\d+(?:\.\d+)?)?", Path(target).name))
            if interpreter and system_python:
                continue  # Never extracted; rebuilt by the target interpreter.
            if not target or "\\" in target or "\x00" in target or target.startswith("/"):
                fail(f"unsafe archive symlink: {name} -> {target}")
            normalized = Path(os.path.normpath(str(Path(name).parent / target)))
            if normalized.is_absolute() or ".." in normalized.parts:
                fail(f"escaping archive symlink: {name} -> {target}")
        if member.islnk():
            target = relative(member.linkname).as_posix()
            if target not in by_name or not by_name[target].isfile():
                fail(f"archive hardlink must reference a regular member: {name}")
    return members


def extract_files(archive, source_prefix, destination):
    """Restore one selected tree atomically, without installing or running it."""
    destination = absolute(str(destination))
    if exists(destination):
        fail(f"destination already exists: {destination}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".extract-", dir=destination.parent) as temporary:
        extracted = extract_runtime(archive, source_prefix, Path(temporary) / "payload", require_venv=False)
        os.rename(extracted, destination)
    print(f"EXTRACTED {destination}; no service was installed or started", flush=True)


def probe_python(python):
    interpreter = absolute(str(python))
    if not interpreter.is_file():
        fail(f"target interpreter missing: {interpreter}")
    probe = ("import json,platform,sys,sysconfig; "
             "print(json.dumps({'version':list(sys.version_info[:3]),"
             "'abi':sys.implementation.cache_tag,'machine':platform.machine(),"
             "'soabi':sysconfig.get_config_var('SOABI')}))")
    result = subprocess.run([str(interpreter), "-I", "-S", "-c", probe],
                            capture_output=True, text=True, check=False)
    if result.returncode:
        fail(f"target Python stdlib probe failed: {result.stderr[-2048:]}")
    try:
        return json.loads(result.stdout)
    except ValueError:
        fail("invalid interpreter probe response")


def check_interpreter(info, cfg, expected_abi, expected_machine):
    if info.get("machine") != expected_machine:
        fail(f"architecture mismatch: target={info.get('machine')}, required={expected_machine}")
    if info.get("abi") != expected_abi:
        fail(f"Python ABI mismatch: target={info.get('abi')}, required={expected_abi}")
    version = cfg.get("version", "")
    match = re.match(r"^(\d+)\.(\d+)(?:\.(\d+))?", version)
    if not match or tuple(map(int, match.groups()[:2])) != tuple(info["version"][:2]):
        fail(f"captured Python version mismatch: captured={version}, target={info.get('version')}")
    # Patch versions matter for a conservative same-runtime snapshot.
    if match.group(3) is not None and int(match.group(3)) != info["version"][2]:
        fail(f"captured Python patch mismatch: captured={version}, target={info.get('version')}")


def ignored_runtime_path(rel):
    parts = rel.parts
    return len(parts) == 2 and parts[0] == "bin" and (
        re.fullmatch(r"python(?:\d+(?:\.\d+)?)?", parts[1]) or
        parts[1].lower().startswith("activate"))


def extract_runtime(archive_path, source_prefix, destination, *, require_venv=True):
    prefix = relative(source_prefix).as_posix()
    destination = Path(destination)
    destination.mkdir()
    with tarfile.open(archive_path, "r:*") as archive:
        members = archive_members(archive)
        selected = []
        for member in members:
            name = member.name.rstrip("/")
            if name == prefix:
                if not member.isdir():
                    fail("runtime prefix must be a directory")
                continue
            if not name.startswith(prefix + "/"):
                continue
            rel = relative(name[len(prefix) + 1:])
            if excluded(rel) or (require_venv and ignored_runtime_path(rel)):
                continue
            selected.append((member, rel))
        if not selected:
            fail("archive has no files under source-prefix")
        if require_venv and not any(str(rel) == "pyvenv.cfg" and member.isfile() for member, rel in selected):
            fail("archive has no pyvenv.cfg under source-prefix")
        links = {rel.as_posix() for member, rel in selected if member.issym() or member.islnk()}
        selected_names = {rel.as_posix(): member for member, rel in selected}
        for member, rel in selected:
            if any(parent.as_posix() in links for parent in rel.parents if str(parent) != "."):
                fail(f"archive entry has link ancestor: {rel}")
            if member.issym():
                link = member.linkname
                if not link or os.path.isabs(link) or "\\" in link or "\x00" in link:
                    fail(f"unsafe runtime symlink: {rel} -> {link}")
                normalized = Path(os.path.normpath(str(rel.parent / link)))
                if normalized.is_absolute() or ".." in normalized.parts:
                    fail(f"escaping runtime symlink: {rel} -> {link}")
            if member.islnk():
                target_name = relative(member.linkname).as_posix()
                if not target_name.startswith(prefix + "/"):
                    fail(f"escaping runtime hardlink: {rel}")
                target = target_name[len(prefix) + 1:]
                target_member = selected_names.get(target)
                if target_member is None or not target_member.isfile():
                    fail(f"hardlink must reference selected regular file: {rel}")
        for member, rel in selected:
            if member.issym() or member.islnk():
                continue
            path = destination / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            if member.isdir():
                path.mkdir(exist_ok=True)
            else:
                if exists(path):
                    fail(f"conflicting archive entry: {rel}")
                with archive.extractfile(member) as src, open(path, "xb") as dst:
                    shutil.copyfileobj(src, dst, length=1024 * 1024)
                os.chmod(path, member.mode & 0o777)
        for member, rel in selected:
            path = destination / rel
            if not (member.issym() or member.islnk()):
                continue
            if exists(path):
                fail(f"conflicting archive link: {rel}")
            path.parent.mkdir(parents=True, exist_ok=True)
            if member.issym():
                os.symlink(member.linkname, path)
            else:
                target = member.linkname[len(prefix) + 1:]
                os.link(destination / target, path)
        # Catch cycles, broken references and link chains escaping after extraction.
        for member, rel in selected:
            if member.issym():
                try:
                    target = (destination / rel).resolve(strict=True)
                except (OSError, RuntimeError) as exc:
                    fail(f"broken/cyclic runtime link: {rel}: {exc}")
                if not contained(target, destination.resolve()):
                    fail(f"external runtime link: {rel}")
    return destination


def read_venv_cfg(path):
    result = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            result[key.strip()] = value.strip()
    if result.get("include-system-site-packages", "false").lower() != "false":
        fail("captured venv relies on uncaptured system site-packages")
    # `uv` records the interpreter version as `version_info` instead of the
    # stdlib venv's `version`; both identify the same captured interpreter.
    if "version" not in result and "version_info" in result:
        result["version"] = result["version_info"]
    return result


def relocate_text(text, old_prefix, new_prefix, relocations):
    mappings = {old_prefix: str(new_prefix), **relocations}
    # Longest match first, once: never rewrite a newly inserted destination.
    pattern = re.compile("(?:" + "|".join(re.escape(key) for key in sorted(mappings, key=len, reverse=True))
                         + r")(?=$|[/\s'\";:)])")
    return pattern.sub(lambda match: mappings[match.group()], text)


def validate_pth(text, pth_path, runtime_root, final_root, relocations):
    """Reject external paths unless an explicit, existing replacement was given."""
    allowed = [Path(value).resolve() for value in relocations.values()]
    final_root = final_root.absolute()
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith(("import ", "import\t")):
            try:
                tree = ast.parse(line)
            except SyntaxError as exc:
                fail(f"invalid executable .pth line in {pth_path.name}: {exc}")
            paths = [node.value for node in ast.walk(tree)
                     if isinstance(node, ast.Constant) and isinstance(node.value, str)
                     and node.value.startswith("/")]
            # Static paths are inventoryable; computed search-path changes are
            # refused, rather than silently accepting an unknown external root.
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
                    continue
                func = node.func
                search_path = isinstance(func.value, ast.Attribute) and func.value.attr == "path"
                if (search_path and func.attr in ("append", "insert", "extend")) or func.attr == "addsitedir":
                    arg = node.args[1] if func.attr == "insert" and len(node.args) > 1 else (
                        node.args[0] if node.args else None)
                    try:
                        value = ast.literal_eval(arg)
                    except (ValueError, TypeError):
                        fail(f"computed .pth search path cannot be inventoried: {pth_path.name}")
                    values = value if isinstance(value, (list, tuple)) else [value]
                    if any(not isinstance(value, str) or not value.startswith("/") for value in values):
                        fail(f"executable .pth search paths must be literal absolute paths: {pth_path.name}")
            for node in ast.walk(tree):
                if isinstance(node, (ast.Assign, ast.AugAssign, ast.AnnAssign)):
                    targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                    if any(isinstance(target, (ast.Attribute, ast.Subscript)) and
                           (getattr(target, "attr", None) == "path" or
                            getattr(getattr(target, "value", None), "attr", None) == "path")
                           for target in targets):
                        fail(f"executable .pth search-path assignment cannot be inventoried: {pth_path.name}")
        else:
            paths = [line]
        for value in paths:
            path = Path(value)
            if not path.is_absolute():
                resolved = (pth_path.parent / path).resolve()
                if not contained(resolved, runtime_root.resolve()):
                    fail(f"external relative .pth reference in {pth_path.name}: {value}")
                if not resolved.exists():
                    fail(f"missing .pth reference in {pth_path.name}: {value}")
                continue
            if contained(path, final_root):
                staged = runtime_root / path.relative_to(final_root)
                if not staged.exists() or not contained(staged.resolve(), runtime_root.resolve()):
                    fail(f"missing/escaping internal .pth reference: {value}")
            elif not any(contained(path.resolve(), root) for root in allowed) or not path.exists():
                fail(f"external .pth reference requires explicit existing relocation: {value}")


def restore_runtime(archive, source_prefix, destination, python, expected_abi,
                    expected_machine="aarch64", relocations_path=None, original_prefix=None):
    archive = Path(archive).absolute()
    destination = absolute(str(destination))
    if exists(destination):
        fail(f"destination already exists: {destination}")
    prefix = relative(source_prefix)
    old_prefix = str(absolute(original_prefix or "/" + prefix.as_posix()))
    relocations = load_json(relocations_path) if relocations_path else {}
    if not isinstance(relocations, dict):
        fail("relocations must be an object of original absolute -> new absolute")
    for old, new in relocations.items():
        absolute(old)
        path = absolute(new)
        if not path.exists():
            fail(f"relocation replacement does not exist: {path}")
        if old == old_prefix:
            fail("relocations cannot override the runtime prefix")
    info = probe_python(python)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=f".{destination.name}.restore-", dir=destination.parent) as temp:
        temp = Path(temp)
        captured = extract_runtime(archive, prefix.as_posix(), temp / "captured")
        cfg = read_venv_cfg(captured / "pyvenv.cfg")
        check_interpreter(info, cfg, expected_abi, expected_machine)
        version_dir = f"python{info['version'][0]}.{info['version'][1]}"
        source_site = captured / "lib" / version_dir / "site-packages"
        if not source_site.is_dir():
            fail(f"captured site-packages missing: lib/{version_dir}/site-packages")
        # Compiled extension ABI/architecture tags are checked without imports.
        for extension in source_site.rglob("*.so"):
            match = re.search(r"\.(cpython-\d+[a-z]*-[^.]*)\.so$", extension.name)
            if match and match[1] != info.get("soabi"):
                fail(f"compiled extension ABI/architecture mismatch: {extension.name}")
        for native in captured.rglob("*"):
            if not native.is_file() or native.is_symlink():
                continue
            with open(native, "rb") as stream:
                header = stream.read(20)
            if header.startswith(b"\x7fELF"):
                if len(header) < 20 or header[5] not in (1, 2):
                    fail(f"invalid native ELF header: {native.name}")
                endian = "little" if header[5] == 1 else "big"
                machine = int.from_bytes(header[18:20], endian)
                required = {"aarch64": 183, "x86_64": 62}.get(expected_machine)
                if required is None or machine != required or header[4] != 2:
                    fail(f"native ELF architecture mismatch: {native.name}, machine={machine}")
        runtime = temp / "runtime"
        result = subprocess.run([str(absolute(str(python))), "-I", "-S", "-m", "venv",
                                 "--without-pip", str(runtime)], capture_output=True, text=True)
        if result.returncode:
            fail(f"target Python venv creation failed: {result.stderr[-4096:]}")
        fresh_interpreter_links = {
            path.relative_to(runtime).as_posix(): os.readlink(path)
            for path in (runtime / "bin").iterdir()
            if path.is_symlink() and path.resolve() == Path(python).resolve()
        }
        # Preserve the captured layout beyond site-packages (e.g. share/data),
        # while retaining target-generated interpreter, cfg and activation files.
        for child in captured.iterdir():
            if child.name in ("pyvenv.cfg", "bin", "lib64"):
                continue
            dest = runtime / child.name
            if child.is_dir() and not child.is_symlink():
                shutil.copytree(child, dest, symlinks=True, dirs_exist_ok=True)
            elif child.is_symlink():
                if exists(dest):
                    fail(f"captured layout conflicts with target venv: {child.name}")
                os.symlink(os.readlink(child), dest)
            elif child.is_file():
                shutil.copy2(child, dest)
        if (captured / "bin").is_dir():
            for script in (captured / "bin").iterdir():
                dest = runtime / "bin" / script.name
                if exists(dest):
                    fail(f"captured script conflicts with fresh venv: {script.name}")
                if script.is_symlink():
                    os.symlink(os.readlink(script), dest)
                elif script.is_file():
                    shutil.copy2(script, dest)
                else:
                    fail(f"unsupported captured bin entry: {script.name}")
        # No archived code runs. Only byte/text inspection of .pth and bin files.
        text_paths = set(runtime.rglob("*.pth")) | set((runtime / "bin").iterdir())
        for path in text_paths:
            if path.is_symlink() or not path.is_file():
                continue
            data = path.read_bytes()
            if b"\x00" in data:
                if path.suffix == ".pth":
                    fail(f"binary .pth file: {path}")
                continue
            try:
                text = data.decode("utf-8")
            except UnicodeDecodeError:
                if path.suffix == ".pth":
                    fail(f"non-UTF8 .pth file: {path}")
                continue
            text = relocate_text(text, old_prefix, destination, relocations)
            text = text.replace(str(runtime), str(destination))
            if path.suffix == ".pth":
                validate_pth(text, path, runtime, destination, relocations)
            if text.encode("utf-8") != data:
                path.write_text(text, encoding="utf-8")
        # venv configuration records its creation command; relocate staging path.
        cfg_path = runtime / "pyvenv.cfg"
        cfg_path.write_text(cfg_path.read_text().replace(str(runtime), str(destination)))
        # Fresh interpreter symlinks intentionally refer to the supplied system
        # interpreter. All copied links must remain inside the relocated venv.
        for directory, dirs, files in os.walk(runtime, followlinks=False):
            for name in dirs + files:
                path = Path(directory) / name
                if not path.is_symlink():
                    continue
                target = os.readlink(path)
                rel = path.relative_to(runtime).as_posix()
                if rel in fresh_interpreter_links:
                    if target != fresh_interpreter_links[rel] or path.resolve() != Path(python).resolve():
                        fail(f"fresh interpreter link was modified: {rel}")
                    continue
                try:
                    resolved = path.resolve(strict=True)
                except (OSError, RuntimeError) as exc:
                    fail(f"invalid restored symlink: {path}: {exc}")
                if os.path.isabs(target) or not contained(resolved, runtime.resolve()):
                    fail(f"restored link would escape after relocation: {path}")
        if exists(destination):
            fail(f"destination appeared during restore: {destination}")
        os.rename(runtime, destination)
    print(f"RESTORED {destination} abi={expected_abi} machine={expected_machine}; "
          "system OS/JetPack/CUDA/driver prerequisites must match; no activation performed")
    return info


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    cap = sub.add_parser("capture", help="one read-only SSH tar stream to a local archive")
    cap.add_argument("--host", required=True)
    cap.add_argument("--paths", required=True, help="JSON object with absolute paths list")
    cap.add_argument("--output", required=True)
    cap.add_argument("--ssh-config")
    cap.add_argument("--known-hosts")
    cap.add_argument("--identity")
    cap.add_argument("--gzip-level", type=int, choices=(1, 6), default=1)
    gitcap = sub.add_parser("capture-git", help="read-only full Git HEAD bundle without credential metadata")
    gitcap.add_argument("--host", required=True)
    gitcap.add_argument("--repository", required=True)
    gitcap.add_argument("--output", required=True)
    gitcap.add_argument("--expected-commit")
    gitcap.add_argument("--ssh-config")
    gitcap.add_argument("--known-hosts")
    gitcap.add_argument("--identity")
    builder = sub.add_parser("build", help="selected local sources to a self-contained directory")
    builder.add_argument("--spec", required=True)
    builder.add_argument("--output", required=True)
    builder.add_argument("--hardlink-min-bytes", type=int, default=64 * 1024 * 1024)
    checker = sub.add_parser("verify", help="strict full package integrity")
    checker.add_argument("--package", required=True)
    extract = sub.add_parser("extract-files", help="safe selected native/source tree extraction to a NEW directory")
    extract.add_argument("--archive", required=True)
    extract.add_argument("--source-prefix", required=True)
    extract.add_argument("--destination", required=True)
    restorer = sub.add_parser("restore-runtime", help="offline same-platform captured venv restore")
    restorer.add_argument("--archive", required=True)
    restorer.add_argument("--source-prefix", required=True)
    restorer.add_argument("--original-prefix")
    restorer.add_argument("--destination", required=True)
    restorer.add_argument("--python", required=True)
    restorer.add_argument("--expected-abi", required=True, help="e.g. cpython-310; must match capture")
    restorer.add_argument("--expected-machine", default="aarch64")
    restorer.add_argument("--relocations", help="JSON original absolute -> existing new absolute path")
    args = vars(parser.parse_args(argv))
    command = args.pop("command")
    try:
        if command == "capture":
            capture(args.pop("host"), args.pop("paths"), **args)
        elif command == "capture-git":
            capture_git(**args)
        elif command == "build":
            if args["hardlink_min_bytes"] < 0:
                fail("hardlink minimum must be nonnegative")
            build(args.pop("spec"), **args)
        elif command == "verify":
            manifest = verify(args["package"])
            print(f"VERIFIED {args['package']} files={len(manifest['files'])} "
                  f"manifest_sha256={sha256(Path(args['package']) / MANIFEST)}")
        elif command == "extract-files":
            extract_files(**args)
        else:
            args["relocations_path"] = args.pop("relocations")
            restore_runtime(**args)
        return 0
    except (DeploymentError, OSError, tarfile.TarError, ValueError) as exc:
        print(f"FAILED {command}: {exc}", file=sys.stderr, flush=True)
        return 1
    except KeyboardInterrupt:
        print(f"FAILED {command}: interrupted; no partial output published", file=sys.stderr, flush=True)
        return 130


if __name__ == "__main__":
    sys.exit(main())
