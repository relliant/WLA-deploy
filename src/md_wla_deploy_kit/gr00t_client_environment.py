#!/usr/bin/env python3
"""Build and install the CPU-only GR00T Thor client environment.

Build inputs are authoritative source trees. Installed wheels own disjoint import
namespaces and contain no editable/direct-checkout references.
"""

from __future__ import annotations

import argparse
from email.parser import BytesParser
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import warnings
import zipfile


EXPECTED_WHEEL_DISTRIBUTIONS = {
    "gear_sonic_gr00t_client",
    "isaac_gr00t_policy_client",
    "md_wla_client_runtime",
    "md_wla_gr00t_runtime",
    "revo2_control_client",
}


REPO = Path(__file__).resolve().parents[2]
DEFAULT_ISAAC = REPO.parent / "Isaac-GR00T"
DEFAULT_SONIC = REPO.parent / "GROOT-WholeBodyControl"
DEFAULT_MONDO_WLA = REPO.parent / "mondo_wla"
DEFAULT_REVO2 = REPO / "assets/agx-sonic-source-20261012-r1/revo2/src/revo2_control"
DEFAULT_REQUIREMENTS = REPO / "deploy/environments/gr00t-client.txt"
MD_WLA_MODULES = (
    "contracts/actions.py",
    "contracts/state.py",
    "data/batch_read.py",
    "data/brainco_sonic10.py",
    "data/brainco_sonic10_manifest.py",
    "data/brainco_sonic10_normalization.py",
    "data/cosmos25/catalog.py",
    "data/cosmos25/episode_validation.py",
    "data/cosmos25/mapping.py",
    "data/cosmos25/normalization.py",
    "data/cosmos25/semantics.py",
    "data/embodiments/base.py",
    "data/embodiments/registry.py",
    "data/embodiments/sonic.py",
    "data/fixed_fsq.py",
    "data/fsq64_normalization.py",
    "data/gr1_shared.py",
    "data/lerobot_dataset.py",
    "data/lerobot_episodes.py",
    "data/lerobot_reader.py",
    "data/lerobot_spec.py",
    "data/manifest.py",
    "data/normalization.py",
    "data/normalization_scope.py",
    "data/shared_state.py",
    "data/sonic.py",
    "data/state_normalization.py",
    "data/video.py",
    "deploy/brainco/action_clock.py",
    "deploy/brainco/clients.py",
    "deploy/brainco/contract.py",
    "deploy/brainco/hand_mapping.py",
    "deploy/brainco/live.py",
    "deploy/brainco/observation.py",
    "deploy/brainco/operator.py",
    "deploy/brainco/profiles.py",
    "deploy/brainco/site.py",
    "deploy/brainco/transport.py",
    "deploy/brainco/wire.py",
    "models/action/codec.py",
)
RUNTIME_PACKAGES = ("md_wla_common", "md_wla_thor")
COMPATIBILITY_MODULES = {
    "md_wla_thor_start.py": "md_wla_thor.md_wla_thor_start",
}



def _copy(source: Path, target: Path) -> None:
    if not source.is_file():
        raise FileNotFoundError(source)
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)


def _project(
    root: Path, name: str, version: str, dependencies: list[str], packages: list[str]
) -> None:
    package_lines = ", ".join(json.dumps(item) for item in packages)
    dependency_lines = ",\n  ".join(json.dumps(item) for item in dependencies)
    (root / "pyproject.toml").write_text(
        '[build-system]\nrequires = ["setuptools>=70", "wheel"]\n'
        'build-backend = "setuptools.build_meta"\n\n[project]\n'
        f'name = {name!r}\nversion = {version!r}\nrequires-python = ">=3.12,<3.13"\n'
        f"dependencies = [\n  {dependency_lines}\n]\n\n"
        f"[tool.setuptools]\npackages = [{package_lines}]\ninclude-package-data = false\n"
    )


