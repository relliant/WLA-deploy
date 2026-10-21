"""Hardware-free local standing/model authorization separation checks."""
import importlib.util
import os
from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[2]


def test_local_authority_and_real_model_guard(tmp_path):
    compiler = shutil.which('g++') or shutil.which('c++')
    candidates = [Path(os.environ.get('MD_WLA_JSON_INCLUDE', '/usr/include')),
                  Path('/usr/local/include'), Path.home() / 'miniconda3/include']
    include = next((path for path in candidates if (path / 'nlohmann/json.hpp').is_file()), None)
    if compiler is None or include is None:
        pytest.skip('C++ compiler and nlohmann header required')
    binary = tmp_path / 'local-authority'
    build = subprocess.run(
        [compiler, '-std=c++17', '-Wall', '-Wextra', '-Werror',
         '-I', str(include), '-I', str(ROOT / 'native/md_wla'),
         str(Path(__file__).with_name('local_authority_check.cpp')), '-o', str(binary)],
        capture_output=True, text=True, timeout=60,
    )
    assert build.returncode == 0, build.stderr
    result = subprocess.run([str(binary)], capture_output=True, text=True, timeout=5)
    assert result.returncode == 0, result.stdout + result.stderr
    assert 'LOCAL_AUTHORITY_CHECKS_PASSED' in result.stdout


def test_generated_service_survives_motion_fault_without_model_rearm():
    preparation_path = ROOT / 'src/md_wla_deploy_kit/prepare_md_wla_native.py'
    specification = importlib.util.spec_from_file_location('local_prepare', preparation_path)
    preparation = importlib.util.module_from_spec(specification)
    specification.loader.exec_module(preparation)
    texts = preparation.candidate_texts()
    controller = texts['src/g1_deploy_onnx_ref.cpp']
    control = controller.split('void Control() {', 1)[1].split('void ControlImpl()', 1)[0]
    assert control.index('PublishWlaBodyObservation();') < control.index('wla_local_->FaultReason()')
    assert 'WriteLowCommandOnce(true)' in control
    assert 'wla_motion_fault_reported_' in control
    assert 'operator_state.stop = true' not in control
    lifetime = controller.split('bool StopRequested()', 1)[1].split('void RequestProcessStop()', 1)[0]
    assert 'wla_exit_requested_.load()' in lifetime
    assert 'FaultReason' not in lifetime
    endpoint = texts['include/input_interface/zmq_endpoint_interface.hpp']
    assert 'wla_local_(std::move(wla_local))' in endpoint
    assert 'if (wla_local_) wla_local_->Fault("md_wla_operator_stop_or_source_change")' in endpoint
    assert 'wla_guard_, wla_handover_, true, wla_local_' in controller
