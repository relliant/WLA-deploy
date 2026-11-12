"""The runtime package must not take precedence over the interpreter's paths.

NVIDIA's ``gr00t`` client is installed in site-packages, but this repository
also has ``src/md_wla_thor/gr00t`` for its own adapter modules.  If importing
``md_wla_thor`` puts ``src/md_wla_thor`` ahead of the interpreter's configured
paths, ``import gr00t`` resolves to the adapter package and
``gr00t.policy.server_client`` disappears.
"""
from pathlib import Path
import subprocess
import sys
import textwrap

import pytest

# Importing the runtime start module pulls the packaged runtime dependencies
# (numpy among them).  Without them the subprocess fails before it can say
# anything about path precedence, so run this only where they are installed.
pytest.importorskip("numpy")

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"

PROGRAM = textwrap.dedent(
    """
    import sys
    import md_wla_thor.md_wla_thor_start  # noqa: F401  -- import-time path mutation
    import gr00t
    assert gr00t.__file__.startswith(sys.argv[1]), gr00t.__file__
    from gr00t.policy.server_client import PolicyClient  # noqa: F401
    import md_wla_thor.gr00t.gr00t_official_client as client
    assert client.__file__.startswith(sys.argv[2]), client.__file__
    """
)


def test_runtime_import_does_not_shadow_installed_gr00t(tmp_path):
    installed = tmp_path / "site-packages"
    (installed / "gr00t/policy").mkdir(parents=True)
    (installed / "gr00t/__init__.py").write_text('"""installed gr00t"""\n')
    (installed / "gr00t/policy/__init__.py").write_text("")
    (installed / "gr00t/policy/server_client.py").write_text("class PolicyClient: pass\n")

    # The checkout src precedes the installed tree, mirroring a script launch; the
    # package directory must still be added behind both.
    proc = subprocess.run(
        [sys.executable, "-c", PROGRAM, str(installed), str(SRC)],
        capture_output=True, text=True,
        env={"PYTHONPATH": f"{SRC}:{installed}"},
        cwd=tmp_path,
    )
    assert proc.returncode == 0, proc.stderr