def stage(
    isaac: Path, sonic: Path, mondo_wla: Path, revo2: Path, staging: Path, version: str
) -> list[Path]:
    projects = []

    client = staging / "isaac-client"
    for relative in (
        "gr00t/__init__.py",
        "gr00t/policy/__init__.py",
        "gr00t/policy/policy.py",
        "gr00t/policy/server_client.py",
        "gr00t/data/__init__.py",
        "gr00t/data/embodiment_tags.py",
        "gr00t/data/types.py",
        "gr00t/data/utils.py",
    ):
        _copy(isaac / relative, client / relative)
    _copy(isaac / "LICENSE", client / "LICENSE")
    _project(
        client,
        "isaac-gr00t-policy-client",
        version,
        ["numpy==1.26.4", "msgpack==1.1.0", "msgpack-numpy==0.4.8", "pyzmq==27.0.1"],
        ["gr00t", "gr00t.policy", "gr00t.data"],
    )
    projects.append(client)

    shared = staging / "gear-sonic-client"
    for relative in (
        "gear_sonic/__init__.py",
        "gear_sonic/scripts/run_vla_inference.py",
        "gear_sonic/utils/inference/vla_utils.py",
        "gear_sonic/camera/sensor_server.py",
    ):
        _copy(sonic / relative, shared / relative)
    for relative in (
        "gear_sonic/scripts/__init__.py",
        "gear_sonic/utils/__init__.py",
        "gear_sonic/utils/inference/__init__.py",
        "gear_sonic/camera/__init__.py",
    ):
        target = shared / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        source = sonic / relative
        target.write_bytes(source.read_bytes() if source.is_file() else b"")
    _copy(sonic / "LICENSE", shared / "LICENSE")
    _project(
        shared,
        "gear-sonic-gr00t-client",
        version,
        [
            "numpy==1.26.4",
            "tyro>=0.9,<1",
            "opencv-python-headless>=4.10,<5",
            "msgpack==1.1.0",
            "msgpack-numpy==0.4.8",
            "pyzmq==27.0.1",
        ],
        [
            "gear_sonic",
            "gear_sonic.scripts",
            "gear_sonic.utils",
            "gear_sonic.utils.inference",
            "gear_sonic.camera",
        ],
    )
    projects.append(shared)

    canonical = staging / "md-wla-client"
    packages = {"md_wla"}
    for relative in MD_WLA_MODULES:
        source = mondo_wla / "src/md_wla" / relative
        target = canonical / "md_wla" / relative
        _copy(source, target)
        parent = target.parent
        while parent != canonical:
            packages.add(str(parent.relative_to(canonical)).replace("/", "."))
            init = parent / "__init__.py"
            if not init.exists():
                # Package initializers in the full training distribution eagerly import
                # unrelated model/data modules. Client profiles keep namespace markers
                # empty while preserving the authoritative leaf modules unchanged.
                init.write_bytes(b"")
            parent = parent.parent
    _project(
        canonical,
        "md-wla-client-runtime",
        version,
        [
            "numpy==1.26.4",
            "pyyaml==6.0.3",
            "pyarrow==24.0.0",
            "av==15.1.0",
            "msgpack==1.1.0",
            "msgpack-numpy==0.4.8",
            "pyzmq==27.0.1",
        ],
        sorted(packages),
    )
    projects.append(canonical)

    hand = staging / "revo2-client"
    (hand / "revo2_control").mkdir(parents=True)
    (hand / "revo2_control/__init__.py").write_text("")
    for name in ("sonic_contract.py", "safety.py"):
        _copy(revo2 / name, hand / "revo2_control" / name)
    _project(hand, "revo2-control-client", version, [], ["revo2_control"])
    projects.append(hand)

    runtime = staging / "md-wla-runtime"
    runtime_packages = []
    for package_name in RUNTIME_PACKAGES:
        source_root = REPO / "src" / package_name
        for source in source_root.rglob("*.py"):
            relative = source.relative_to(REPO / "src")
            _copy(source, runtime / relative)
        runtime_packages.extend(
            str(path.relative_to(runtime)).replace("/", ".")
            for path in (runtime / package_name).rglob("*")
            if path.is_dir() and (path / "__init__.py").is_file()
        )
        runtime_packages.append(package_name)
    for name, module in COMPATIBILITY_MODULES.items():
        (runtime / name).write_text(
            "import runpy\nrunpy.run_module(" + repr(module) + ", run_name='__main__')\n"
        )
    _project(
        runtime,
        "md-wla-gr00t-runtime",
        version,
        [
            "numpy==1.26.4",
            "pyzmq==27.0.1",
            f"gear-sonic-gr00t-client=={version}",
            f"isaac-gr00t-policy-client=={version}",
            f"md-wla-client-runtime=={version}",
            f"revo2-control-client=={version}",
        ],
        sorted(set(runtime_packages)),
    )
    setup = runtime / "setup.py"
    setup.write_text(
        "from setuptools import setup\n"
        f"setup(py_modules={list(Path(name).stem for name in COMPATIBILITY_MODULES)!r})\n"
    )
    projects.append(runtime)
    return projects


