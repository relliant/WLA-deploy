#!/usr/bin/env python3
"""Build an offline, uncommitted unified Revo2 executor candidate."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from revo2_agent_correlation_patch import PatchError, _git, _git_environment, git_blob
from revo2_controller_id_removal import stage as remove_controller_id

BASE_COMMIT = "895d45a7f8945dc398b280cdee9ce4040f3bd8ff"
SOURCE_BLOBS = {
    "src/revo2_control/physical_hand_worker.py": "3dab2244f2d856454c2bd7ed52c23aa6846c2faa",
    "src/revo2_control/sonic_agent_state.py": "a70a3e11d99c6fe0f6425486c122cf08f1ffabe9",
    "src/revo2_control/sonic_contract.py": "7f2f8441af88aeb219526e9a118b30447c3ab417",
    "src/revo2_control/sonic_physical_agent.py": "5bf72dc1898457c0824fbf7753d9b71dffe0fb72",
}
DEPLOYED_G1_SHA256 = {
    "sonic_agent_state.py": "2eeae60ecb131e03b97ffb5d9f2cc3a24390c98fc9b6d32620fd656924d6b1ec",
    "sonic_contract.py": "426652be76c0e7039fb7c06de57cce49b420d4e7c8d2b206b50174c907cdfe9d",
    "sonic_physical_agent.py": "3fc62b7486f0939a459826f8c6fe687629316ff748220ca140ed00e1afe10b19",
    "sonic_glove_source.py": "07f92ac3e5863ee32781e1c77df0508997dabeacb23f417b8493900b29927cd8",
}
LIFECYCLE_PATCH = Path(__file__).with_name("revo2_agent_lifecycle.patch")
UNIFIED_PATCH = Path(__file__).with_name("revo2_unified_executor.patch")
IDENTITY_PATCH = Path(__file__).with_name("revo2_dual_channel_identity.patch")
RECEIPT = "md_wla_revo2_unified_executor.json"
CHANGED = {
    "src/revo2_control/physical_hand_worker.py",
    "src/revo2_control/sonic_agent_state.py",
    "src/revo2_control/sonic_contract.py",
    "src/revo2_control/sonic_glove_source.py",
    "src/revo2_control/sonic_physical_agent.py",
    "tests/test_md_wla_lifecycle.py",
    "tests/test_md_wla_unified.py",
    "tests/test_sonic_physical_agent.py",
    "src/revo2_control/sonic_hand_identity.py",
    "tests/test_sonic_hand_identity.py",
}


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def generate(source_root: Path, output_root: Path) -> dict:
    source_root = source_root.expanduser().resolve(strict=True)
    output_root = output_root.expanduser().resolve()
    if output_root.exists() or output_root.is_symlink():
        raise PatchError("output root must not already exist")
    if source_root == output_root or source_root in output_root.parents or output_root in source_root.parents:
        raise PatchError("source and output roots must be separate, non-nested paths")
    if Path(_git(source_root, "rev-parse", "--show-toplevel")).resolve() != source_root:
        raise PatchError("source root must be the checkout root")
    if _git(source_root, "rev-parse", "HEAD") != BASE_COMMIT:
        raise PatchError("source HEAD must match the pinned deployed commit")
    if _git(source_root, "status", "--porcelain=v1", "--untracked-files=all"):
        raise PatchError("source checkout must be clean")
    for name, blob in SOURCE_BLOBS.items():
        if git_blob((source_root / name).read_bytes()) != blob:
            raise PatchError("source blob mismatch: " + name)
    subprocess.run([
        "git", "-c", "protocol.allow=never", "-c", "protocol.file.allow=always",
        "-c", "core.hooksPath=/dev/null", "clone", "--no-hardlinks", "--no-checkout",
        "--", source_root.as_uri(), str(output_root),
    ], check=True, capture_output=True, env=_git_environment())
    _git(output_root, "checkout", "--detach", BASE_COMMIT)
    _git(output_root, "apply", "--check", str(LIFECYCLE_PATCH.resolve()))
    _git(output_root, "apply", str(LIFECYCLE_PATCH.resolve()))

    package = output_root / "src/revo2_control"
    staged = output_root / ".md-wla-controller-removal"
    removal = remove_controller_id(package, staged)
    for name in DEPLOYED_G1_SHA256:
        shutil.copyfile(staged / name, package / name)
    shutil.rmtree(staged)
    actual = {name: removal["files"][name]["output_sha256"] for name in DEPLOYED_G1_SHA256}
    if actual != DEPLOYED_G1_SHA256:
        raise PatchError("controller-removal baseline does not match deployed G1 receipt")

    _git(output_root, "apply", "--check", str(UNIFIED_PATCH.resolve()))
    _git(output_root, "apply", str(UNIFIED_PATCH.resolve()))
    _git(output_root, "apply", "--check", str(IDENTITY_PATCH.resolve()))
    _git(output_root, "apply", str(IDENTITY_PATCH.resolve()))
    changed = _git(output_root, "diff", "--name-only").splitlines()
    changed += _git(output_root, "ls-files", "--others", "--exclude-standard").splitlines()
    changed_paths = set(changed)
    if changed_paths != CHANGED:
        raise PatchError(f"candidate changed unexpected paths: {sorted(changed_paths ^ CHANGED)}")
    files = {name: {"sha256": _sha(output_root / name)} for name in sorted(CHANGED)}
    receipt = {
        "schema": "md_wla.revo2_unified_executor.v1",
        "base_commit": BASE_COMMIT,
        "baseline": "correlation already in base; lifecycle then controller-ID removal",
        "deployed_g1_sha256": DEPLOYED_G1_SHA256,
        "lifecycle_patch_sha256": _sha(LIFECYCLE_PATCH),
        "unified_patch_sha256": _sha(UNIFIED_PATCH),
        "dual_channel_identity_patch_sha256": _sha(IDENTITY_PATCH),
        "files": files,
        "protocol_artifact": {
            "path": "src/revo2_control/sonic_contract.py",
            "required_consumers": ["g1-runtime", "thor-feedback-validator"],
            "compatibility": "strict unified feedback keys; legacy validators reject capabilities",
        },
        "activation": "candidate only; uncommitted, not installed or started",
    }
    (output_root / RECEIPT).write_text(json.dumps(receipt, indent=2, sort_keys=True) + "\n")
    return receipt


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        result = generate(args.source_root, args.output_root)
    except (OSError, UnicodeError, PatchError, subprocess.CalledProcessError) as exc:
        print(f"revo2 unified candidate refused: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
