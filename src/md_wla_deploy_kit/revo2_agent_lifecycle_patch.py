#!/usr/bin/env python3
"""Build a clean, deterministic hand-agent candidate offline; never activate it.

The input must be the exact clean deployed 895d45a7 checkout. Only its two
worker/parent source files and a receipt change. No SDK or hardware is imported.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from revo2_agent_correlation_patch import PatchError, _git, _git_environment, git_blob

BASE_COMMIT = "895d45a7f8945dc398b280cdee9ce4040f3bd8ff"
SOURCE_BLOBS = {
    "src/revo2_control/physical_hand_worker.py": "3dab2244f2d856454c2bd7ed52c23aa6846c2faa",
    "src/revo2_control/sonic_physical_agent.py": "5bf72dc1898457c0824fbf7753d9b71dffe0fb72",
}
PATCH_PATH = Path(__file__).with_name("revo2_agent_lifecycle.patch")
RECEIPT_NAME = "md_wla_revo2_lifecycle_patch.json"
TEST_PATH = "tests/test_md_wla_lifecycle.py"


def generate(source_root: Path, output_root: Path) -> dict:
    source_root = source_root.expanduser().resolve(strict=True)
    if output_root.exists() or output_root.is_symlink():
        raise PatchError("output root must not already exist")
    output_root = output_root.expanduser().resolve()
    if source_root == output_root or source_root in output_root.parents or output_root in source_root.parents:
        raise PatchError("source and output roots must be separate, non-nested paths")
    if Path(_git(source_root, "rev-parse", "--show-toplevel")).resolve() != source_root:
        raise PatchError("source root must be the checkout root")
    if _git(source_root, "rev-parse", "HEAD") != BASE_COMMIT:
        raise PatchError("source HEAD must match the pinned deployed commit")
    if _git(source_root, "status", "--porcelain=v1", "--untracked-files=all"):
        raise PatchError("source checkout must be clean")
    for path, blob in SOURCE_BLOBS.items():
        if git_blob((source_root / path).read_bytes()) != blob:
            raise PatchError("source blob mismatch: " + path)
    subprocess.run([
        "git", "-c", "protocol.allow=never", "-c", "protocol.file.allow=always",
        "-c", "core.hooksPath=/dev/null", "clone", "--no-hardlinks", "--no-checkout",
        "--", source_root.as_uri(), str(output_root),
    ], check=True, capture_output=True, env=_git_environment())
    _git(output_root, "checkout", "--detach", BASE_COMMIT)
    _git(output_root, "apply", "--check", str(PATCH_PATH.resolve()))
    _git(output_root, "apply", str(PATCH_PATH.resolve()))
    receipt = {
        "schema": "md_wla.revo2_lifecycle_patch.v1", "base_commit": BASE_COMMIT,
        "patch_sha256": hashlib.sha256(PATCH_PATH.read_bytes()).hexdigest(),
        "files": {path: {"base_blob": blob,
                         "sha256": hashlib.sha256((output_root / path).read_bytes()).hexdigest()}
                  for path, blob in SOURCE_BLOBS.items()},
        "activation": "candidate only; not installed or started",
    }
    (output_root / RECEIPT_NAME).write_text(json.dumps(receipt, indent=2, sort_keys=True) + "\n")
    paths = set(SOURCE_BLOBS) | {RECEIPT_NAME, TEST_PATH}
    _git(output_root, "add", "--force", "--", *sorted(paths))
    tree = _git(output_root, "write-tree")
    if set(_git(output_root, "diff-tree", "--no-commit-id", "--name-only", "-r",
                BASE_COMMIT, tree).splitlines()) != paths:
        raise PatchError("candidate must change exactly the pinned sources, regression test and receipt")
    for path in paths:
        if _git(output_root, "rev-parse", f"{tree}:{path}") != git_blob((output_root / path).read_bytes()):
            raise PatchError("index content mismatch: " + path)
    identity = {
        "GIT_AUTHOR_NAME": "MD WLA Deploy Bot", "GIT_COMMITTER_NAME": "MD WLA Deploy Bot",
        "GIT_AUTHOR_EMAIL": "md-wla-deploy-bot@localhost",
        "GIT_COMMITTER_EMAIL": "md-wla-deploy-bot@localhost",
        "GIT_AUTHOR_DATE": "2026-11-03T00:00:00+00:00",
        "GIT_COMMITTER_DATE": "2026-11-03T00:00:00+00:00",
    }
    commit = _git(output_root, "commit-tree", "--no-gpg-sign", tree, "-p", BASE_COMMIT,
                  "-m", "Supervise Revo2 connection lifetime outside native SDK cancellation",
                  extra_env=identity)
    _git(output_root, "update-ref", "--no-deref", "HEAD", commit, BASE_COMMIT)
    if _git(output_root, "status", "--porcelain=v1", "--untracked-files=all"):
        raise PatchError("release checkout must be clean")
    return {**receipt, "release_commit": commit, "release_tree": tree}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    args = parser.parse_args(argv)
    print(json.dumps(generate(args.source_root, args.output_root), indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
