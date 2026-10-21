"""Local regression for the native lease guard's observation-bootstrap deadline.

The guard is C++ and the deployed receiver is built on the robot, but the wait
semantics are a local property that needs no hardware: `tests/native/
lease_guard_wait_check.cpp` drives the real `native/md_wla/lease_guard.hpp` with
a controllable clock. Compiling it here is what keeps "0 means wait forever,
waiting authorizes nothing, a bound still fails closed" enforceable in CI.
"""
from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[2]
SOURCE = Path(__file__).resolve().with_name("lease_guard_wait_check.cpp")
GUARD_INCLUDE = ROOT / "native" / "md_wla"
JSON_CANDIDATES = (
    Path("/usr/include/nlohmann/json.hpp"),
    Path("/usr/local/include/nlohmann/json.hpp"),
)


def json_include_dir():
    for candidate in JSON_CANDIDATES:
        if candidate.is_file():
            return candidate.parent.parent
    found = shutil.which("pkg-config")
    if found:
        result = subprocess.run(("pkg-config", "--cflags-only-I", "nlohmann_json"),
                                capture_output=True, text=True)
        for token in result.stdout.split():
            if token.startswith("-I"):
                return Path(token[2:])
    # Conda-style installs keep the header under an environment prefix.
    for prefix in (Path.home() / "miniconda3", Path.home() / "anaconda3", Path("/opt/conda")):
        if (prefix / "include" / "nlohmann" / "json.hpp").is_file():
            return prefix / "include"
    return None


def test_guard_wait_deadline_properties(tmp_path):
    compiler = shutil.which("g++") or shutil.which("c++")
    if compiler is None:
        pytest.skip("no C++ compiler available for the native guard check")
    include = json_include_dir()
    if include is None:
        pytest.skip("nlohmann/json.hpp not found; native guard check needs it")
    binary = tmp_path / "lease_guard_wait_check"
    compile_result = subprocess.run(
        (compiler, "-std=c++17", "-O0", "-Wall", "-Werror", "-I", str(GUARD_INCLUDE),
         "-I", str(include), str(SOURCE), "-o", str(binary)),
        capture_output=True, text=True)
    assert compile_result.returncode == 0, compile_result.stderr
    run = subprocess.run((str(binary),), capture_output=True, text=True)
    assert run.returncode == 0, run.stdout + run.stderr
    assert "ALL_GUARD_CHECKS_PASSED" in run.stdout
    assert run.stdout.count(": ok") == 6
