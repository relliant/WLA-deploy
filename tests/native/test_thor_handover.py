"""Offline real-guard handover and exact generated token-source wiring."""
import importlib.util
import os
from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[2]


def load_generator(name):
    specification = importlib.util.spec_from_file_location(
        name, ROOT / 'src/md_wla_deploy_kit' / (name + '.py'))
    module = importlib.util.module_from_spec(specification)
    specification.loader.exec_module(module)
    return module


def generate_thor_controller():
    texts = load_generator('prepare_md_wla_native').candidate_texts()
    local = load_generator('prepare_local_policy').specialize(texts)
    return load_generator('prepare_thor_policy').specialize(local)['src/g1_deploy_onnx_ref.cpp']


def test_explicit_handover_with_real_guard(tmp_path):
    compiler = shutil.which('g++') or shutil.which('c++')
    paths = [Path(os.environ.get('MD_WLA_JSON_INCLUDE', '/usr/include')),
             Path.home() / 'miniconda3/include', Path('/usr/local/include')]
    include = next((path for path in paths if (path / 'nlohmann/json.hpp').is_file()), None)
    if compiler is None or include is None:
        pytest.skip('C++ compiler and nlohmann header required')
    binary = tmp_path / 'thor-handover'
    build = subprocess.run([compiler, '-std=c++17', '-Wall', '-Wextra', '-Werror',
                            '-I', str(include), '-I', str(ROOT / 'native/md_wla'),
                            str(Path(__file__).with_name('thor_handover_check.cpp')), '-o', str(binary)],
                           capture_output=True, text=True, timeout=60)
    assert build.returncode == 0, build.stderr
    result = subprocess.run([str(binary)], capture_output=True, text=True, timeout=5)
    assert result.returncode == 0, result.stdout + result.stderr
    assert 'THOR_HANDOVER_CHECKS_PASSED' in result.stdout


def test_thor_keeps_local_startup_and_never_restamps_model_output():
    main = generate_thor_controller()
    assert 'inputType == "thor_standing"' in main
    assert '"thor_handover_revision":18' in main
    assert '"hand_actuation_enabled":false' in main
    assert 'make_unique<md_wla::ThorPolicyInput>' in main
    assert 'if (!motor_startup_.Started())' in main
    assert 'is_using_encoder_ = !thor_policy_active_' in main
    tick = main.split('void RunLocalStandingTick()', 1)[1].split('void ReportWlaStandProgress', 1)[0]
    assert tick.index('thor_tick_row = wla_guard_->Acquire()') < tick.index('policy_engine_->Infer()')
    assert 'BufferThorPolicyCommand(command, thor_tick_row)' in tick
    buffer = main.split('bool BufferThorPolicyCommand(', 1)[1].split('void ReportThorReception()', 1)[0]
    assert 'Acquire()' not in buffer
    assert 'command.wla_row = row;' in buffer
    assert 'command.wla_precontrol = false;' in buffer
    assert 'command.wla_model_ready = false;' in buffer
    assert 'PublishIfApplicable(row' in buffer
    assert 'kTransport = 500000000' in (ROOT / 'native/md_wla/lease_guard.hpp').read_text()
