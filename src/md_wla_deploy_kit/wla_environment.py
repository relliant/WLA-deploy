#!/usr/bin/env python3
"""Build, verify, and install hash-bound WLA bridge/model role deliveries."""
from __future__ import annotations

import argparse
import ast
import base64
import csv
from email.parser import BytesParser
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import tempfile
from urllib.parse import unquote, urlsplit
import zipfile

REPO = Path(__file__).resolve().parents[2]
DEFAULT_MONDO_WLA = REPO.parent / "mondo_wla"
DEFAULT_SONIC = REPO.parent / "GROOT-WholeBodyControl"
DEFAULT_REVO2 = REPO / "assets/agx-sonic-source-20261012-r1/revo2/src/revo2_control"
ROLE_REQUIREMENTS = {
    "bridge": REPO / "deploy/environments/wla-bridge.txt",
    "model": REPO / "deploy/environments/wla-model.txt",
}
MODEL_OVERRIDES = REPO / "deploy/environments/wla-model-overrides.txt"
SCHEMA = "md_wla.wla_environment.v1"
SCHEMA_V2 = "md_wla.wla_environment.v2"
NATIVE_SCHEMA = "md_wla.wla_native_wheels.v1"
MODEL_V2_PROFILE = "torch-2.11.0-cusparselt-0.8.1.post1"
COMPATIBILITY_DISTRIBUTION = "nvidia_cusparselt_cu13"
COMPATIBILITY_VERSION = "0.8.1.post1"
COMPATIBILITY_FILENAME = "nvidia_cusparselt_cu13-0.8.1.post1-py3-none-manylinux2014_aarch64.whl"
COMPATIBILITY_SHA256 = "a09083b10c1290385107431c834d623580ff53df7dd5acd9b25f724e67fba8bf"
COMPATIBILITY_TAG = "py3-none-manylinux2014_aarch64"
PROJECT_DISTRIBUTIONS = {
    "bridge": {"md_wla_bridge_runtime", "md_wla_deployment_runtime"},
    "model": {"md_wla", "md_wla_deployment_runtime"},
}
NATIVE_DISTRIBUTIONS = {
    "torch", "torchvision", "triton", "causal_conv1d", "fla_core",
    "flash_linear_attention",
}
NATIVE_VERSIONS = {
    "torch": "2.11.0",
    "torchvision": "0.26.0+cu130",
    "triton": "3.7.1",
    "causal_conv1d": "1.6.2.post1+cu13torch2.11cxx11abitrue",
    "fla_core": "0.5.2",
    "flash_linear_attention": "0.5.2",
}
# Exact six owner-supplied artifacts audited for the current Thor delivery.
APPROVED_NATIVE_SHA256 = {
    "torch": "f99924682ef0aa6a4ab3b1b76f40dc6e273fca09f367d15a524266db100a723f",
    "torchvision": "e2b39db78be674ee4ce7e921f54b70e5c281594c9267d981c061684ed38df936",
    "triton": "066c447859930f07988e4da6278f11fb722dad2af6d0b6b4a23b101046e58db9",
    "causal_conv1d": "b6f2c05442dedc46e1f3492e65721cb8ba2ddec442853f3c78c3b33e5ce0ea61",
    "fla_core": "b08eb086565112a52608e97d92fc74da5a33bfb5d341dcafc6e87ead768a4e18",
    "flash_linear_attention": "a9b1dc1d3ecb1f773fb6fb75d6e93205d94f8df78c4154ef2ba1e24ab7d78fe2",
}
_HASH = re.compile(r"[0-9a-f]{64}")
REQUIRED_FLA_CUMSUM_SHA256 = "1fca8a60ea2620c24374dfac98b9c2cc4b102e499fc757455ea979adde82ebd0"
_PIN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*(?:\[[A-Za-z0-9._,-]+\])?==[A-Za-z0-9][A-Za-z0-9._+!-]*")

BRIDGE_MD_WLA_MODULES = (
    "contracts/actions.py", "contracts/state.py",
    "data/brainco_sonic10.py", "data/brainco_sonic10_manifest.py",
    "data/brainco_sonic10_normalization.py", "data/cosmos25/catalog.py",
    "data/cosmos25/mapping.py", "data/cosmos25/semantics.py",
    "data/embodiments/base.py", "data/embodiments/registry.py",
    "data/lerobot_dataset.py", "data/lerobot_reader.py", "data/lerobot_spec.py",
    "data/manifest.py", "data/normalization.py", "data/revo2_native.py", "data/video.py",
    "deploy/brainco/action_clock.py", "deploy/brainco/bundle.py",
    "deploy/brainco/clients.py", "deploy/brainco/contract.py",
    "deploy/brainco/hand_mapping.py", "deploy/brainco/live.py",
    "deploy/brainco/observation.py", "deploy/brainco/operator.py",
    "deploy/brainco/profiles.py", "deploy/brainco/site.py",
    "deploy/brainco/transport.py", "deploy/brainco/wire.py",
    "deploy/revo2/bundle.py", "deploy/revo2/contract.py",
    "deploy/revo2/environment.py", "deploy/revo2/normalization.py",
    "deploy/revo2/observation.py", "models/action/codec.py",
    "training/brainco_action.py",
)


def _canonical(name: str) -> str:
    return re.sub(r"[-_.]+", "_", name).lower()


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _tree_sha256(root: Path, paths: list[Path] | None = None) -> str:
    digest = hashlib.sha256()
    selected = paths if paths is not None else [p for p in root.rglob("*") if p.is_file()]
    for path in sorted(selected, key=lambda p: p.relative_to(root).as_posix()):
        relative = path.relative_to(root).as_posix()
        digest.update(relative.encode() + b"\0")
        digest.update(path.read_bytes())
    return digest.hexdigest()


def _regular(path: Path, label: str) -> None:
    if path.is_symlink():
        raise SystemExit(f"symlink not allowed for {label}: {path}")
    if not path.is_file():
        raise SystemExit(f"{label} missing: {path}")


def _wheel_metadata(path: Path) -> tuple[str, str, list[str]]:
    try:
        with zipfile.ZipFile(path) as archive:
            names = [n for n in archive.namelist() if n.count("/") == 1 and n.endswith(".dist-info/METADATA")]
            if len(names) != 1:
                raise ValueError("expected exactly one METADATA")
            message = BytesParser().parsebytes(archive.read(names[0]))
    except (OSError, ValueError, KeyError, zipfile.BadZipFile) as error:
        raise SystemExit(f"invalid wheel metadata: {path.name}: {error}") from error
    if not message.get("Name") or not message.get("Version"):
        raise SystemExit(f"invalid wheel metadata: {path.name}: missing Name or Version")
    return _canonical(message["Name"]), message["Version"], message.get_all("Requires-Dist", [])


