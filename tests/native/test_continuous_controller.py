import os
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[2]


def test_real_guard_and_source_switches(tmp_path):
    include = next(p for p in [Path(os.environ.get('MD_WLA_JSON_INCLUDE', '/usr/include')),
                               Path.home() / 'miniconda3/include']
                   if (p / 'nlohmann/json.hpp').is_file())
    binary = tmp_path / 'continuous'
    subprocess.run(['g++', '-std=c++17', '-Wall', '-Wextra', '-Werror', '-I', str(include),
                    '-I', str(ROOT / 'assets/agx-sonic-source-20261012-r1/sonic-controller/src/g1/g1_deploy_onnx_ref/include'),
                    '-I', str(ROOT / 'native/md_wla'),
                    str(Path(__file__).with_name('continuous_controller_check.cpp')), '-o', str(binary)],
                   check=True, capture_output=True, text=True, timeout=60)
    subprocess.run([str(binary)], check=True, capture_output=True, text=True, timeout=10)
