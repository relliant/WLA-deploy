#!/usr/bin/env python3
"""Build and restore an offline unified-Revo2 recovery package.

The builder treats the archived Git bundle as an immutable, pinned baseline.  It
runs the repository's unified-executor generator in a temporary checkout and
packages the resulting *working tree* (not a Git bundle), current robot/Thor
sync inputs, and explicitly selected local assets, site file, and runtime.

Restore verifies the complete package and protocol identity, stages only under
a new destination's parent, checks the target machine/Python ABI, and publishes
with one rename.  It never installs a Thor environment or a service and never
runs robot/controller/executor entry points.
"""
from __future__ import annotations

import argparse
import ast
import base64
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
sys.path.insert(0, str(HERE))

import portable_deployment as portable
import revo2_unified_executor as generator
import sync_deployment

SCHEMA = "md_wla.unified_recovery.v1"
GENERATOR_SCHEMA = "md_wla.revo2_unified_executor.v1"
UNIFIED_VERSION_SCHEMA = "revo2.physical_agent_version.v2"
UNIFIED_EXECUTOR_VERSION = 1
UNIFIED_CAPABILITIES = {
    "direct_enable": True,
    "source_diagnostic_only": True,
    "body_control_interlock": False,
}
BASELINE_BUNDLE = REPO / "deploy/g1/components/revo2-source.bundle"
ROBOT_RUNTIME_PREFIX = "home/unitree/runtimes/cpython-3.10.20-linux-aarch64-gnu"
HAND_VENV_PREFIX = "home/unitree/lsy/md_wla_deploy/runtime/hand/venv"
CAMERA_VENV_PREFIX = "home/unitree/venvs/sonic-camera-native38-20261008"
HAND_DESTINATION = Path("runtime/hand/revo2-sonic-integration")
THOR_CONTRACT = Path("thor/pending-environment-installation/sonic_contract.py")
RECOVERY_RECEIPT = "unified-recovery-receipt.json"


class RecoveryError(ValueError):
    """The recovery package or requested destination violates its contract."""


def sha256(path: Path) -> str:
    return portable.sha256(path)


def _new_file(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as stream:
        stream.write(data)


def _materialize_sources(host: str, destination: Path) -> dict:
    raw, receipt = sync_deployment.build_sources(host)
    destination.mkdir()
    for name, entry in raw.items():
        data = base64.b64decode(entry["data"], validate=True)
        if hashlib.sha256(data).hexdigest() != entry["sha256"]:
            raise RecoveryError(f"{host} source payload hash mismatch: {name}")
        _new_file(destination / name, data)
    _new_file(destination / "source-receipt.json",
              (json.dumps(receipt, indent=2, sort_keys=True) + "\n").encode())
    return receipt


def _clone_baseline(bundle: Path, checkout: Path) -> None:
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
               GIT_TERMINAL_PROMPT="0")
    # `git bundle verify` validates the complete local pack and prerequisites.
    # portable.validate_git_bundle additionally uses index-pack --stdin, whose
    # pread of a pipe-backed pack is unsupported on some local filesystems.
    checked = subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "bundle", "verify", str(bundle)],
                             capture_output=True, text=True, env=env)
    if checked.returncode:
        raise RecoveryError("invalid pinned baseline bundle: " + checked.stderr[-2048:])
    heads = subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "bundle", "list-heads", str(bundle)],
                           capture_output=True, text=True, env=env)
    if heads.returncode or heads.stdout.splitlines() != [f"{generator.BASE_COMMIT} HEAD"]:
        raise RecoveryError("pinned baseline bundle must advertise exactly the expected HEAD")
    # Copy bytes into our owned staging directory. Some immutable/archive-backed
    # filesystems permit sequential reads (and bundle verify) but reject Git's
    # pread during clone; the copied bytes are checked by the same verified pack.
    staged_bundle = checkout.parent / "baseline.bundle"
    shutil.copyfile(bundle, staged_bundle)
    if sha256(staged_bundle) != sha256(bundle):
        raise RecoveryError("staged baseline bundle hash mismatch")
    result = subprocess.run([
        "git", "-c", "protocol.allow=never", "-c", "protocol.file.allow=always",
        "-c", "core.hooksPath=/dev/null",
        "clone", "--quiet", "--no-checkout", "--", str(staged_bundle), str(checkout),
    ], capture_output=True, text=True, env=env)
    if result.returncode:
        raise RecoveryError("cannot clone pinned baseline bundle: " + result.stderr[-2048:])
    result = subprocess.run([
        "git", "-C", str(checkout), "-c", "core.hooksPath=/dev/null",
        "checkout", "--quiet", "--detach", generator.BASE_COMMIT,
    ], capture_output=True, text=True, env=env)
    if result.returncode:
        raise RecoveryError("cannot check out pinned baseline: " + result.stderr[-2048:])