def _source_identity(root: Path, content_sha256: str) -> dict:
    def git(*argv):
        return subprocess.run(["git", "-C", str(root), *argv], capture_output=True, text=True)
    top = git("rev-parse", "--show-toplevel")
    # A source snapshot nested below another repository must never inherit that
    # parent's revision. Only an actual repository root supplies Git identity.
    is_root = top.returncode == 0 and Path(top.stdout.strip()).resolve() == root.resolve()
    revision = git("rev-parse", "HEAD") if is_root else None
    tracked = git("status", "--porcelain", "--untracked-files=no") if is_root else None
    all_status = git("status", "--porcelain", "--untracked-files=normal") if is_root else None
    lines = all_status.stdout.splitlines() if all_status is not None and all_status.returncode == 0 else None
    return {
        "path": str(root),
        "revision": revision.stdout.strip() if revision is not None and revision.returncode == 0 else None,
        "tracked_dirty": bool(tracked.stdout.strip()) if tracked is not None and tracked.returncode == 0 else None,
        "worktree_dirty": bool(lines) if lines is not None else None,
        "untracked_present": any(x.startswith("?? ") for x in lines) if lines is not None else None,
        "selected_content_sha256": content_sha256,
    }


def _validate_requirements(path: Path) -> None:
    _regular(path, "requirements")
    for number, raw in enumerate(path.read_text().splitlines(), 1):
        line = raw.split("#", 1)[0].strip()
        if line and not _PIN.fullmatch(line):
            raise SystemExit(f"requirements must contain only pinned registry packages; line {number}: {raw!r}")


def _require_pin(path: Path, distribution: str, version: str) -> None:
    pins = {
        _canonical(line.split("==", 1)[0].split("[", 1)[0]): line.split("==", 1)[1]
        for raw in path.read_text().splitlines()
        if (line := raw.split("#", 1)[0].strip())
    }
    if pins.get(_canonical(distribution)) != version:
        raise SystemExit(f"required compatibility pin missing: {distribution}=={version}")


def _copy(source: Path, target: Path) -> None:
    _regular(source, "source file")
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)


def _md_wla_import_closure(source_root: Path, seeds: tuple[str, ...]) -> list[str]:
    """Expand static md_wla imports while leaving copied initializers empty."""
    pending = list(seeds)
    found = set()
    while pending:
        relative = pending.pop()
        if relative in found:
            continue
        path = source_root / relative
        _regular(path, "md_wla source module")
        found.add(relative)
        module = "md_wla." + relative[:-3].replace("/", ".")
        package = module.rsplit(".", 1)[0]
        try:
            tree = ast.parse(path.read_text())
        except (SyntaxError, UnicodeError) as error:
            raise SystemExit(f"cannot inspect imports in {path}: {error}") from error
        candidates = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                candidates.update(alias.name for alias in node.names if alias.name.startswith("md_wla."))
            elif isinstance(node, ast.ImportFrom):
                base = node.module or ""
                if node.level:
                    parts = package.split(".")
                    base = ".".join(parts[:len(parts) - node.level + 1] + ([base] if base else []))
                if base.startswith("md_wla"):
                    candidates.add(base)
                    candidates.update(base + "." + alias.name for alias in node.names if alias.name != "*")
        for candidate in candidates:
            stem = candidate.removeprefix("md_wla.").replace(".", "/")
            file_candidate = source_root / (stem + ".py")
            init_candidate = source_root / stem / "__init__.py"
            if file_candidate.is_file():
                pending.append(stem + ".py")
            elif init_candidate.is_file():
                pending.append(stem + "/__init__.py")
    return sorted(found)


def _project(root: Path, name: str, version: str, dependencies: list[str], packages: list[str]) -> None:
    (root / "pyproject.toml").write_text(
        '[build-system]\nrequires=["setuptools>=70","wheel"]\nbuild-backend="setuptools.build_meta"\n\n'
        f'[project]\nname={name!r}\nversion={version!r}\nrequires-python=">=3.12,<3.13"\n'
        f'dependencies={dependencies!r}\n\n[tool.setuptools]\npackages={packages!r}\ninclude-package-data=false\n'
    )


def _stage_deployment(root: Path, version: str, role_version: str, role: str) -> Path:
    project = root / "deployment"
    packages = []
    for package in ("md_wla_common", "md_wla_thor"):
        source_root = REPO / "src" / package
        for source in source_root.rglob("*.py"):
            _copy(source, project / source.relative_to(REPO / "src"))
        packages.extend(
            str(p.relative_to(project)).replace("/", ".") for p in (project / package).rglob("*")
            if p.is_dir() and (p / "__init__.py").is_file()
        )
        packages.append(package)
    role_distribution = "md-wla" if role == "model" else "md-wla-bridge-runtime"
    _project(project, "md-wla-deployment-runtime", version,
             [f"{role_distribution}=={role_version}"], sorted(set(packages)))
    return project


def _stage_bridge(root: Path, mondo: Path, sonic: Path, revo2: Path, version: str) -> tuple[Path, list[Path]]:
    project = root / "bridge"
    selected: list[Path] = []
    packages = {"md_wla"}
    for relative in _md_wla_import_closure(mondo / "src/md_wla", BRIDGE_MD_WLA_MODULES):
        source = mondo / "src/md_wla" / relative
        selected.append(source)
        target = project / "md_wla" / relative
        _copy(source, target)
        parent = target.parent
        while parent != project:
            packages.add(str(parent.relative_to(project)).replace("/", "."))
            (parent / "__init__.py").touch(exist_ok=True)
            parent = parent.parent
    for relative in ("gear_sonic/__init__.py", "gear_sonic/camera/__init__.py", "gear_sonic/camera/sensor_server.py"):
        _copy(sonic / relative, project / relative)
    packages.update(("gear_sonic", "gear_sonic.camera"))
    (project / "revo2_control").mkdir(parents=True)
    (project / "revo2_control/__init__.py").write_text("")
    for name in ("sonic_contract.py", "sonic_physical_agent.py", "safety.py"):
        _copy(revo2 / name, project / "revo2_control" / name)
    packages.add("revo2_control")
    dependencies = [line.strip() for line in ROLE_REQUIREMENTS["bridge"].read_text().splitlines()
                    if line.strip() and not line.lstrip().startswith("#")]
    _project(project, "md-wla-bridge-runtime", version, dependencies, sorted(packages))
    return project, selected


