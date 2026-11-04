"""Setuptools hooks used only by the immutable Revo2 release-wheel build.

Normal developer installs keep their ordinary setuptools behaviour.  The
release builder sets ``REVO2_RELEASE_BUILD=1`` and supplies the commit of the
clean archived checkout through ``REVO2_SOURCE_COMMIT``.  ``bdist_wheel``
copies files from ``egg-info`` into ``dist-info``, where wheel's RECORD writer
then hashes this file along with the rest of the installed release.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess

from setuptools import setup
from setuptools.command.egg_info import egg_info

_BUILD_METADATA_NAME = "revo2_build_metadata.json"
_COMMIT_PATTERN = re.compile(r"[0-9a-f]{40}\Z")


def _git_output(root: Path, *args: str) -> str:
    completed = subprocess.run(
        ("git", "-C", str(root), *args),
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    return completed.stdout.strip()


def _release_source_commit(root: Path) -> str | None:
    if os.environ.get("REVO2_RELEASE_BUILD") != "1":
        return None
    candidate = os.environ.get("REVO2_SOURCE_COMMIT", "")
    if not _COMMIT_PATTERN.fullmatch(candidate):
        raise RuntimeError(
            "REVO2_SOURCE_COMMIT must be the exact 40-character lowercase commit"
        )

    # Direct builds from a checkout must agree with a clean HEAD.  The
    # supported release script builds a git archive, which intentionally has
    # no .git directory and therefore uses the commit it proved before export.
    if (root / ".git").exists():
        top_level = Path(_git_output(root, "rev-parse", "--show-toplevel")).resolve()
        if top_level != root.resolve():
            raise RuntimeError("release package root is not the git checkout root")
        head = _git_output(root, "rev-parse", "HEAD").lower()
        if candidate != head:
            raise RuntimeError("REVO2_SOURCE_COMMIT does not match checkout HEAD")
        if _git_output(root, "status", "--porcelain=v1", "--untracked-files=all"):
            raise RuntimeError("release wheel requires a clean git checkout")
    return candidate


class Revo2ReleaseEggInfo(egg_info):
    """Put immutable source provenance into the wheel's dist-info directory."""

    def run(self) -> None:
        super().run()
        destination = Path(self.egg_info) / _BUILD_METADATA_NAME
        source_commit = _release_source_commit(Path(__file__).resolve().parent)
        if source_commit is None:
            # Never let an ignored egg-info directory leak stale release
            # evidence into a normal developer build.
            destination.unlink(missing_ok=True)
            return
        payload = {
            "schema": "revo2.build_metadata.v1",
            "source_commit": source_commit,
        }
        destination.write_text(
            json.dumps(payload, sort_keys=True, separators=(",", ":")) + "\n",
            encoding="utf-8",
        )
        destination.chmod(0o644)


setup(cmdclass={"egg_info": Revo2ReleaseEggInfo})