def build(*, output: Path, assets: Path, site: Path, robot_runtime: Path,
          baseline_bundle: Path = BASELINE_BUNDLE,
          machine: str = "aarch64", python_abi: str = "cpython-310") -> dict:
    """Create one new portable package from explicit local inputs."""
    output = output.expanduser().absolute()
    selected = {
        "assets": assets.expanduser().resolve(strict=True),
        "site": site.expanduser().resolve(strict=True),
        "robot_runtime": robot_runtime.expanduser().resolve(strict=True),
        "baseline_bundle": baseline_bundle.expanduser().resolve(strict=True),
    }
    if output.exists() or output.is_symlink():
        raise RecoveryError(f"output already exists: {output}")
    if not selected["assets"].is_dir():
        raise RecoveryError("assets input must be a directory")
    for name in ("site", "robot_runtime", "baseline_bundle"):
        if not selected[name].is_file() or selected[name].is_symlink():
            raise RecoveryError(f"{name} input must be a regular file")
    try:
        site_value = json.loads(selected["site"].read_text(encoding="utf-8"))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise RecoveryError(f"invalid site JSON: {exc}") from exc
    if not isinstance(site_value, dict):
        raise RecoveryError("site JSON must contain an object")

    output.parent.mkdir(parents=True, exist_ok=True)
    # Git needs random-access pack reads; use the system temporary filesystem
    # rather than assuming the durable output filesystem supports pread.
    with tempfile.TemporaryDirectory(prefix="unified-recovery-build-") as temporary:
        temp = Path(temporary)
        baseline = temp / "baseline"
        candidate = temp / "candidate"
        _clone_baseline(selected["baseline_bundle"], baseline)
        unified_receipt = generator.generate(baseline, candidate)
        robot_receipt = _materialize_sources("robot", temp / "robot-tools")
        thor_receipt = _materialize_sources("thor", temp / "thor-tools")

        contract = candidate / unified_receipt["protocol_artifact"]["path"]
        contract_hash = sha256(contract)
        thor_contract = temp / THOR_CONTRACT
        _new_file(thor_contract, contract.read_bytes())
        receipt = {
            "schema": SCHEMA,
            "baseline": {"origin": str(selected["baseline_bundle"]),
                         "sha256": sha256(selected["baseline_bundle"]),
                         "base_commit": generator.BASE_COMMIT,
                         "immutable_input": True},
            "inputs": {name: {"origin": str(path), "sha256": sha256(path)}
                       for name, path in selected.items() if name in ("site", "robot_runtime")},
            "assets": {"origin": str(selected["assets"]),
                       "selection": "complete explicitly selected local directory"},
            "generated_source": {"destination": HAND_DESTINATION.as_posix(),
                                 "git_metadata_packaged": False,
                                 "generator_receipt": generator.RECEIPT,
                                 "generator_schema": GENERATOR_SCHEMA,
                                 "version_schema": UNIFIED_VERSION_SCHEMA,
                                 "unified_executor_version": UNIFIED_EXECUTOR_VERSION,
                                 "capabilities": UNIFIED_CAPABILITIES},
            "tool_receipts": {"robot": robot_receipt, "thor": thor_receipt},
            "protocol": {"sha256": contract_hash,
                         "robot_path": (HAND_DESTINATION / unified_receipt["protocol_artifact"]["path"]).as_posix(),
                         "thor_path": THOR_CONTRACT.as_posix()},
            "thor_environment": {"status": "pending-environment-installation",
                                 "artifact_only": True},
            "activation": "not installed, imported, started, or hardware-tested",
        }
        receipt_path = temp / RECOVERY_RECEIPT
        _new_file(receipt_path, (json.dumps(receipt, indent=2, sort_keys=True) + "\n").encode())
        spec = {
            "name": "md-wla-unified-revo2-recovery",
            "platform": {"machine": machine, "python_abi": python_abi},
            "requirements": {"system": ["matching OS, JetPack/CUDA, drivers, and target Python"]},
            "site_config": {
                "assets_input_origin": str(selected["assets"]),
                "site_input_origin": str(selected["site"]),
                "runtime_input_origin": str(selected["robot_runtime"]),
                "thor_environment_status": "pending-environment-installation",
            },
            "entries": [
                {"source": str(candidate), "destination": HAND_DESTINATION.as_posix()},
                {"source": str(temp / "robot-tools"), "destination": "tools"},
                {"source": str(temp / "thor-tools"), "destination": "thor-tools"},
                {"source": str(thor_contract), "destination": THOR_CONTRACT.as_posix()},
                {"source": str(selected["assets"]), "destination": "assets"},
                {"source": str(selected["site"]), "destination": "deploy/site.json"},
                {"source": str(receipt_path), "destination": RECOVERY_RECEIPT},
            ],
            "components": [{"path": str(selected["robot_runtime"]),
                            "destination": "components/robot-runtime.tar.gz",
                            "immutable": True}],
        }
        spec_path = temp / "build-spec.json"
        _new_file(spec_path, (json.dumps(spec, indent=2, sort_keys=True) + "\n").encode())
        manifest = portable.build(spec_path, output)
    verify(output)
    return manifest


