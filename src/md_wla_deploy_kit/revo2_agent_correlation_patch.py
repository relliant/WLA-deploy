#!/usr/bin/env python3
"""Generate a separate, offline patched Revo2 checkout; never install or activate it.

Requires only Python's standard library and git. The input must be the clean,
exact pinned checkout. The output must not exist and must be outside the input.
Example::

    python revo2_agent_correlation_patch.py --source-root /local/revo2-base \
        --output-root /local/revo2-correlation-fixed

By default the generated checkout has an uncommitted source patch and receipt.
With --release, it has a deterministic clean child commit instead; commit/tree
identities are printed separately from the committed receipt to avoid a circular
hash. Both modes still require review and validation before deliberate launcher
pin/deployment changes. This tool never contacts a host, opens a hand transport,
installs packages, or changes a launcher/service.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

BASE_COMMIT = "bbde633377f4c2e1771595d34867392e449b7470"
SOURCE_PATH = Path("src/revo2_control/sonic_physical_agent.py")
# Exact Git blob identity of the deployed, clean source at BASE_COMMIT.
SOURCE_BLOB = "f2f860039a71f19af79e98b2f70ec616570a01c7"
PATCH_ID = "md-wla-revo2-immutable-inflight-v1"
RECEIPT_NAME = "md_wla_revo2_correlation_patch.json"
# Release v1 identity and date are deliberately fixed, independent of the host,
# path, wall clock, user configuration and signing setup. Changing these values
# changes the release commit ID; they are part of this patch's release format.
RELEASE_NAME = "MD WLA Deploy Bot"
RELEASE_EMAIL = "md-wla-deploy-bot@localhost"
RELEASE_DATE = "2026-10-19T00:00:00+00:00"
RELEASE_MESSAGE = "Fix Revo2 immutable in-flight acknowledgement correlation"
OLD_GUARD = '''            if not apply:
                continue
            # Cancel generation N is followed by movement generation N+1; this
'''
NEW_GUARD = '''            if not apply:
                continue
            # Keep the first dispatch envelope immutable until its ACK/drop or
            # an explicit cancel/recovery boundary retires it. A body heartbeat
            # may change the effective deadline of this same command sequence;
            # re-dispatching would overwrite the envelope its worker will ACK.
            if (plan.session_id, seq) in self.inflight[side]:
                continue
            # Cancel generation N is followed by movement generation N+1; this
'''


class PatchError(ValueError):
    """The requested source/output does not satisfy the patch's identity gates."""


def git_blob(data: bytes) -> str:
    return hashlib.sha1(b"blob " + str(len(data)).encode("ascii") + b"\0" + data).hexdigest()


def _replace_guard(source: str) -> str:
    """Replace the one dispatch guard; caller must establish source identity."""
    if source.count(OLD_GUARD) != 1:
        raise PatchError("expected exactly one original dispatch guard")
    return source.replace(OLD_GUARD, NEW_GUARD, 1)


def patch_source(source: bytes) -> bytes:
    """Patch only the exact deployed source bytes, including their full-file pin."""
    if git_blob(source) != SOURCE_BLOB:
        raise PatchError("source blob does not match the pinned deployed agent")
    return _replace_guard(source.decode("utf-8")).encode("utf-8")


def _git_environment() -> dict[str, str]:
    # Discard inherited repository/index/object/config/identity overrides. A
    # user's global filters, hooks, URL rewrites or signing settings must not
    # affect either the copied tree or its reproducible release identity.
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_SYSTEM="/dev/null",
               GIT_CONFIG_NOSYSTEM="1", GIT_OPTIONAL_LOCKS="0", LC_ALL="C")
    return env


def _git(root: Path, *args: str, extra_env: dict[str, str] | None = None) -> str:
    return subprocess.run(
        ["git", "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false",
         "-c", "core.autocrlf=false", "-C", str(root), *args],
        check=True, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        env={**_git_environment(), **(extra_env or {})},
    ).stdout.strip()