def _stage_model(root: Path, mondo: Path, version: str, native_versions: dict[str, str]) -> tuple[Path, list[Path]]:
    project = root / "model"
    source_root = mondo / "src/md_wla"
    selected = sorted(source_root.rglob("*.py"))
    packages = set()
    for source in selected:
        relative = source.relative_to(mondo / "src")
        _copy(source, project / relative)
    for directory in (project / "md_wla").rglob("*"):
        if directory.is_dir() and (directory / "__init__.py").is_file():
            packages.add(str(directory.relative_to(project)).replace("/", "."))
    packages.add("md_wla")
    dependencies = [line.strip() for line in ROLE_REQUIREMENTS["model"].read_text().splitlines()
                    if line.strip() and not line.lstrip().startswith("#")]
    dependencies += [f"{name.replace('_', '-')}=={native_versions[name]}" for name in sorted(NATIVE_DISTRIBUTIONS)]
    # Preserve the authoritative distribution identity used by provenance gates.
    _project(project, "md-wla", version, dependencies, sorted(packages))
    return project, selected


def _wheel_tags(path: Path) -> set[str]:
    try:
        with zipfile.ZipFile(path) as archive:
            names = [n for n in archive.namelist() if n.count("/") == 1 and n.endswith(".dist-info/WHEEL")]
            if len(names) != 1:
                raise ValueError("expected exactly one WHEEL")
            message = BytesParser().parsebytes(archive.read(names[0]))
    except (OSError, ValueError, KeyError, zipfile.BadZipFile) as error:
        raise SystemExit(f"invalid wheel tags: {path.name}: {error}") from error
    return set(message.get_all("Tag", []))


def _safe_path(root: Path, relative: str, label: str) -> Path:
    """Return a receipt path only when every existing component is non-link."""
    pure = PurePosixPath(relative)
    if pure.is_absolute() or not pure.parts or ".." in pure.parts or "." in pure.parts:
        raise SystemExit(f"unsafe {label} path")
    path = root
    for part in pure.parts:
        path = path / part
        if os.path.lexists(path) and path.is_symlink():
            raise SystemExit(f"symlink not allowed for {label}: {path}")
    return path


def _recursive_delivery_wheels(root: Path) -> set[str]:
    """List all delivery wheels while rejecting symlinked directories."""
    wheels = set()
    for current, directories, files in os.walk(root, followlinks=False):
        current_path = Path(current)
        for directory in directories:
            path = current_path / directory
            if path.is_symlink():
                raise SystemExit(f"symlinked delivery directory not allowed: {path}")
        for filename in files:
            path = current_path / filename
            if path.is_symlink():
                raise SystemExit(f"symlinked delivery file not allowed: {path}")
            if filename.endswith(".whl"):
                wheels.add(path.relative_to(root).as_posix())
    return wheels


def _verify_compatibility_wheel(path: Path) -> dict:
    """Validate the one byte-exact official v2 compatibility artifact."""
    _regular(path, "compatibility wheel")
    if path.name != COMPATIBILITY_FILENAME:
        raise SystemExit("compatibility wheel filename mismatch")
    if _sha256(path) != COMPATIBILITY_SHA256:
        raise SystemExit("compatibility wheel hash mismatch")
    distribution, version, _ = _wheel_metadata(path)
    if distribution != COMPATIBILITY_DISTRIBUTION or version != COMPATIBILITY_VERSION:
        raise SystemExit("compatibility wheel metadata mismatch")
    if _wheel_tags(path) != {COMPATIBILITY_TAG}:
        raise SystemExit("compatibility wheel tag mismatch")
    try:
        with zipfile.ZipFile(path) as archive:
            infos = archive.infolist()
            names = [info.filename for info in infos]
            if len(names) != len(set(names)):
                raise ValueError("duplicate archive member")
            for name in names:
                pure = PurePosixPath(name)
                if pure.is_absolute() or ".." in pure.parts or "\\" in name:
                    raise ValueError("unsafe archive member")
            records = [name for name in names if name.count("/") == 1 and name.endswith(".dist-info/RECORD")]
            if len(records) != 1:
                raise ValueError("expected exactly one RECORD")
            rows = list(csv.reader(io.StringIO(archive.read(records[0]).decode("utf-8"))))
            if any(len(row) != 3 for row in rows) or len(rows) != len(names):
                raise ValueError("incomplete RECORD")
            recorded = {}
            for record_name, digest, size in rows:
                if record_name in recorded:
                    raise ValueError("duplicate RECORD entry")
                recorded[record_name] = (digest, size)
            if set(recorded) != set(names):
                raise ValueError("RECORD file set mismatch")
            for name in names:
                digest, size = recorded[name]
                if name == records[0]:
                    if digest or size:
                        raise ValueError("RECORD self-entry must be unhashed")
                    continue
                data = archive.read(name)
                expected = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()
                if digest != "sha256=" + expected or size != str(len(data)):
                    raise ValueError(f"RECORD mismatch for {name}")
    except (OSError, UnicodeError, ValueError, KeyError, zipfile.BadZipFile) as error:
        raise SystemExit(f"invalid compatibility wheel RECORD: {error}") from error
    return {"distribution": distribution, "version": version, "tag": COMPATIBILITY_TAG}


