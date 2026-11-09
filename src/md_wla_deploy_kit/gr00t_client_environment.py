#!/usr/bin/env python3
"""Build and install the CPU-only GR00T Thor client environment.

Build inputs are authoritative source trees. Installed wheels own disjoint import
namespaces and contain no editable/direct-checkout references.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import tempfile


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


def _source_identity(root: Path) -> dict:
    revision = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True, text=True
    )
    status = subprocess.run(
        ["git", "-C", str(root), "status", "--porcelain", "--untracked-files=no"],
        capture_output=True,
        text=True,
    )
    return {
        "path": str(root),
        "revision": revision.stdout.strip() if revision.returncode == 0 else None,
        "tracked_dirty": bool(status.stdout.strip()) if status.returncode == 0 else None,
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
    wheel_distributions = {wheel.name.split("-", 1)[0] for wheel in wheels}
    if (len(wheels) != len(EXPECTED_WHEEL_DISTRIBUTIONS)
            or wheel_distributions != EXPECTED_WHEEL_DISTRIBUTIONS):
        raise SystemExit(
            "unexpected wheel set: " + ", ".join(sorted(wheel_distributions))
        )
    receipt = {
        "schema": "md_wla.gr00t_client_wheels.v1",
        "sources": {
            "isaac": _source_identity(args.isaac.resolve()),
            "sonic": _source_identity(args.sonic.resolve()),
            "md_wla_deployment": _source_identity(REPO),
            "mondo_wla": _source_identity(args.mondo_wla.resolve()),
            "revo2": {
                "path": str(args.revo2.resolve()),
                "content_sha256": hashlib.sha256(
                    b"".join(path.read_bytes() for path in sorted(args.revo2.glob("*.py")))
                ).hexdigest(),
            },
        },
        "version": version,
        "wheels": {wheel.name: hashlib.sha256(wheel.read_bytes()).hexdigest() for wheel in wheels},
    }
    (output / "wheel-receipt.json").write_text(json.dumps(receipt, indent=2, sort_keys=True) + "\n")
    (output / "requirements.txt").write_text(
        "# Install with gr00t_client_environment.py --venv; hashes are verified "
        "from wheel-receipt.json before explicit wheel paths are passed to uv.\n"
    )
    return receipt


def install(args) -> None:
    venv = args.venv.resolve()
    python = venv / "bin/python"
    receipt = json.loads((args.output.resolve() / "wheel-receipt.json").read_text())
    if receipt.get("schema") != "md_wla.gr00t_client_wheels.v1":
        raise SystemExit("unsupported or missing wheel receipt schema")
    names = set(receipt.get("wheels", {}))
    if any(Path(name).name != name or not name.endswith(".whl") for name in names):
        raise SystemExit("unsafe wheel name in receipt")
    distributions = {name.split("-", 1)[0] for name in names}
    if (len(names) != len(EXPECTED_WHEEL_DISTRIBUTIONS)
            or distributions != EXPECTED_WHEEL_DISTRIBUTIONS):
        raise SystemExit("receipt does not contain exactly one of each expected wheel")
    for name, expected in receipt["wheels"].items():
        wheel = args.output.resolve() / name
        if not wheel.is_file():
            raise SystemExit(f"wheel missing: {name}")
        observed = hashlib.sha256(wheel.read_bytes()).hexdigest()
        if observed != expected:
            raise SystemExit(f"wheel hash mismatch: {name}")
    if python.exists():
        conflict_check = subprocess.run(
            [
                args.uv,
                "pip",
                "show",
                "--python",
                str(python),
                "md-wla-deployment",
            ],
            capture_output=True,
            text=True,
        )
        if conflict_check.returncode == 0:
            raise SystemExit(
                "target venv already contains md-wla-deployment; use a fresh GR00T venv"
            )
    else:
        subprocess.run([args.uv, "venv", "--python", args.python, str(venv)], check=True)
    verified_wheels = [str(args.output.resolve() / name) for name in sorted(names)]
    install_argv = [
        args.uv,
        "pip",
        "install",
        "--python",
        str(python),
        "--upgrade",
        "--force-reinstall",
        "--only-binary=:all:",
    ]
    requirements = getattr(args, "requirements", DEFAULT_REQUIREMENTS)
    if requirements:
        install_argv.extend(["--requirements", str(Path(requirements).resolve())])
    install_argv.extend(verified_wheels)
    subprocess.run(
        install_argv,
        check=True,
    )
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
    parser.add_argument("--python", default="python3.12")
    parser.add_argument("--uv", default="uv")
    parser.add_argument("--requirements", type=Path, default=DEFAULT_REQUIREMENTS)
    args = parser.parse_args(argv)
    if args.install_only:
        if not args.venv:
            parser.error("--install-only requires --venv")
        install(args)
        return 0
    receipt = build(args)
    print(json.dumps(receipt, indent=2, sort_keys=True))
    if args.venv:
        install(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
