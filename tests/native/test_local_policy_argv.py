"""Compile the actual generated native argument parser with no robot SDK."""
import importlib.util
import os
from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[2]


def load_module(name, path):
    specification = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(specification)
    specification.loader.exec_module(module)
    return module


def test_real_native_parser_accepts_launcher_argv_and_rejects_wrong_modes(tmp_path):
    compiler = shutil.which('g++')
    include = Path(os.environ.get('MD_WLA_JSON_INCLUDE', str(Path.home() / 'miniconda3/include')))
    if compiler is None or not (include / 'nlohmann/json.hpp').is_file():
        pytest.skip('C++ compiler and nlohmann header required')
    native = load_module('parser_native', ROOT / 'src/md_wla_deploy_kit/prepare_md_wla_native.py')
    local = load_module('parser_local', ROOT / 'src/md_wla_deploy_kit/prepare_local_policy.py')
    main = local.specialize(native.candidate_texts())['src/g1_deploy_onnx_ref.cpp']
    parser = '  std::string networkInterface = argv[1];' + main.split(
        '  std::string networkInterface = argv[1];', 1)[1].split(
        '  // Do not initialize DDS or robot resources', 1)[0]
    source = tmp_path / 'parser.cpp'
    source.write_text('#include "lease_guard.hpp"\n#include <iostream>\n#include <unistd.h>\n'
                      '#define HAS_ROS2 0\nint main(int argc, const char* argv[]) {\n'
                      'if (argc < 4) return 2;\n' + parser + '\nreturn 99;\n}\n')
    binary = tmp_path / 'parser'
    result = subprocess.run([compiler, '-std=c++17', '-I', str(include),
                             '-I', str(ROOT / 'native/md_wla'), str(source), '-o', str(binary)],
                            capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
    entry = load_module('parser_entry', ROOT / 'scripts/md_wla_local_stand.py')
    argv = entry.local_native_argv(None, tmp_path, entry.entry.DEFAULT_BODY_CONTROL_RUN_ID)
    argv[0] = str(binary)
    argv += ['--local-policy-validate-argv']
    run = subprocess.run(argv, capture_output=True, text=True, timeout=5)
    assert run.returncode == 0, run.stdout + run.stderr
    assert '"schema":"md_wla.local_policy_argv.v1"' in run.stdout
    for mode in ('zmq', 'keyboard', 'nonexistent'):
        invalid = list(argv)
        invalid[invalid.index('--input-type') + 1] = mode
        rejected = subprocess.run(invalid, capture_output=True, text=True, timeout=5)
        assert rejected.returncode != 0
    missing_encoder = list(argv)
    index = missing_encoder.index('--encoder-file')
    del missing_encoder[index:index + 2]
    assert subprocess.run(missing_encoder, capture_output=True, timeout=5).returncode != 0
    with_planner = argv + ['--planner-file', 'unexpected.onnx']
    assert subprocess.run(with_planner, capture_output=True, timeout=5).returncode != 0