def _verify_native_records(directory: Path, receipt: dict) -> dict:
    """Validate native receipt and wheels rooted at directory without mutation."""
    if directory.is_symlink() or not directory.is_dir():
        raise SystemExit(f"native wheel directory missing or is a symlink: {directory}")
    if receipt.get("schema") != NATIVE_SCHEMA:
        raise SystemExit("unsupported native wheel receipt schema")
    target = receipt.get("target")
    if not isinstance(target, dict):
        raise SystemExit("invalid native target")
    expected_target = {"python_tag": "cp312", "platform": "manylinux_2_27_aarch64", "platform_is_nominal_target": True, "cuda": "13.0", "torch": "2.11.0", "torchvision": "0.26.0+cu130", "triton": "3.7.1"}
    if any(target.get(key) != value for key, value in expected_target.items()):
        raise SystemExit(f"native target mismatch: expected {expected_target!r}")
    patches = receipt.get("patches")
    for name in ("causal-conv1d", "fla-core", "flash-linear-attention"):
        if not isinstance(patches, dict) or not isinstance(patches.get(name), str) or not patches[name].strip():
            raise SystemExit(f"missing patch identity: {name}")
    required_fla_hash = REQUIRED_FLA_CUMSUM_SHA256
    if required_fla_hash not in patches["fla-core"]:
        raise SystemExit("fla-core patch identity does not bind the required cumsum source hash")
    records = receipt.get("wheels")
    if not isinstance(records, dict):
        raise SystemExit("invalid native wheels record")
    wheel_root = directory / "native-wheels"
    if wheel_root.is_symlink():
        raise SystemExit(f"symlink not allowed for native wheel directory: {wheel_root}")
    if not wheel_root.is_dir():
        wheel_root = directory
    actual = {p.name for p in wheel_root.glob("*.whl")}
    if actual != set(records):
        raise SystemExit("native delivery contains missing or extra wheel files")
    versions = {}
    distributions = set()
    for name, record in records.items():
        if Path(name).name != name or not name.endswith(".whl") or not isinstance(record, dict):
            raise SystemExit("unsafe native wheel record")
        path = wheel_root / name
        _regular(path, "native wheel")
        digest = record.get("sha256")
        if not isinstance(digest, str) or not _HASH.fullmatch(digest) or _sha256(path) != digest:
            raise SystemExit(f"native wheel hash mismatch: {name}")
        distribution, version, requires = _wheel_metadata(path)
        recorded_distribution = record.get("distribution")
        if (not isinstance(recorded_distribution, str)
                or _canonical(recorded_distribution) != distribution
                or record.get("version") != version):
            raise SystemExit(f"native wheel metadata mismatch: {name}")
        tags = _wheel_tags(path)
        if distribution == "fla_core":
            try:
                with zipfile.ZipFile(path) as archive:
                    patched = hashlib.sha256(archive.read("fla/ops/utils/cumsum.py")).hexdigest()
            except (KeyError, zipfile.BadZipFile) as error:
                raise SystemExit("fla-core wheel missing patched cumsum source") from error
            if patched != required_fla_hash:
                raise SystemExit("fla-core patched cumsum source hash mismatch")
        if distribution in {"torch", "torchvision"} and not any(tag.startswith("cp312-cp312-manylinux_2_28_aarch64") for tag in tags):
            raise SystemExit(f"native wheel platform mismatch: {name}")
        if distribution == "triton" and not any(tag.startswith("cp312-cp312-manylinux_2_2") and tag.endswith("_aarch64") for tag in tags):
            raise SystemExit(f"native wheel platform mismatch: {name}")
        if distribution == "causal_conv1d" and not any(tag.startswith("cp312-cp312-linux_aarch64") for tag in tags):
            raise SystemExit(f"native wheel platform mismatch: {name}")
        if distribution in {"fla_core", "flash_linear_attention"} and "py3-none-any" not in tags:
            raise SystemExit(f"native wheel platform mismatch: {name}")
        if distribution in distributions:
            raise SystemExit(f"duplicate native distribution: {distribution}")
        approved_hash = APPROVED_NATIVE_SHA256.get(distribution)
        if digest != approved_hash:
            raise SystemExit(f"native artifact is not the approved audited input: {name}")
        distributions.add(distribution)
        versions[distribution] = version
    if distributions != NATIVE_DISTRIBUTIONS:
        raise SystemExit("native receipt does not contain exactly the required distributions")
    if versions != NATIVE_VERSIONS:
        raise SystemExit("native wheel versions do not match the approved set")
    return {"receipt": receipt, "wheels": [wheel_root / n for n in sorted(records)], "versions": versions}


def verify_native_delivery(directory: Path) -> dict:
    directory = Path(directory)
    if directory.is_symlink() or not directory.is_dir():
        raise SystemExit(f"native wheel directory missing or is a symlink: {directory}")
    receipt_path = directory / "native-wheel-receipt.json"
    _regular(receipt_path, "native wheel receipt")
    try:
        receipt = json.loads(receipt_path.read_text())
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise SystemExit(f"invalid native wheel receipt: {error}") from error
    return _verify_native_records(directory, receipt)


