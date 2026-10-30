from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[2]


def test_gain_parser_and_applier(tmp_path):
    """The v1.1 hardware tuning is parsed and applied without a robot."""
    binary = tmp_path / "gain-scaling-check"
    subprocess.run(["g++", "-std=c++17", "-Wall", "-Wextra", "-Werror",
                    "-I", str(ROOT / "native/md_wla"),
                    str(Path(__file__).with_name("gain_scaling_check.cpp")), "-o", str(binary)],
                   check=True, capture_output=True, text=True, timeout=120)
    result = subprocess.run([str(binary)], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "GAIN_SCALING_CHECK_PASSED" in result.stdout