def _release_candidate(root: Path, original_receipt: dict) -> dict:
    """Commit just the source+receipt in the new checkout, without running hooks.

    commit-tree does not invoke commit hooks and is explicitly unsigned. The
    committed receipt stays release-ID-free; returned release IDs are external output.
    """
    paths = {SOURCE_PATH.as_posix(), RECEIPT_NAME}
    _git(root, "add", "--force", "--", *sorted(paths))
    tree = _git(root, "write-tree")
    changed = set(_git(root, "diff-tree", "--no-commit-id", "--name-only", "-r",
                       BASE_COMMIT, tree).splitlines())
    if changed != paths:
        raise PatchError("release tree must change exactly the agent source and patch receipt")
    for name in paths:
        if _git(root, "rev-parse", f"{tree}:{name}") != git_blob((root / name).read_bytes()):
            raise PatchError("release index content differs from the intended candidate bytes")
    identity = {
        "GIT_AUTHOR_NAME": RELEASE_NAME, "GIT_AUTHOR_EMAIL": RELEASE_EMAIL,
        "GIT_COMMITTER_NAME": RELEASE_NAME, "GIT_COMMITTER_EMAIL": RELEASE_EMAIL,
        "GIT_AUTHOR_DATE": RELEASE_DATE, "GIT_COMMITTER_DATE": RELEASE_DATE,
    }
    commit = _git(root, "commit-tree", "--no-gpg-sign", tree, "-p", BASE_COMMIT,
                  "-m", RELEASE_MESSAGE, extra_env=identity)
    _git(root, "update-ref", "--no-deref", "HEAD", commit, BASE_COMMIT)
    if _git(root, "rev-list", "--parents", "-n", "1", "HEAD") != f"{commit} {BASE_COMMIT}":
        raise PatchError("release commit must have exactly the pinned base as its parent")
    if _git(root, "status", "--porcelain=v1", "--untracked-files=all"):
        raise PatchError("release checkout must be clean")
    return {**original_receipt, "release_commit": commit, "release_tree": tree,
            "release_parent": BASE_COMMIT}


def generate(source_root: Path, output_root: Path, release: bool = False) -> dict:
    """Clone a clean local checkout and patch only the independent candidate.

    All identity and destination checks precede output creation. A failed git
    operation may leave an incomplete candidate; it is never removed or reused
    automatically, and the input checkout is never written. With release=True,
    commit only the source and receipt with a fixed identity/date and one base
    parent, verify cleanliness, and return release_commit/release_tree separately
    from the committed receipt. No reference in the input checkout is changed.
    """
    source_root = source_root.expanduser().resolve(strict=True)
    requested_output = output_root.expanduser()
    if requested_output.exists() or requested_output.is_symlink():
        raise PatchError("output root must not already exist")
    output_root = requested_output.resolve()
    if (source_root == output_root or source_root in output_root.parents
            or output_root in source_root.parents):
        raise PatchError("source and output roots must be separate, non-nested paths")
    if Path(_git(source_root, "rev-parse", "--show-toplevel")).resolve() != source_root:
        raise PatchError("source root must be the checkout root")
    if _git(source_root, "rev-parse", "HEAD") != BASE_COMMIT:
        raise PatchError("source checkout HEAD does not match the pinned base commit")
    if _git(source_root, "status", "--porcelain=v1", "--untracked-files=all"):
        raise PatchError("source checkout must be clean, including untracked files")
    original = (source_root / SOURCE_PATH).read_bytes()
    patched = patch_source(original)
    # Local-only clone; no fetch, submodule recursion, checkout hook, hardlinks,
    # or dependency on source objects after generation. Explicit file:// avoids
    # interpreting a user path as a remote SCP address.
    subprocess.run(
        ["git", "-c", "protocol.allow=never", "-c", "protocol.file.allow=always",
         "-c", "core.hooksPath=/dev/null",
         "clone", "--no-hardlinks", "--no-checkout", "--",
         source_root.as_uri(), str(output_root)],
        check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        env=_git_environment(),
    )
    _git(output_root, "-c", "core.hooksPath=/dev/null", "checkout", "--detach", BASE_COMMIT)
    if (output_root / SOURCE_PATH).read_bytes() != original:
        raise PatchError("candidate source changed while cloning; output was not patched")
    (output_root / SOURCE_PATH).write_bytes(patched)
    receipt = {
        "schema": "md_wla.revo2_correlation_patch.v1",
        "patch_id": PATCH_ID,
        "base_commit": BASE_COMMIT,
        "source_path": SOURCE_PATH.as_posix(),
        "original_git_blob": SOURCE_BLOB,
        "original_sha256": hashlib.sha256(original).hexdigest(),
        "patched_sha256": hashlib.sha256(patched).hexdigest(),
        "strategy": "suppress redispatch of outstanding (side, session_id, seq)",
        "activation": ("not installed; deterministic release candidate requires validation before deployment"
                       if release else "not installed; review, test and commit candidate before deployment"),
    }
    (output_root / RECEIPT_NAME).write_text(
        json.dumps(receipt, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    return _release_candidate(output_root, receipt) if release else receipt


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-root", required=True, type=Path)
    parser.add_argument("--output-root", required=True, type=Path)
    parser.add_argument("--release", action="store_true",
                        help="create a deterministic clean child commit in the output checkout only")
    args = parser.parse_args(argv)
    try:
        receipt = generate(args.source_root, args.output_root, release=args.release)
    except (OSError, UnicodeError, PatchError, subprocess.CalledProcessError) as error:
        print(f"revo2 correlation patch refused: {error}", file=sys.stderr)
        return 1
    print(json.dumps(receipt, sort_keys=True, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