def build(args) -> dict:
    role = args.role
    mondo = args.mondo_wla.resolve()
    if not (mondo / "src/md_wla").is_dir():
        raise SystemExit(f"invalid --mondo-wla source: {mondo}")
    compatibility_path = getattr(args, "compatibility_wheel", None)
    if role == "model" and compatibility_path is None:
        raise SystemExit("new model builds require --compatibility-wheel")
    native = verify_native_delivery(args.native_wheel_dir) if role == "model" else None
    compatibility = None
    if compatibility_path is not None:
        if role != "model":
            raise SystemExit("bridge build must not use a compatibility wheel")
        compatibility_path = Path(compatibility_path).expanduser().absolute()
        compatibility = _verify_compatibility_wheel(compatibility_path)
    requirements_source = ROLE_REQUIREMENTS[role].resolve()
    _validate_requirements(requirements_source)
    raw_output = args.output.expanduser().absolute()
    if os.path.lexists(raw_output) and raw_output.is_symlink():
        raise SystemExit(f"output directory must not be a symlink: {raw_output}")
    output = raw_output.resolve()
    if output.exists() and (not output.is_dir() or any(output.iterdir())):
        raise SystemExit(f"output directory must be a fresh empty directory: {output}")
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=f"wla-{role}-build-") as temporary:
        staging = Path(temporary)
        if role == "bridge":
            role_project, selected = _stage_bridge(staging, mondo, args.sonic.resolve(), args.revo2.resolve(), "1.0.0+placeholder")
        else:
            role_project, selected = _stage_model(staging, mondo, "1.0.0+placeholder", native["versions"])
        source_hash = _tree_sha256(mondo, selected)
        sonic_hash = revo2_hash = None
        if role == "bridge":
            sonic_files = [args.sonic.resolve() / relative for relative in (
                "gear_sonic/__init__.py", "gear_sonic/camera/__init__.py",
                "gear_sonic/camera/sensor_server.py",
            )]
            revo2_files = [args.revo2.resolve() / name for name in (
                "sonic_contract.py", "sonic_physical_agent.py", "safety.py",
            )]
            sonic_hash = _tree_sha256(args.sonic.resolve(), sonic_files)
            revo2_hash = _tree_sha256(args.revo2.resolve(), revo2_files)
        requirements_hash = _sha256(requirements_source)
        native_hashes = (
            sorted(record["sha256"] for record in native["receipt"]["wheels"].values())
            if native else []
        )
        digest_inputs = list(filter(None, (source_hash, sonic_hash, revo2_hash,
                                                   requirements_hash, *native_hashes)))
        if compatibility:
            _validate_requirements(MODEL_OVERRIDES)
            _require_pin(requirements_source, "nvidia-cusparselt-cu13", COMPATIBILITY_VERSION)
            _require_pin(MODEL_OVERRIDES, "triton", "3.7.1")
            _require_pin(MODEL_OVERRIDES, "nvidia-cusparselt-cu13", COMPATIBILITY_VERSION)
            digest_inputs.extend((COMPATIBILITY_SHA256, _sha256(MODEL_OVERRIDES), MODEL_V2_PROFILE))
        role_digest = hashlib.sha256("\0".join(digest_inputs).encode()).hexdigest()
        role_version = f"1.0.0+{role_digest[:12]}"
        shutil.rmtree(staging)
        staging.mkdir()
        if role == "bridge":
            role_project, selected = _stage_bridge(staging, mondo, args.sonic.resolve(), args.revo2.resolve(), role_version)
        else:
            role_project, selected = _stage_model(staging, mondo, role_version, native["versions"])
        deployment_hash = _tree_sha256(REPO / "src", [p for n in ("md_wla_common", "md_wla_thor") for p in (REPO / "src" / n).rglob("*.py")])
        deployment_version = f"1.0.0+{deployment_hash[:12]}"
        deployment_project = _stage_deployment(staging, deployment_version, role_version, role)
        for project in (role_project, deployment_project):
            subprocess.run(["uvx", "--from", "build", "--with", "setuptools", "--with", "wheel",
                            "pyproject-build", "--wheel", "--no-isolation",
                            "--outdir", str(output), str(project)], check=True)
    requirements = output / "requirements.txt"
    shutil.copy2(requirements_source, requirements)
    native_records = {}
    if role == "model":
        _validate_requirements(MODEL_OVERRIDES)
        shutil.copy2(MODEL_OVERRIDES, output / "overrides.txt")
    compatibility_records = {}
    if compatibility:
        compatibility_output = output / "compatibility"
        compatibility_output.mkdir()
        copied = compatibility_output / COMPATIBILITY_FILENAME
        shutil.copy2(compatibility_path, copied)
        compatibility_records[f"compatibility/{COMPATIBILITY_FILENAME}"] = {
            "sha256": _sha256(copied), **compatibility,
        }
    if native:
        native_output = output / "native"
        native_output.mkdir()
        for wheel in native["wheels"]:
            shutil.copy2(wheel, native_output / wheel.name)
            native_records[f"native/{wheel.name}"] = _sha256(native_output / wheel.name)
    wheels = sorted(output.glob("*.whl"))
    metadata = {_wheel_metadata(p)[0]: _wheel_metadata(p)[1] for p in wheels}
    if set(metadata) != PROJECT_DISTRIBUTIONS[role]:
        raise SystemExit("unexpected project wheel distributions")
    receipt = {
        "schema": SCHEMA_V2 if compatibility else SCHEMA, "role": role,
        "sources": {
            "mondo_wla": _source_identity(mondo, source_hash),
            "md_wla_deployment": {**_source_identity(REPO, deployment_hash), "selected_content_sha256": deployment_hash},
            **({
                "sonic": _source_identity(args.sonic.resolve(), sonic_hash),
                "revo2": _source_identity(args.revo2.resolve(), revo2_hash),
            } if role == "bridge" else {}),
        },
        "requirements": {"path": "requirements.txt", "sha256": _sha256(requirements)},
        "project_wheels": {p.name: _sha256(p) for p in wheels},
        "native_wheels": native_records,
        "native_receipt": native["receipt"] if native else None,
        "compatibility_wheels": compatibility_records,
        "compatibility_profile": MODEL_V2_PROFILE if compatibility else None,
        "overrides": ({"path": "overrides.txt", "sha256": _sha256(output / "overrides.txt")}
                      if role == "model" else None),
    }
    (output / "wla-receipt.json").write_text(json.dumps(receipt, indent=2, sort_keys=True) + "\n")
    return receipt