def _load_receipt(package: Path) -> dict:
    try:
        receipt = portable.load_json(package / RECOVERY_RECEIPT)
    except (OSError, ValueError) as exc:
        raise RecoveryError(f"invalid recovery receipt: {exc}") from exc
    if not isinstance(receipt, dict) or receipt.get("schema") != SCHEMA:
        raise RecoveryError("invalid unified recovery receipt schema")
    return receipt


def _literal_assignments(path: Path, names: set[str]) -> dict:
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except (OSError, UnicodeError, SyntaxError) as exc:
        raise RecoveryError(f"cannot inspect unified version marker: {exc}") from exc
    found = {}
    for node in tree.body:
        if not isinstance(node, (ast.Assign, ast.AnnAssign)):
            continue
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        value_node = node.value
        for target in targets:
            if isinstance(target, ast.Name) and target.id in names:
                try:
                    found[target.id] = ast.literal_eval(value_node)
                except (ValueError, TypeError) as exc:
                    raise RecoveryError(f"unified marker is not literal: {target.id}") from exc
    return found


def _contains_literal(path: Path, expected) -> bool:
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except (OSError, UnicodeError, SyntaxError) as exc:
        raise RecoveryError(f"cannot inspect unified capabilities: {exc}") from exc
    for node in ast.walk(tree):
        if isinstance(node, (ast.Dict, ast.Set, ast.Tuple, ast.List, ast.Constant)):
            try:
                if ast.literal_eval(node) == expected:
                    return True
            except (ValueError, TypeError):
                pass
    return False


def _check_tree_links(root: Path, camera_python: Path) -> None:
    """Reject escaping links except fresh camera interpreter links.

    portable.restore_runtime deliberately retains only target-venv-created
    ``bin/python*`` links that resolve to the already probed camera interpreter.
    No other location or external target receives that exception.
    """
    resolved_root = root.resolve(strict=True)
    camera_root = root / "runtime/camera/venv"
    expected_interpreter = camera_python.resolve(strict=True)
    for directory, dirs, files in os.walk(root, followlinks=False):
        for name in dirs + files:
            path = Path(directory) / name
            if not path.is_symlink():
                continue
            try:
                resolved = path.resolve(strict=True)
            except (OSError, RuntimeError) as exc:
                raise RecoveryError(f"restored selected-copy link is broken or escaping: {path}") from exc
            try:
                resolved.relative_to(resolved_root)
                continue
            except ValueError:
                pass
            try:
                relative = path.relative_to(camera_root)
            except ValueError as exc:
                raise RecoveryError(f"restored selected-copy link is broken or escaping: {path}") from exc
            if (len(relative.parts) != 2 or relative.parts[0] != "bin" or
                    not re.fullmatch(r"python(?:\d+(?:\.\d+)?)?", relative.parts[1]) or
                    resolved != expected_interpreter):
                raise RecoveryError(f"restored selected-copy link is broken or escaping: {path}")