V1_SCHEMA = "md_wla.gr00t_client_wheels.v1"
V2_SCHEMA = "md_wla.gr00t_client_wheels.v2"
_HASH = re.compile(r"[0-9a-f]{64}")
_VERSION = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+!-]*")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _runtime_content_sha256(repo: Path = REPO) -> str:
    """Identity of checkout files copied into md-wla-gr00t-runtime."""
    digest = hashlib.sha256()
    for package_name in RUNTIME_PACKAGES:
        source_root = repo / "src" / package_name
        for path in sorted(source_root.rglob("*.py")):
            relative = path.relative_to(repo / "src").as_posix()
            digest.update(relative.encode() + b"\0")
            digest.update(path.read_bytes())
    return digest.hexdigest()


def _canonical_distribution(name: str) -> str:
    return re.sub(r"[-_.]+", "_", name).lower()


def _wheel_metadata(path: Path) -> tuple[str, str]:
    try:
        with zipfile.ZipFile(path) as archive:
            metadata_names = [
                name for name in archive.namelist()
                if name.count("/") == 1 and name.endswith(".dist-info/METADATA")
            ]
            if len(metadata_names) != 1:
                raise ValueError("wheel must contain exactly one dist-info/METADATA")
            message = BytesParser().parsebytes(archive.read(metadata_names[0]))
    except (OSError, KeyError, zipfile.BadZipFile, ValueError) as error:
        raise SystemExit(f"invalid wheel metadata: {path.name}: {error}") from error
    name, version = message.get("Name"), message.get("Version")
    if not name or not version:
        raise SystemExit(f"invalid wheel metadata: {path.name}: missing Name or Version")
    return _canonical_distribution(name), version


def _regular_file(path: Path, label: str) -> None:
    if path.is_symlink():
        raise SystemExit(f"symlink not allowed for {label}: {path.name}")
    if not path.is_file():
        raise SystemExit(f"{label} missing: {path.name}")


def _validate_requirements(path: Path) -> None:
    """Accept only pinned registry package names; reject uv/pip control syntax."""
    pinned = re.compile(
        r"[A-Za-z0-9][A-Za-z0-9._-]*(?:\[[A-Za-z0-9._,-]+\])?"
        r"==[A-Za-z0-9][A-Za-z0-9._+!-]*"
    )
    try:
        lines = path.read_text().splitlines()
    except (OSError, UnicodeError) as error:
        raise SystemExit(f"invalid requirements file: {error}") from error
    for number, raw in enumerate(lines, 1):
        line = raw.split("#", 1)[0].strip()
        if line and not pinned.fullmatch(line):
            raise SystemExit(
                f"requirements must contain only pinned registry packages; line {number}: {raw!r}"
            )


def _source_identity(root: Path) -> dict:
    revision = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True, text=True
    )
    tracked_status = subprocess.run(
        ["git", "-C", str(root), "status", "--porcelain", "--untracked-files=no"],
        capture_output=True,
        text=True,
    )
    worktree_status = subprocess.run(
        ["git", "-C", str(root), "status", "--porcelain", "--untracked-files=normal"],
        capture_output=True,
        text=True,
    )
    worktree_lines = worktree_status.stdout.splitlines() if worktree_status.returncode == 0 else None
    return {
        "path": str(root),
        "revision": revision.stdout.strip() if revision.returncode == 0 else None,
        "tracked_dirty": (
            bool(tracked_status.stdout.strip()) if tracked_status.returncode == 0 else None
        ),
        "worktree_dirty": bool(worktree_lines) if worktree_lines is not None else None,
        "untracked_present": (
            any(line.startswith("?? ") for line in worktree_lines)
            if worktree_lines is not None else None
        ),
    }