def verify_delivery(output: Path) -> dict:
    output = Path(output)
    if output.is_symlink() or not output.is_dir():
        raise SystemExit(f"delivery directory missing or is a symlink: {output}")
    receipt_path = output / "wla-receipt.json"
    _regular(receipt_path, "WLA receipt")
    try:
        receipt = json.loads(receipt_path.read_text())
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise SystemExit(f"invalid WLA receipt: {error}") from error
    role = receipt.get("role")
    schema = receipt.get("schema")
    if schema not in {SCHEMA, SCHEMA_V2} or role not in PROJECT_DISTRIBUTIONS:
        raise SystemExit("unsupported WLA delivery receipt")
    if schema == SCHEMA_V2 and role != "model":
        raise SystemExit("v2 compatibility receipt is model-only")
    req = receipt.get("requirements")
    if not isinstance(req, dict) or req.get("path") != "requirements.txt" or not _HASH.fullmatch(str(req.get("sha256", ""))):
        raise SystemExit("invalid requirements receipt")
    requirements = output / "requirements.txt"
    _regular(requirements, "requirements")
    if _sha256(requirements) != req["sha256"]:
        raise SystemExit("requirements hash mismatch")
    _validate_requirements(requirements)
    project = receipt.get("project_wheels")
    native = receipt.get("native_wheels")
    if not isinstance(project, dict) or not isinstance(native, dict):
        raise SystemExit("invalid wheel records")
    if {p.name for p in output.glob("*.whl")} != set(project):
        raise SystemExit("delivery contains missing or extra project wheels")
    compatibility = receipt.get("compatibility_wheels", {})
    if not isinstance(compatibility, dict):
        raise SystemExit("invalid compatibility wheel records")
    if schema == SCHEMA and compatibility:
        raise SystemExit("v1 delivery must not contain compatibility wheels")
    if schema == SCHEMA_V2:
        if receipt.get("compatibility_profile") != MODEL_V2_PROFILE or set(compatibility) != {f"compatibility/{COMPATIBILITY_FILENAME}"}:
            raise SystemExit("invalid v2 compatibility profile or wheel set")
    elif receipt.get("compatibility_profile") is not None:
        raise SystemExit("v1 delivery must not contain a compatibility profile")
    distributions = set()
    wheels = []
    artifact_identities = {}
    combined = {**project, **native}
    for relative, digest in combined.items():
        if not isinstance(relative, str) or not isinstance(digest, str) or not _HASH.fullmatch(digest):
            raise SystemExit("unsafe wheel receipt record")
        path = _safe_path(output, relative, "wheel")
        _regular(path, "wheel")
        if _sha256(path) != digest:
            raise SystemExit(f"wheel hash mismatch: {relative}")
        distribution, version, _ = _wheel_metadata(path)
        if distribution in artifact_identities:
            raise SystemExit(f"duplicate wheel distribution: {distribution}")
        artifact_identities[distribution] = {
            "version": version, "path": str(path.resolve()), "sha256": digest,
        }
        if relative in project:
            distributions.add(distribution)
        wheels.append(path)
    for relative, record in compatibility.items():
        if not isinstance(relative, str) or not isinstance(record, dict):
            raise SystemExit("unsafe compatibility wheel receipt record")
        path = _safe_path(output, relative, "compatibility wheel")
        identity = _verify_compatibility_wheel(path)
        if record != {"sha256": COMPATIBILITY_SHA256, **identity}:
            raise SystemExit("compatibility wheel receipt mismatch")
        distribution = _canonical(identity["distribution"])
        if distribution in artifact_identities:
            raise SystemExit(f"duplicate wheel distribution: {distribution}")
        artifact_identities[distribution] = {
            "version": identity["version"], "path": str(path.resolve()),
            "sha256": record["sha256"],
        }
        wheels.append(path)
    compatibility_root = output / "compatibility"
    if compatibility_root.is_symlink():
        raise SystemExit("symlink not allowed for compatibility wheel directory")
    actual_compatibility = ({f"compatibility/{p.name}" for p in compatibility_root.glob("*.whl")}
                            if compatibility_root.is_dir() else set())
    if actual_compatibility != set(compatibility):
        raise SystemExit("delivery contains missing or extra compatibility wheels")
    expected_delivery_wheels = set(project) | set(native) | set(compatibility)
    if _recursive_delivery_wheels(output) != expected_delivery_wheels:
        raise SystemExit("delivery contains missing or extra wheel files")
    if distributions != PROJECT_DISTRIBUTIONS[role]:
        raise SystemExit("project wheel distribution mismatch")
    override = receipt.get("overrides")
    if role == "model":
        if not isinstance(override, dict) or override.get("path") != "overrides.txt" or not _HASH.fullmatch(str(override.get("sha256", ""))):
            raise SystemExit("invalid model overrides receipt")
        override_path = output / "overrides.txt"
        _regular(override_path, "model overrides")
        if _sha256(override_path) != override["sha256"]:
            raise SystemExit("model overrides hash mismatch")
        _validate_requirements(override_path)
        if schema == SCHEMA_V2:
            _require_pin(requirements, "nvidia-cusparselt-cu13", COMPATIBILITY_VERSION)
            _require_pin(override_path, "triton", "3.7.1")
            _require_pin(override_path, "nvidia-cusparselt-cu13", COMPATIBILITY_VERSION)
    elif override is not None:
        raise SystemExit("bridge delivery must not contain model overrides")
    expected_native = NATIVE_DISTRIBUTIONS if role == "model" else set()
    native_distributions = {_wheel_metadata(output / p)[0] for p in native}
    if native_distributions != expected_native:
        raise SystemExit("native wheel distribution mismatch")
    if role == "model":
        embedded_native = receipt.get("native_receipt")
        if not isinstance(embedded_native, dict):
            raise SystemExit("missing embedded native receipt")
        validated_native = _verify_native_records(output / "native", embedded_native)
        expected_hashes = {Path(relative).name: digest for relative, digest in native.items()}
        embedded_hashes = embedded_native.get("wheels", {})
        if expected_hashes != {name: record.get("sha256") for name, record in embedded_hashes.items()}:
            raise SystemExit("embedded native receipt hashes do not match delivery receipt")
        if {path.name for path in validated_native["wheels"]} != set(expected_hashes):
            raise SystemExit("embedded native receipt wheel set mismatch")
    elif receipt.get("native_receipt") is not None:
        raise SystemExit("bridge delivery must not contain an embedded native receipt")
    sources = receipt.get("sources")
    if not isinstance(sources, dict):
        raise SystemExit("invalid source identities")
    source = sources.get("md_wla_deployment", {})
    current = _tree_sha256(REPO / "src", [p for n in ("md_wla_common", "md_wla_thor") for p in (REPO / "src" / n).rglob("*.py")])
    if source.get("selected_content_sha256") != current:
        raise SystemExit("checkout deployment runtime content mismatch")
    selected = []
    for name in (("mondo_wla", "sonic", "revo2") if role == "bridge" else ("mondo_wla",)):
        identity = sources.get(name)
        digest = identity.get("selected_content_sha256") if isinstance(identity, dict) else None
        if not isinstance(digest, str) or not _HASH.fullmatch(digest):
            raise SystemExit(f"invalid selected source identity: {name}")
        selected.append(digest)
    selected.append(req["sha256"])
    if role == "model":
        selected.extend(sorted(native.values()))
        if schema == SCHEMA_V2:
            selected.extend((COMPATIBILITY_SHA256, override["sha256"], MODEL_V2_PROFILE))
    expected_role_version = "1.0.0+" + hashlib.sha256("\0".join(selected).encode()).hexdigest()[:12]
    expected_deployment_version = "1.0.0+" + current[:12]
    versions_by_distribution = {
        _wheel_metadata(output / name)[0]: _wheel_metadata(output / name)[1]
        for name in project
    }
    role_distribution = "md_wla" if role == "model" else "md_wla_bridge_runtime"
    if versions_by_distribution.get(role_distribution) != expected_role_version:
        raise SystemExit("role wheel version does not match bound inputs")
    if versions_by_distribution.get("md_wla_deployment_runtime") != expected_deployment_version:
        raise SystemExit("deployment wheel version does not match checkout content")
    return {
        "role": role, "receipt": receipt, "requirements": requirements, "wheels": wheels,
        "artifact_identities": artifact_identities,
    }


def _dependency_violations(python: Path) -> list[dict]:
    """Return installed metadata requirement violations using packaging semantics."""
    program = r'''
import importlib.metadata as metadata
import json
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

installed = {
    canonicalize_name(dist.metadata["Name"]): dist.version
    for dist in metadata.distributions()
    if dist.metadata.get("Name")
}
violations = []
for dist in metadata.distributions():
    owner = dist.metadata.get("Name")
    if not owner:
        continue
    for raw in dist.requires or []:
        requirement = Requirement(raw)
        if requirement.marker is not None and not requirement.marker.evaluate({"extra": ""}):
            continue
        name = canonicalize_name(requirement.name)
        version = installed.get(name)
        if version is None or (requirement.specifier and version not in requirement.specifier):
            violations.append({
                "distribution": canonicalize_name(owner),
                "distribution_version": dist.version,
                "requirement": raw,
                "required_distribution": name,
                "required_specifier": str(requirement.specifier),
                "installed_version": version,
            })
print(json.dumps(violations, sort_keys=True))
'''
    result = subprocess.run([str(python), "-c", program], capture_output=True, text=True)
    if result.returncode:
        raise SystemExit(
            "could not perform structured installed-metadata validation: "
            + (result.stderr.strip() or f"exit {result.returncode}")
        )
    try:
        violations = json.loads(result.stdout)
    except json.JSONDecodeError as error:
        raise SystemExit("invalid structured metadata validation output") from error
    if not isinstance(violations, list) or any(not isinstance(item, dict) for item in violations):
        raise SystemExit("invalid structured metadata violations")
    return violations