def _relocate_staged_runtime(staged: Path, final: Path, robot_python: Path) -> None:
    """Make staged venv references valid after the outer atomic rename."""
    hand_bin = staged / "runtime/hand/venv/bin"
    robot_resolved = robot_python.resolve(strict=True)
    if hand_bin.is_dir():
        for path in hand_bin.iterdir():
            if (path.is_symlink() and
                    re.fullmatch(r"python(?:\d+(?:\.\d+)?)?", path.name) and
                    path.resolve(strict=True) == robot_resolved):
                path.unlink()
                os.symlink(os.path.relpath(robot_python, path.parent), path)
    old = str(staged)
    new = str(final)
    for runtime in (staged / "runtime/hand/venv", staged / "runtime/camera/venv"):
        for path in runtime.rglob("*"):
            if path.is_symlink() or not path.is_file():
                continue
            data = path.read_bytes()
            if b"\x00" in data or old.encode() not in data:
                continue
            try:
                text = data.decode("utf-8")
            except UnicodeDecodeError:
                continue
            path.write_text(text.replace(old, new), encoding="utf-8")


def _assert_no_staging_references(root: Path, staging_prefix: str) -> None:
    marker = staging_prefix.encode()
    for runtime in (root / "runtime/hand/venv", root / "runtime/camera/venv"):
        for path in runtime.rglob("*"):
            if path.is_symlink() or not path.is_file():
                continue
            data = path.read_bytes()
            if b"\x00" not in data and marker in data:
                raise RecoveryError(f"restored runtime retains staging path: {path}")


def verify(package: Path) -> tuple[dict, dict]:
    package = package.expanduser().absolute()
    manifest = portable.verify(package)
    if manifest["name"] != "md-wla-unified-revo2-recovery":
        raise RecoveryError("not a unified Revo2 recovery package")
    receipt = _load_receipt(package)
    protocol = receipt.get("protocol", {})
    try:
        robot = package / portable.relative(protocol["robot_path"])
        thor = package / portable.relative(protocol["thor_path"])
    except (KeyError, TypeError, ValueError) as exc:
        raise RecoveryError("invalid protocol receipt") from exc
    expected = protocol.get("sha256")
    if not isinstance(expected, str) or sha256(robot) != expected or sha256(thor) != expected:
        raise RecoveryError("robot/Thor protocol artifact mismatch")
    if receipt.get("thor_environment") != {
            "status": "pending-environment-installation", "artifact_only": True}:
        raise RecoveryError("Thor artifact must remain explicitly pending installation")
    generated = package / HAND_DESTINATION
    declaration = receipt.get("generated_source")
    expected_declaration = {
        "destination": HAND_DESTINATION.as_posix(),
        "git_metadata_packaged": False,
        "generator_receipt": generator.RECEIPT,
        "generator_schema": GENERATOR_SCHEMA,
        "version_schema": UNIFIED_VERSION_SCHEMA,
        "unified_executor_version": UNIFIED_EXECUTOR_VERSION,
        "capabilities": UNIFIED_CAPABILITIES,
    }
    if declaration != expected_declaration:
        raise RecoveryError("generated source declaration mismatch")
    if (generated / ".git").exists() or (generated / ".git").is_symlink():
        raise RecoveryError("generated source package must not contain .git")
    generator_receipt = portable.load_json(generated / generator.RECEIPT)
    if (generator_receipt.get("schema") != GENERATOR_SCHEMA or
            generator_receipt.get("base_commit") != generator.BASE_COMMIT or
            generator_receipt.get("lifecycle_patch_sha256") != sha256(generator.LIFECYCLE_PATCH) or
            generator_receipt.get("unified_patch_sha256") != sha256(generator.UNIFIED_PATCH) or
            generator_receipt.get("protocol_artifact") != {
                "path": "src/revo2_control/sonic_contract.py",
                "required_consumers": ["g1-runtime", "thor-feedback-validator"],
                "compatibility": "strict unified feedback keys; legacy validators reject capabilities",
            }):
        raise RecoveryError("generated executor identity/provenance mismatch")
    files = generator_receipt.get("files")
    if set(files or {}) != generator.CHANGED or any(
            set(metadata) != {"sha256"} or
            sha256(generated / path) != metadata["sha256"]
            for path, metadata in (files or {}).items()):
        raise RecoveryError("generated executor changed-file hash mismatch")
    markers = _literal_assignments(
        generated / "src/revo2_control/sonic_physical_agent.py",
        {"VERSION_SCHEMA", "UNIFIED_EXECUTOR_VERSION"})
    state_path = generated / "src/revo2_control/sonic_agent_state.py"
    contract_path = generated / "src/revo2_control/sonic_contract.py"
    if (markers != {"VERSION_SCHEMA": UNIFIED_VERSION_SCHEMA,
                    "UNIFIED_EXECUTOR_VERSION": UNIFIED_EXECUTOR_VERSION} or
            not _contains_literal(state_path, UNIFIED_CAPABILITIES) or
            not _contains_literal(contract_path, UNIFIED_CAPABILITIES)):
        raise RecoveryError("generated executor version/capabilities mismatch")
    packaged_receipts = {}
    for host, directory in (("robot", package / "tools"), ("thor", package / "thor-tools")):
        source_receipt = portable.load_json(directory / "source-receipt.json")
        if source_receipt.get("schema") != sync_deployment.SCHEMA or source_receipt.get("host") != host:
            raise RecoveryError(f"invalid {host} tool receipt")
        expected_files = source_receipt.get("files", {})
        if not isinstance(expected_files, dict) or any(
                not (directory / name).is_file() or sha256(directory / name) != digest
                for name, digest in expected_files.items()):
            raise RecoveryError(f"{host} tool receipt mismatch")
        packaged_receipts[host] = source_receipt
    if receipt.get("tool_receipts") != packaged_receipts:
        raise RecoveryError("top-level and packaged tool receipts differ")
    runtime = package / "components/robot-runtime.tar.gz"
    inputs = receipt.get("inputs")
    if (not isinstance(inputs, dict) or
            inputs.get("robot_runtime", {}).get("sha256") != sha256(runtime) or
            inputs.get("site", {}).get("sha256") != sha256(package / "deploy/site.json")):
        raise RecoveryError("packaged runtime/site input provenance mismatch")
    return manifest, receipt


