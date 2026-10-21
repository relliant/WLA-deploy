"""Offline r14 startup sequencing: real C++ helper, optional real guard, generated wiring."""
import importlib.util
import os
from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[2]


def test_native_startup_sequence(tmp_path):
    compiler = shutil.which('g++') or shutil.which('c++')
    if not compiler:
        pytest.skip('C++ compiler unavailable')
    candidates = [Path(os.environ.get('MD_WLA_JSON_INCLUDE', '/usr/include')), Path('/usr/local/include')]
    include = next((p for p in candidates if (p / 'nlohmann/json.hpp').is_file()), None)
    extra = ['-DMD_WLA_TEST_GUARD', '-I', str(include)] if include else []
    binary = tmp_path / 'startup-check'
    build = subprocess.run([compiler, '-std=c++17', '-O0', '-Wall', '-Wextra', '-Werror',
                            '-I', str(ROOT / 'native/md_wla'), *extra,
                            str(Path(__file__).with_name('startup_sequence_check.cpp')),
                            '-o', str(binary)], capture_output=True, text=True, timeout=60)
    assert build.returncode == 0, build.stderr
    run = subprocess.run([str(binary)], capture_output=True, text=True, timeout=10)
    assert run.returncode == 0, run.stdout + run.stderr
    assert 'ALL_STARTUP_CHECKS_PASSED' in run.stdout
    assert run.stdout.count(': ok') == (8 if include else 7)


def generated():
    path = ROOT / 'src/md_wla_deploy_kit/prepare_md_wla_native.py'
    spec = importlib.util.spec_from_file_location('startup_native_prepare', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.candidate_texts()['src/g1_deploy_onnx_ref.cpp']


def test_startup_waits_do_not_fault_or_repeat_legacy_release():
    main = generated()
    startup = main.split('void StartWlaMotion() {', 1)[1].split('bool ReleaseMotionServiceForStartup', 1)[0]
    assert 'wla_startup_sequence_.Step(' in startup
    assert 'Result::Failed' in startup
    assert 'ReleaseMotionServiceForStartup(false)' not in startup
    assert 'md_wla_startup_permission_or_release_failed' not in main
    assert 'md_wla_startup_authorization_lost' not in main
    assert 'WlaStartupPermitted(' not in main
    assert 'startup_phase=' in main and 'startup_wait=' in main
    assert 'rpc=CheckMode phase=' in main and 'rpc=ReleaseMode code=' in main
    assert 'failed_from=' in main and 'rpc_returned=' in main and 'rpc_code=' in main
    assert '"startup_sequence_revision":16' in main
    assert 'wla_startup_sequence_{false}' in main
    assert '"startup_row_gap_wait_supported":true' in main
    assert '"startup_rpc_phase_once":true' in main


def test_rpc_calls_are_outside_locks_and_final_authorization_remains_guarded():
    main = generated()
    query = main.split('md_wla::StartupSequence::Mode QueryWlaStartupMode()', 1)[1].split('int ReleaseWlaStartupMode()', 1)[0]
    release = main.split('int ReleaseWlaStartupMode()', 1)[1].split('bool AuthorizeWlaStartup()', 1)[0]
    assert 'lock_guard' not in query + release
    commit = main.split('bool AuthorizeWlaStartup()', 1)[1].split('void ReportWlaWait()', 1)[0]
    assert commit.index('lock(wla_control_mutex_)') < commit.index('wla_local_->AuthorizeStanding')
    assert commit.index('PublishLocalUnlessStopped') < commit.index('motor_startup_.Authorize(true)')
    assert 'Acquire()' not in commit
    assert 'NormalWorkAllowed(operator_state.stop)' in commit
    assert 'operator_state.start && WlaLowStateFresh()' in commit
    assert 'startup_sequence.hpp' in main
    assert 'wla_startup_sequence_' in main
