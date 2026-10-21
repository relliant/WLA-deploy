"""Compile the real standing/blend helper and verify generated native wiring.

No controller, DDS, USB, CUDA, sockets or service operations are performed.
"""
import importlib.util
import os
from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[2]


def test_standing_transition_and_guard(tmp_path):
    compiler = shutil.which('g++') or shutil.which('c++')
    if compiler is None:
        pytest.skip('C++ compiler unavailable')
    binary = tmp_path / 'standing-check'
    candidates = [Path(os.environ.get('MD_WLA_JSON_INCLUDE', '/usr/include')), Path('/usr/local/include')]
    include = next((p for p in candidates if (p / 'nlohmann/json.hpp').is_file()), None)
    extra = ['-DMD_WLA_TEST_GUARD', '-I', str(include)] if include else []
    result = subprocess.run([
        compiler, '-std=c++17', '-O0', '-Wall', '-Werror',
        '-I', str(ROOT / 'native/md_wla'), *extra,
        str(Path(__file__).with_name('standing_transition_check.cpp')),
        '-o', str(binary),
    ], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    run = subprocess.run([str(binary)], capture_output=True, text=True)
    assert run.returncode == 0, run.stdout + run.stderr
    assert 'ALL_STANDING_CHECKS_PASSED' in run.stdout
    assert run.stdout.count(': ok') == (6 if include else 5)


def generated():
    path = ROOT / 'src/md_wla_deploy_kit/prepare_md_wla_native.py'
    spec = importlib.util.spec_from_file_location('standing_native_prepare', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.candidate_texts()


def test_generated_wait_renews_only_local_standing_commands():
    texts = generated()
    main = texts['src/g1_deploy_onnx_ref.cpp']
    wait = main.split('case ProgramState::WAIT_FOR_CONTROL: {', 1)[1].split('case ProgramState::CONTROL:', 1)[0]
    assert wait.index('if (wla_guard_ && !InitControl())') < wait.index('wla_standing_.BeginHandover')
    assert 'held->wla_precontrol' in wait
    init = main.split('bool InitControl() {', 1)[1].split('bool CheckSafety()', 1)[0]
    assert 'motor_command_tmp.wla_precontrol = true' in init
    assert 'wla_standing_.Prepare' in init
    assert 'PublishIfAuthorized(md_wla::LocalAuthority::Mode::Standing' in init
    assert 'wla_guard_->Acquire()' not in init
    assert 'wla_row =' not in init
    assert 'wla_created_ns = md_wla::NowNs()' in init
    assert 'if (step.ready && program_state_' in init
    assert 'program_state_ == ProgramState::INIT || step.ready' in init
    assert 'default standing pose reached' not in main


def test_enable_attests_only_a_written_completed_model_blend():
    main = generated()['src/g1_deploy_onnx_ref.cpp']
    assert 'const auto applied_ns = wla_model_written_ns_.load();' in main
    assert 'if (mc->wla_model_ready) wla_model_written_ns_.store(written_ns)' in main
    assert 'motor_command_tmp.wla_model_ready = wla_standing_.BlendComplete();' in main
    writer = main.split('void WriteLowCommandOnce(', 1)[1].split('void Stop()', 1)[0]
    assert 'PublishIfApplicable(mc->wla_row, publish)' in writer
    assert 'if (mc->wla_precontrol) wla_guard_->PublishLocalUnlessStopped(publish)' in writer
    assert writer.index('PublishIfAuthorized(expected') < writer.index('lowcmd_publisher_->Write(dds_low_command)')
    assert writer.index('lowcmd_publisher_->Write(dds_low_command)') < writer.index('wla_stand_written_ns_.store')
    assert 'motor_command_tmp.dq_target.fill(0.0F)' in main