def _runtime_cfg(archive: Path, prefix: str) -> dict:
    wanted = prefix.rstrip("/") + "/pyvenv.cfg"
    with tarfile.open(archive, "r:*") as handle:
        members = portable.archive_members(handle)
        matches = [member for member in members if member.name.rstrip("/") == wanted and member.isfile()]
        if len(matches) != 1:
            raise RecoveryError(f"runtime archive lacks exactly one {wanted}")
        if matches[0].size > 64 * 1024:
            raise RecoveryError("runtime pyvenv.cfg exceeds 64 KiB")
        stream = handle.extractfile(matches[0])
        if stream is None:
            raise RecoveryError("cannot read runtime pyvenv.cfg")
        data = stream.read(64 * 1024 + 1)
        if len(data) != matches[0].size:
            raise RecoveryError("runtime pyvenv.cfg size mismatch")
        with tempfile.TemporaryDirectory(prefix=".runtime-cfg-") as temporary:
            path = Path(temporary) / "pyvenv.cfg"
            path.write_bytes(data)
            return portable.read_venv_cfg(path)


def restore(*, package: Path, destination: Path, camera_python: Path,
            expected_machine: str | None = None, expected_abi: str | None = None) -> dict:
    """Verify and atomically restore to a new root; Thor remains artifact-only."""
    package = package.expanduser().absolute()
    destination = destination.expanduser().absolute()
    if destination.exists() or destination.is_symlink():
        raise RecoveryError(f"destination already exists: {destination}")
    manifest, receipt = verify(package)
    machine = manifest["platform"].get("machine")
    abi = manifest["platform"].get("python_abi")
    if expected_machine is not None and expected_machine != machine:
        raise RecoveryError(f"expected machine differs from package label: {expected_machine} != {machine}")
    if expected_abi is not None and expected_abi != abi:
        raise RecoveryError(f"expected ABI differs from package label: {expected_abi} != {abi}")
    if not isinstance(machine, str) or platform.machine() != machine:
        raise RecoveryError(f"architecture mismatch: target={platform.machine()}, required={machine}")
    if not isinstance(abi, str) or not abi:
        raise RecoveryError("package has no Python ABI contract")
    # Validate both captured venv descriptors before creating a destination parent.
    archive = package / "components/robot-runtime.tar.gz"
    hand_cfg = _runtime_cfg(archive, HAND_VENV_PREFIX)
    camera_cfg = _runtime_cfg(archive, CAMERA_VENV_PREFIX)
    camera_info = portable.probe_python(camera_python)
    portable.check_interpreter(camera_info, camera_cfg, "cpython-38", machine)

    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=f".{destination.name}.restore-", dir=destination.parent) as temporary:
        staged = Path(temporary) / "root"
        staged.mkdir()
        for name in ("assets", "tools", "thor-tools", "thor", "deploy"):
            shutil.copytree(package / name, staged / name, symlinks=True)
        shutil.copy2(package / RECOVERY_RECEIPT, staged / RECOVERY_RECEIPT)
        portable.extract_files(archive, ROBOT_RUNTIME_PREFIX, staged / "runtime/python")
        robot_python = staged / "runtime/python/bin/python3.10"
        robot_info = portable.probe_python(robot_python)
        portable.check_interpreter(robot_info, hand_cfg, abi, machine)
        hand_root = staged / "runtime/hand"
        hand_root.mkdir(parents=True)
        shutil.copytree(package / HAND_DESTINATION, staged / HAND_DESTINATION, symlinks=True)
        portable.restore_runtime(archive, HAND_VENV_PREFIX, hand_root / "venv",
                                 robot_python, abi, expected_machine=machine)
        portable.restore_runtime(archive, CAMERA_VENV_PREFIX, staged / "runtime/camera/venv",
                                 camera_python, "cpython-38", expected_machine=machine)
        staging_prefix = str(staged)
        _relocate_staged_runtime(staged, destination, robot_python)
        _check_tree_links(staged, camera_python)
        _assert_no_staging_references(staged, staging_prefix)
        if destination.exists() or destination.is_symlink():
            raise RecoveryError(f"destination appeared during restore: {destination}")
        os.rename(staged, destination)
    return {"destination": str(destination), "machine": machine, "python_abi": abi,
            "protocol_sha256": receipt["protocol"]["sha256"],
            "thor_environment": "pending-environment-installation"}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    builder = commands.add_parser("build")
    builder.add_argument("--output", type=Path, required=True)
    builder.add_argument("--assets", type=Path, required=True)
    builder.add_argument("--site", type=Path, required=True)
    builder.add_argument("--robot-runtime", type=Path, required=True)
    builder.add_argument("--baseline-bundle", type=Path, default=BASELINE_BUNDLE)
    builder.add_argument("--machine", default="aarch64")
    builder.add_argument("--python-abi", default="cpython-310")
    checker = commands.add_parser("verify")
    checker.add_argument("--package", type=Path, required=True)
    restorer = commands.add_parser("restore")
    restorer.add_argument("--package", type=Path, required=True)
    restorer.add_argument("--destination", type=Path, required=True)
    restorer.add_argument("--camera-python", type=Path, required=True)
    restorer.add_argument("--expected-machine")
    restorer.add_argument("--expected-abi")
    args = parser.parse_args(argv)
    try:
        if args.command == "build":
            manifest = build(output=args.output, assets=args.assets, site=args.site,
                             robot_runtime=args.robot_runtime, baseline_bundle=args.baseline_bundle,
                             machine=args.machine, python_abi=args.python_abi)
            print(f"UNIFIED_RECOVERY_BUILT {args.output} files={len(manifest['files'])}")
        elif args.command == "verify":
            manifest, receipt = verify(args.package)
            print(f"UNIFIED_RECOVERY_VERIFIED {args.package} files={len(manifest['files'])} "
                  f"protocol_sha256={receipt['protocol']['sha256']} "
                  "thor_environment=pending-environment-installation")
        else:
            result = restore(package=args.package, destination=args.destination,
                             camera_python=args.camera_python,
                             expected_machine=args.expected_machine, expected_abi=args.expected_abi)
            print(json.dumps(result, indent=2, sort_keys=True))
        return 0
    except (RecoveryError, portable.DeploymentError, OSError, ValueError,
            tarfile.TarError, subprocess.CalledProcessError) as exc:
        print(f"UNIFIED_RECOVERY_REFUSED: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
