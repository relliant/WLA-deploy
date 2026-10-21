"""Local-only policy wiring and real stationary-reference mapping checks."""
import importlib.util
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]


def load_module(name):
    path = ROOT / 'src/md_wla_deploy_kit' / (name + '.py')
    specification = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(specification)
    specification.loader.exec_module(module)
    return module


def test_local_policy_candidate_is_explicitly_local_only(tmp_path):
    preparation = load_module('prepare_md_wla_native')
    local = load_module('prepare_local_policy')
    main = local.specialize(preparation.candidate_texts())['src/g1_deploy_onnx_ref.cpp']
    control = main.split('void Control() {', 1)[1].split('void ControlImpl()', 1)[0]
    assert 'RunLocalStandingTick();' in control
    assert control.index('if (!motor_startup_.Started())') < control.index('RunLocalStandingTick();')
    assert 'inputType != "local_standing"' in main
    assert 'input_type != "local_standing"' in main
    assert 'make_unique<md_wla::LocalPolicyInput>(wla_local_)' in main
    assert 'local_policy_written_command_.SetData(*mc)' in main
    writer = main.split('void WriteLowCommandOnce(', 1)[1].split('void Stop()', 1)[0]
    assert 'const auto sensor_failure = LocalPolicySensorFailure();' in writer
    assert 'if (!sensor_failure.empty()) return sensor_failure;' in writer
    assert 'md_wla_writer_lowstate_stale' not in writer
    assert 'boundary_failure = validate();' in writer
    assert '"local_sensor_snapshot_revision":1' in main
    tick = main.split('void RunLocalStandingTick() {', 1)[1].split('void ReportWlaStandProgress', 1)[0]
    assert tick.index('GatherRobotStateToLogger()') < tick.index('GatherObservations()')
    assert tick.index('GatherObservations()') < tick.index('policy_engine_->Infer()')
    assert 'Acquire()' not in tick and 'CreatePolicyCommand()' not in tick
    assert 'step.ready' not in tick
    assert 'progress.ramp_elapsed_ns >= md_wla::kStandRampNs' in tick
    assert 'current_frame_ = 0; operator_state.play = false; is_using_encoder_ = true;' in tick
    assert 'local_policy_history_gap' in tick
    assert 'sonic::body_control::State::kEnabled' not in tick
    output = tmp_path / 'md_wla-native-local-test'
    result = subprocess.run([sys.executable, str(ROOT / 'src/md_wla_deploy_kit/prepare_md_wla_native.py'),
                             '--local-policy-only', '--output', str(output)],
                            capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stdout + result.stderr


def test_reference_mapping_and_ramp_progress_without_fake_convergence(tmp_path):
    compiler = shutil.which('g++') or shutil.which('c++')
    if compiler is None:
        pytest.skip('C++ compiler required')
    source = tmp_path / 'reference.cpp'
    source.write_text(r'''
#include "stationary_reference.hpp"
#include "standing_transition.hpp"
#include <cassert>
#include <limits>
int main() {
  const std::array<double, 3> hardware{0.2, -0.4, 0.6};
  const auto mapped = md_wla::MakeStationaryJointReference(hardware, std::array<int,3>{2,0,1});
  assert((mapped == std::array<double,3>{0.6,0.2,-0.4}));
  for (const auto invalid : {std::array<int,3>{0,0,2}, std::array<int,3>{0,1,3}}) {
    bool rejected = false;
    try { md_wla::MakeStationaryJointReference(hardware, invalid); }
    catch (const std::invalid_argument&) { rejected = true; }
    assert(rejected);
  }
  md_wla::StandingTransition<3> transition;
  for (std::int64_t now = 1000000000; now <= 4100000000; now += 20000000) {
    const auto step = transition.Prepare(now, {0.F,0.F,0.F}, {0.F,0.F,0.F},
        {0.2F,-0.4F,0.6F}, now == 1000000000 ? 0 : now-1000000);
    assert(!step.ready); // A fixed-PD plant that cannot converge is not claimed balanced.
  }
  assert(transition.Inspect(4100000000).ramp_elapsed_ns == md_wla::kStandRampNs);
}
''')
    binary = tmp_path / 'reference'
    build = subprocess.run([compiler, '-std=c++17', '-Wall', '-Wextra', '-Werror',
                            '-I', str(ROOT / 'native/md_wla'), str(source), '-o', str(binary)],
                           capture_output=True, text=True, timeout=30)
    assert build.returncode == 0, build.stderr
    run = subprocess.run([str(binary)], capture_output=True, text=True, timeout=5)
    assert run.returncode == 0, run.stderr