def _raw_check_matches_exceptions(stdout: str, stderr: str, expected_count: int) -> bool:
    """Require raw uv diagnostics to contain exactly the audited conflicts."""
    lines = [line.strip() for line in (stdout + "\n" + stderr).splitlines() if line.strip()]
    administrative = re.compile(
        rf"(?:Using Python .+|Checked \d+ packages? in .+|Found {expected_count} incompatibilit(?:y|ies))"
    )
    diagnostics = [line for line in lines if administrative.fullmatch(line) is None]
    # uv may render the audited platform_system marker in its normalized
    # sys_platform form. Keep markerless v1 output compatible, but accept no
    # markers beyond these two semantically equivalent Linux predicates.
    linux_marker = (
        r"(?: ; (?:platform_system == ['\"]Linux['\"]|"
        r"sys_platform == ['\"]linux['\"]))?"
    )
    patterns = [re.compile(
        r"(?:The package )?`?torch(?:==2\.11\.0)?`? requires "
        r"`?triton==3\.6\.0" + linux_marker
        + r"`?, but `?(?:triton==)?3\.7\.1`? is installed\.?"
    )]
    if expected_count == 2:
        patterns.append(re.compile(
            r"(?:The package )?`?torch(?:==2\.11\.0)?`? requires "
            r"`?nvidia-cusparselt-cu13==0\.8\.0" + linux_marker
            + r"`?, but `?(?:nvidia-cusparselt-cu13==)?0\.8\.1\.post1`? is installed\.?"
        ))
    return len(diagnostics) == expected_count and all(
        sum(pattern.fullmatch(line) is not None for line in diagnostics) == 1
        for pattern in patterns
    )


def _raw_check_is_only_triton_exception(stdout: str, stderr: str) -> bool:
    return _raw_check_matches_exceptions(stdout, stderr, 1)


def _accepted_model_triton_exception(
    verified: dict, violations: list[dict], raw_stdout: str, raw_stderr: str
) -> bool:
    """Accept only the audited Torch 2.11.0 -> Triton 3.6.0 metadata conflict."""
    native = verified["receipt"].get("native_wheels", {})
    native_names = {Path(relative).name for relative in native}
    native_paths = [path for path in verified["wheels"] if Path(path).name in native_names]
    native_distributions = {_wheel_metadata(path)[0] for path in native_paths}
    # verify_delivery has already rehashed each exact receipt path. Rechecking both
    # set and count here prevents this exception from applying to non-native input.
    if (verified.get("role") != "model"
            or len(native) != len(NATIVE_DISTRIBUTIONS)
            or len(native_paths) != len(NATIVE_DISTRIBUTIONS)
            or native_distributions != NATIVE_DISTRIBUTIONS
            or len(violations) != 1
            or not _raw_check_is_only_triton_exception(raw_stdout, raw_stderr)):
        return False
    violation = violations[0]
    return (
        _canonical(str(violation.get("distribution", ""))) == "torch"
        and violation.get("distribution_version") == "2.11.0"
        and _canonical(str(violation.get("required_distribution", ""))) == "triton"
        and violation.get("required_specifier") == "==3.6.0"
        and violation.get("installed_version") == "3.7.1"
    )


def _accepted_model_v2_exceptions(
    verified: dict, violations: list[dict], raw_stdout: str, raw_stderr: str
) -> list[str] | None:
    """Accept exactly both v2 Torch metadata conflicts and their bound artifacts."""
    receipt = verified.get("receipt", {})
    compatibility = receipt.get("compatibility_wheels", {})
    if (verified.get("role") != "model" or receipt.get("schema") != SCHEMA_V2
            or receipt.get("compatibility_profile") != MODEL_V2_PROFILE
            or set(compatibility) != {f"compatibility/{COMPATIBILITY_FILENAME}"}
            or len(violations) != 2
            or not _raw_check_matches_exceptions(raw_stdout, raw_stderr, 2)):
        return None
    expected = {
        ("triton", "==3.6.0", "3.7.1"),
        (COMPATIBILITY_DISTRIBUTION, "==0.8.0", COMPATIBILITY_VERSION),
    }
    actual = set()
    for violation in violations:
        if (_canonical(str(violation.get("distribution", ""))) != "torch"
                or violation.get("distribution_version") != "2.11.0"):
            return None
        actual.add((_canonical(str(violation.get("required_distribution", ""))),
                    violation.get("required_specifier"), violation.get("installed_version")))
    if actual != expected:
        return None
    return [
        "torch-2.11.0-requires-triton-3.6.0-but-verified-native-triton-is-3.7.1",
        "torch-2.11.0-requires-nvidia-cusparselt-cu13-0.8.0-but-verified-compatibility-wheel-is-0.8.1.post1",
    ]


def _artifact_requirement(distribution: str, identity: dict) -> str:
    path = Path(identity["path"])
    if _sha256(path) != identity["sha256"]:
        raise SystemExit(f"verified wheel changed before install: {distribution}")
    return f"{distribution.replace('_', '-')} @ {path.as_uri()}#sha256={identity['sha256']}"


def _artifact_overrides(verified: dict, directory: Path) -> Path:
    """Bind model conflict overrides to the exact verified local artifacts."""
    identities = verified["artifact_identities"]
    expected = {"triton"}
    if verified.get("receipt", {}).get("schema") == SCHEMA_V2:
        expected.add(COMPATIBILITY_DISTRIBUTION)
    if not expected.issubset(identities):
        raise SystemExit("verified model delivery is missing an override artifact")
    generated = directory / "artifact-overrides.txt"
    generated.write_text("".join(
        _artifact_requirement(distribution, identities[distribution]) + "\n"
        for distribution in sorted(expected)
    ))
    return generated


def _verify_installed_artifact_origins(python: Path, verified: dict) -> None:
    """Require every supplied wheel install to retain its exact local wheel identity."""
    expected = verified["artifact_identities"]
    program = r'''
import importlib.metadata as metadata, json, pathlib, sys
expected = json.loads(sys.argv[1])
actual = {}
for dist in metadata.distributions():
    name = dist.metadata.get("Name")
    if not name:
        continue
    canonical = __import__("re").sub(r"[-_.]+", "_", name).lower()
    if canonical not in expected:
        continue
    direct = dist.read_text("direct_url.json")
    actual[canonical] = {"version": dist.version, "direct_url": json.loads(direct) if direct else None}
print(json.dumps(actual, sort_keys=True))
'''
    result = subprocess.run(
        [str(python), "-c", program, json.dumps(expected, sort_keys=True)],
        check=True, capture_output=True, text=True,
    )
    try:
        actual = json.loads(result.stdout)
    except json.JSONDecodeError as error:
        raise SystemExit("could not inspect installed wheel origins") from error
    if set(actual) != set(expected):
        raise SystemExit("installed wheel set does not match verified delivery")
    for distribution, identity in expected.items():
        installed = actual[distribution]
        direct = installed.get("direct_url")
        url = direct.get("url") if isinstance(direct, dict) else None
        parsed = urlsplit(url) if isinstance(url, str) else None
        if (installed.get("version") != identity["version"] or parsed is None
                or parsed.scheme != "file" or parsed.netloc not in {"", "localhost"}
                or str(Path(unquote(parsed.path)).resolve()) != identity["path"]
                or parsed.fragment != f"sha256={identity['sha256']}"):
            raise SystemExit(f"installed artifact origin mismatch: {distribution}")


