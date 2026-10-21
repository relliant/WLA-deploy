"""Run the generated control wrapper against in-memory IO and real authority."""
import importlib.util
from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[2]


def test_observations_survive_motion_fault_without_rearming(tmp_path):
    compiler = shutil.which('g++') or shutil.which('c++')
    if compiler is None:
        pytest.skip('C++ compiler unavailable')
    specification = importlib.util.spec_from_file_location(
        'lifecycle_prepare', ROOT / 'src/md_wla_deploy_kit/prepare_md_wla_native.py')
    preparation = importlib.util.module_from_spec(specification)
    specification.loader.exec_module(preparation)
    controller = preparation.candidate_texts()['src/g1_deploy_onnx_ref.cpp']
    wrapper = 'void Control() {' + controller.split('void Control() {', 1)[1].split('void ControlImpl()', 1)[0]
    source = tmp_path / 'motion-lifecycle.cpp'
    source.write_text(r'''
#include "local_authority.hpp"
#include <cassert>
#include <iostream>
#include <mutex>
#include <string>
namespace sonic {
namespace signal_stop { bool stopped = false; bool IsStopRequested() { return stopped; } }
namespace body_control { enum class State { kFault }; }
}
struct ModelGuard {
  std::string fault;
  bool sender_stop = false;
  std::string FaultReason() { return fault; }
  bool SenderStopRequested() { return sender_stop; }
};
struct Controller {
  ModelGuard model;
  ModelGuard* wla_guard_ = &model;
  md_wla::LocalAuthority local;
  md_wla::LocalAuthority* wla_local_ = &local;
  std::mutex wla_control_mutex_;
  bool wla_model_fault_reported_ = false, wla_motion_fault_reported_ = false;
  bool body_control_estop_latched_ = false;
  std::string body_control_fault_latched_;
  int observations = 0, control_ticks = 0, damping_writes = 0, fault_heartbeats = 0;
  void PublishWlaBodyObservation() { ++observations; }
  void CreateDampingCommand() {}
  void WriteLowCommandOnce(bool damping) { assert(damping); ++damping_writes; }
  void ControlImpl() { ++control_ticks; }
  void StopForBodyControlFault(const std::string& reason) { local.Fault(reason); }
  void PublishBodyControlStatus(sonic::body_control::State, bool fault, const std::string&) {
    assert(fault); ++fault_heartbeats;
  }
''' + wrapper + r'''
};
int main() {
  Controller standing;
  assert(standing.local.AuthorizeStanding([] { return true; }));
  standing.model.fault = "md_wla_transport_timeout";
  for (int tick = 0; tick < 10; ++tick) standing.Control();
  assert(standing.observations == 10 && standing.control_ticks == 10);
  assert(standing.damping_writes == 0 && standing.fault_heartbeats == 0);
  standing.model.sender_stop = true;
  for (int tick = 0; tick < 10; ++tick) standing.Control();
  assert(standing.observations == 20 && standing.control_ticks == 10);
  assert(standing.damping_writes == 1 && standing.fault_heartbeats == 10);
  assert(standing.local.FaultReason() == "md_wla_sender_stop");
  standing.model.fault.clear(); standing.model.sender_stop = false;
  standing.Control();
  assert(standing.control_ticks == 10 && standing.observations == 21);

  Controller model;
  assert(model.local.AuthorizeStanding([] { return true; }));
  assert(model.local.Handover([] { return true; }));
  model.model.fault = "md_wla_clock_mapping_expired";
  for (int tick = 0; tick < 10; ++tick) model.Control();
  assert(model.observations == 10 && model.control_ticks == 0);
  assert(model.damping_writes == 1 && model.fault_heartbeats == 10);
  model.model.fault.clear();
  model.Control();
  assert(model.control_ticks == 0 && model.damping_writes == 1);
  assert(!model.local.AuthorizeStanding([] { return true; }));
}
''')
    binary = tmp_path / 'motion-lifecycle'
    build = subprocess.run(
        [compiler, '-std=c++17', '-Wall', '-Wextra', '-Werror',
         '-I', str(ROOT / 'native/md_wla'), str(source), '-o', str(binary)],
        capture_output=True, text=True, timeout=30,
    )
    assert build.returncode == 0, build.stderr
    result = subprocess.run([str(binary)], capture_output=True, text=True, timeout=5)
    assert result.returncode == 0, result.stdout + result.stderr