def build(args) -> dict:
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    if any(output.iterdir()):
        raise SystemExit(f"output directory must be empty: {output}")
    source_digest = hashlib.sha256()
    with tempfile.TemporaryDirectory(prefix="gr00t-client-build-") as temporary:
        staging = Path(temporary)
        # Stage once with a placeholder, then hash every actual package input by
        # relative path and bytes. Dirty edits therefore always change the version.
        staged = stage(
            args.isaac.resolve(),
            args.sonic.resolve(),
            args.mondo_wla.resolve(),
            args.revo2.resolve(),
            staging / "digest",
            "1.0.0+placeholder",
        )
        for project in staged:
            source_digest.update(project.name.encode() + b"\0")
            for path in sorted(project.rglob("*")):
                if path.is_file():
                    source_digest.update(str(path.relative_to(project)).encode() + b"\0")
                    source_digest.update(path.read_bytes())
        version = f"1.0.0+{source_digest.hexdigest()[:12]}"
        projects = stage(
            args.isaac.resolve(),
            args.sonic.resolve(),
            args.mondo_wla.resolve(),
            args.revo2.resolve(),
            staging / "build",
            version,
        )
        for project in projects:
            subprocess.run(
                [
                    "uvx",
                    "--from",
                    "build",
                    "pyproject-build",
                    "--wheel",
                    "--outdir",
                    str(output),
                    str(project),
                ],
                check=True,
            )
    wheels = sorted(output.glob("*.whl"))
    wheel_metadata = {wheel.name: _wheel_metadata(wheel) for wheel in wheels}
    wheel_distributions = {distribution for distribution, _ in wheel_metadata.values()}
    if (len(wheels) != len(EXPECTED_WHEEL_DISTRIBUTIONS)
            or wheel_distributions != EXPECTED_WHEEL_DISTRIBUTIONS):
        raise SystemExit(
            "unexpected wheel set: " + ", ".join(sorted(wheel_distributions))
        )
    if {item_version for _, item_version in wheel_metadata.values()} != {version}:
        raise SystemExit("built wheel metadata versions do not match content version")
    requirements_source = Path(getattr(args, "requirements", None) or DEFAULT_REQUIREMENTS).resolve()
    _regular_file(requirements_source, "requirements source")
    _validate_requirements(requirements_source)
    requirements = output / "requirements.txt"
    shutil.copy2(requirements_source, requirements)
    receipt = {
        "schema": V2_SCHEMA,
        "sources": {
            "isaac": _source_identity(args.isaac.resolve()),
            "sonic": _source_identity(args.sonic.resolve()),
            "md_wla_deployment": {
                **_source_identity(REPO),
                "runtime_content_sha256": _runtime_content_sha256(),
            },
            "mondo_wla": _source_identity(args.mondo_wla.resolve()),
            "revo2": {
                "path": str(args.revo2.resolve()),
                "content_sha256": hashlib.sha256(
                    b"".join(path.read_bytes() for path in sorted(args.revo2.glob("*.py")))
                ).hexdigest(),
            },
        },
        # Source identities are factual build records, not redistribution grants.
        "license_materials": {
            "isaac": "LICENSE copied into wheel",
            "sonic": "LICENSE copied into wheel",
            "mondo_wla": "not recorded",
            "md_wla_deployment": "not recorded",
            "revo2": "not recorded",
        },
        "version": version,
        "requirements": {"path": "requirements.txt", "sha256": _sha256(requirements)},
        "wheels": {wheel.name: _sha256(wheel) for wheel in wheels},
    }
    (output / "wheel-receipt.json").write_text(json.dumps(receipt, indent=2, sort_keys=True) + "\n")
    return receipt


def verify_delivery(output: Path, requirements_override: Path | None = None) -> dict:
    """Validate a delivery without executing tools or changing the filesystem."""
    output = Path(output)
    if output.is_symlink() or not output.is_dir():
        raise SystemExit(f"delivery directory missing or is a symlink: {output}")
    receipt_path = output / "wheel-receipt.json"
    _regular_file(receipt_path, "wheel receipt")
    try:
        receipt = json.loads(receipt_path.read_text())
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise SystemExit(f"invalid wheel receipt: {error}") from error
    if not isinstance(receipt, dict):
        raise SystemExit("invalid wheel receipt: expected an object")
    schema = receipt.get("schema")
    if schema not in {V1_SCHEMA, V2_SCHEMA}:
        raise SystemExit("unsupported or missing wheel receipt schema")
    if schema == V1_SCHEMA:
        if requirements_override is None:
            raise SystemExit("v1 receipt requires explicit --requirements")
        requirements = Path(requirements_override)
        _regular_file(requirements, "explicit requirements")
        _validate_requirements(requirements)
        warnings.warn(
            "v1 receipt compatibility: explicit requirements are not hash-bound",
            UserWarning,
        )
    else:
        if requirements_override is not None:
            raise SystemExit("v2 receipt does not allow --requirements override")
        requirement_record = receipt.get("requirements")
        if not isinstance(requirement_record, dict) or set(requirement_record) != {"path", "sha256"}:
            raise SystemExit("invalid v2 requirements record")
        if requirement_record.get("path") != "requirements.txt":
            raise SystemExit("unsafe requirements path in receipt")
        expected = requirement_record.get("sha256")
        if not isinstance(expected, str) or not _HASH.fullmatch(expected):
            raise SystemExit("invalid requirements hash in receipt")
        requirements = output / "requirements.txt"
        _regular_file(requirements, "requirements")
        if _sha256(requirements) != expected:
            raise SystemExit("requirements hash mismatch")
        _validate_requirements(requirements)
        sources = receipt.get("sources")
        deployment = sources.get("md_wla_deployment") if isinstance(sources, dict) else None
        runtime_hash = deployment.get("runtime_content_sha256") if isinstance(deployment, dict) else None
        if not isinstance(runtime_hash, str) or not _HASH.fullmatch(runtime_hash):
            raise SystemExit("invalid checkout runtime identity in receipt")
        if _runtime_content_sha256() != runtime_hash:
            raise SystemExit("checkout runtime content mismatch")

    wheels = receipt.get("wheels")
    if not isinstance(wheels, dict):
        raise SystemExit("invalid wheels record in receipt")
    names = list(wheels)
    if any(not isinstance(name, str) or Path(name).name != name or not name.endswith(".whl") for name in names):
        raise SystemExit("unsafe wheel name in receipt")
    actual_wheels = {path.name for path in output.glob("*.whl")}
    if actual_wheels != set(names):
        raise SystemExit("delivery contains missing or extra wheel files")
    version = receipt.get("version")
    if schema == V2_SCHEMA and (not isinstance(version, str) or not _VERSION.fullmatch(version)):
        raise SystemExit("invalid version in receipt")
    distributions = set()
    metadata_versions = set()
    for name, expected in wheels.items():
        if not isinstance(expected, str) or not _HASH.fullmatch(expected):
            raise SystemExit(f"invalid wheel hash in receipt: {name}")
        wheel = output / name
        _regular_file(wheel, "wheel")
        if _sha256(wheel) != expected:
            raise SystemExit(f"wheel hash mismatch: {name}")
        distribution, metadata_version = _wheel_metadata(wheel)
        distributions.add(distribution)
        metadata_versions.add(metadata_version)
    if (len(names) != len(EXPECTED_WHEEL_DISTRIBUTIONS)
            or distributions != EXPECTED_WHEEL_DISTRIBUTIONS):
        raise SystemExit("receipt does not contain exactly one of each expected wheel")
    if schema == V2_SCHEMA and metadata_versions != {version}:
        raise SystemExit("wheel metadata version does not match receipt")
    return {"receipt": receipt, "requirements": requirements, "wheels": [output / n for n in sorted(names)]}