def install(args) -> None:
    verified = verify_delivery(args.output)
    raw_venv = args.venv.expanduser().absolute()
    if os.path.lexists(raw_venv):
        raise SystemExit(f"target venv already exists or is a symlink; refusing to overwrite: {raw_venv}")
    venv = raw_venv.resolve()
    python = venv / "bin/python"
    subprocess.run([args.uv, "venv", "--python", args.python, str(venv)], check=True)
    find_links = []
    for directory in args.find_links or []:
        raw_directory = Path(directory).expanduser().absolute()
        if raw_directory.is_symlink() or not raw_directory.is_dir():
            raise SystemExit(f"find-links directory missing or is a symlink: {raw_directory}")
        resolved = raw_directory.resolve()
        find_links.extend(("--find-links", str(resolved)))
    artifact_overrides = (_artifact_overrides(verified, venv)
                          if verified["role"] == "model" else None)
    wheel_references = [
        _artifact_requirement(distribution, identity)
        for distribution, identity in sorted(verified["artifact_identities"].items())
    ]
    subprocess.run([args.uv, "pip", "install", "--python", str(python), "--upgrade", "--force-reinstall",
                    "--only-binary=:all:", *find_links,
                    *(["--overrides", str(artifact_overrides)] if artifact_overrides else []),
                    "--requirements", str(verified["requirements"].resolve()),
                    *wheel_references], check=True)
    _verify_installed_artifact_origins(python, verified)
    check = subprocess.run([args.uv, "pip", "check", "--python", str(python)], capture_output=True, text=True)
    if check.returncode not in {0, 1}:
        raise SystemExit("uv pip check execution failed: " + (check.stderr.strip() or f"exit {check.returncode}"))
    violations = _dependency_violations(python)
    exception_ids = None
    if check.returncode:
        exception_ids = _accepted_model_v2_exceptions(verified, violations, check.stdout, check.stderr)
        if exception_ids is None and _accepted_model_triton_exception(
                verified, violations, check.stdout, check.stderr):
            exception_ids = ["torch-2.11.0-requires-triton-3.6.0-but-verified-native-triton-is-3.7.1"]
    accepted = exception_ids is not None
    is_v2 = verified.get("receipt", {}).get("schema") == SCHEMA_V2
    report = {
        "schema": "md_wla.wla_pip_check.v1",
        "raw_uv": {
            "returncode": check.returncode,
            "stdout": check.stdout,
            "stderr": check.stderr,
        },
        "metadata_violations": violations,
        "clean": check.returncode == 0 and not violations and not is_v2,
        "accepted_exception": {
            "accepted": accepted,
            "id": exception_ids[0] if exception_ids and len(exception_ids) == 1 else None,
            "ids": exception_ids or [],
            "artifacts": ({
                "native_triton": {"distribution": "triton", "version": "3.7.1",
                                  "sha256": APPROVED_NATIVE_SHA256["triton"]},
                **({"compatibility_cusparselt": {
                    "distribution": COMPATIBILITY_DISTRIBUTION,
                    "version": COMPATIBILITY_VERSION,
                    "filename": COMPATIBILITY_FILENAME,
                    "sha256": COMPATIBILITY_SHA256,
                }} if exception_ids and len(exception_ids) == 2 else {}),
            } if accepted else {}),
            "scope": ("candidate dependency compatibility only; not GPU, model, or release acceptance"
                      if accepted else None),
        },
    }
    (venv / "wla-pip-check.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    if is_v2 and not accepted:
        raise SystemExit("v2 dependency validation did not report exactly both accepted conflicts; see wla-pip-check.json")
    if check.returncode and not accepted:
        raise SystemExit("uv pip check reported unaccepted conflicts; see wla-pip-check.json")
    if check.returncode == 0 and violations:
        raise SystemExit("structured metadata validation found conflicts; see wla-pip-check.json")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--role", choices=sorted(PROJECT_DISTRIBUTIONS), required=True)
    parser.add_argument("--mondo-wla", type=Path, default=DEFAULT_MONDO_WLA)
    parser.add_argument("--sonic", type=Path, default=DEFAULT_SONIC)
    parser.add_argument("--revo2", type=Path, default=DEFAULT_REVO2)
    parser.add_argument("--native-wheel-dir", type=Path)
    parser.add_argument("--compatibility-wheel", type=Path,
                        help="exact verified cuSPARSELt compatibility wheel for an opt-in model v2 build")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--venv", type=Path)
    parser.add_argument("--verify-only", action="store_true")
    parser.add_argument("--install-only", action="store_true")
    parser.add_argument("--python", default="python3.12")
    parser.add_argument("--uv", default="uv")
    parser.add_argument("--find-links", action="append", type=Path, default=[],
                        help="repeatable read-only wheelhouse used by the normal resolver during install")
    args = parser.parse_args(argv)
    if args.verify_only and args.install_only:
        parser.error("--verify-only and --install-only are mutually exclusive")
    if args.role == "model" and not (args.verify_only or args.install_only):
        if not args.native_wheel_dir:
            parser.error("model build requires --native-wheel-dir")
        if not args.compatibility_wheel:
            parser.error("model build requires --compatibility-wheel")
    if args.compatibility_wheel and (args.role != "model" or args.verify_only or args.install_only):
        parser.error("--compatibility-wheel is only valid for a model build")
    if args.verify_only:
        verified = verify_delivery(args.output)
        if verified["role"] != args.role:
            parser.error(f"--role {args.role} does not match delivery role {verified['role']}")
        print(f"verified WLA {args.role} delivery: {args.output.resolve()}")
    elif args.install_only:
        if not args.venv:
            parser.error("--install-only requires --venv")
        verified = verify_delivery(args.output)
        if verified["role"] != args.role:
            parser.error(f"--role {args.role} does not match delivery role {verified['role']}")
        install(args)
    else:
        receipt = build(args)
        print(json.dumps(receipt, indent=2, sort_keys=True))
        if args.venv:
            install(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