def install(args) -> None:
    # Every package and checkout check happens before inspecting or creating the venv.
    verified = verify_delivery(args.output, getattr(args, "requirements", None))
    venv = args.venv.resolve()
    python = venv / "bin/python"
    if venv.exists():
        if python.exists():
            conflict_check = subprocess.run(
                [args.uv, "pip", "show", "--python", str(python), "md-wla-deployment"],
                capture_output=True,
                text=True,
            )
            if conflict_check.returncode == 0:
                raise SystemExit(
                    "target venv already contains md-wla-deployment; use a fresh GR00T venv"
                )
        raise SystemExit(f"target venv already exists; refusing to overwrite: {venv}")
    subprocess.run([args.uv, "venv", "--python", args.python, str(venv)], check=True)
    install_argv = [
        args.uv, "pip", "install", "--python", str(python),
        "--upgrade", "--force-reinstall", "--only-binary=:all:",
        "--requirements", str(verified["requirements"].resolve()),
        *(str(path.resolve()) for path in verified["wheels"]),
    ]
    subprocess.run(install_argv, check=True)
    subprocess.run([args.uv, "pip", "check", "--python", str(python)], check=True)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--isaac", type=Path, default=DEFAULT_ISAAC)
    parser.add_argument("--sonic", type=Path, default=DEFAULT_SONIC)
    parser.add_argument("--mondo-wla", type=Path, default=DEFAULT_MONDO_WLA)
    parser.add_argument("--revo2", type=Path, default=DEFAULT_REVO2)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--venv", type=Path)
    parser.add_argument("--install-only", action="store_true")
    parser.add_argument("--verify-only", action="store_true")
    parser.add_argument("--python", default="python3.12")
    parser.add_argument("--uv", default="uv")
    parser.add_argument(
        "--requirements", type=Path, default=None,
        help="build input override, or required explicit compatibility input for v1 deliveries",
    )
    args = parser.parse_args(argv)
    if args.install_only and args.verify_only:
        parser.error("--install-only and --verify-only are mutually exclusive")
    if args.verify_only:
        verify_delivery(args.output, args.requirements)
        print(f"verified GR00T client delivery: {args.output.resolve()}")
        return 0
    if args.install_only:
        if not args.venv:
            parser.error("--install-only requires --venv")
        install(args)
        return 0
    receipt = build(args)
    print(json.dumps(receipt, indent=2, sort_keys=True))
    if args.venv:
        # A build override has already been copied and hash-bound into the v2
        # delivery. Installation must consume that verified copy, not the source.
        args.requirements = None
        install(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
