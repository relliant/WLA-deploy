"""Compile the generated pause hook and real arm hold without hardware."""
import importlib.util
from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[2]


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / 'src/md_wla_deploy_kit' / (name + '.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_pause_captures_arms_once_and_leaves_legs_closed_loop(tmp_path):
    compiler = shutil.which('g++')
    if compiler is None:
        pytest.skip('C++ compiler unavailable')
    profile = load('prepare_native_v4')
    main = profile.specialize(load('prepare_md_wla_native').base_texts())[profile.MAIN]
    hook = 'bool UpdateNativeV4ArmPause() {' + main.split('bool UpdateNativeV4ArmPause() {', 1)[1].split(
        '    // Resolve the transition', 1)[0]
    source = tmp_path / 'arm-pause.cpp'
    source.write_text(r'''
#include "arm_pause.hpp"
#include "source_handover.hpp"
#include <cassert>
#include <memory>
#include <mutex>
#include <string>
constexpr int G1_NUM_MOTOR = 29;
struct Input { virtual ~Input() = default; };
struct ZMQEndpointInterface : Input {
  bool paused = false, token = false;
  bool TokenOperatorPaused() const { return paused; }
  bool TokenIntakeAllowed() const { return token && !paused; }
};
struct Motor { float position = 0; float q() const { return position; } };
struct LowState {
  std::array<Motor, 29> motors{};
  const auto& motor_state() const { return motors; }
};
struct Buffer {
  std::shared_ptr<LowState> value = std::make_shared<LowState>();
  struct Sample { std::shared_ptr<LowState> data; };
  Sample GetDataWithTime() const { return {value}; }
};
struct Motion {
  std::array<double, 29> positions{};
  double* JointPositions(int) { return positions.data(); }
};
struct Controller {
  std::unique_ptr<Input> input_interface_ = std::make_unique<ZMQEndpointInterface>();
  std::shared_ptr<Motion> native_v4_stationary_reference_ = std::make_shared<Motion>();
  std::mutex current_motion_mutex_;
  Buffer low_state_buffer_;
  md_wla::ArmPause native_v4_arm_pause_;
  md_wla::SourceHandover<29> native_v4_base_handover_;
  std::array<int, 29> isaaclab_to_mujoco{};
  std::array<double, 29> default_angles{};
  bool fresh = true;
  std::string fault;
  bool NativeV4LowStateFresh() const { return fresh; }
  void StopForBodyControlFault(const std::string& value) { fault = value; }
''' + hook + r'''
};
int main() {
  Controller c;
  auto& endpoint = *static_cast<ZMQEndpointInterface*>(c.input_interface_.get());
  for (int j = 0; j < 29; ++j) {
    c.isaaclab_to_mujoco[j] = (j + 7) % 29;
    c.default_angles[j] = j / 100.0;
    c.native_v4_stationary_reference_->positions[c.isaaclab_to_mujoco[j]] = c.default_angles[j];
    c.low_state_buffer_.value->motors[j].position = j / 10.0F;
  }
  endpoint.paused = true;
  assert(c.UpdateNativeV4ArmPause());
  assert(c.native_v4_arm_pause_.Active());
  const auto first = c.native_v4_arm_pause_.Measured();
  for (int j = 0; j < 29; ++j) {
    const auto ref = c.native_v4_stationary_reference_->positions[c.isaaclab_to_mujoco[j]];
    assert(ref == (j < 15 ? c.default_angles[j] : first[j]));
    c.low_state_buffer_.value->motors[j].position += 1.0F;
  }
  assert(c.UpdateNativeV4ArmPause());
  assert(c.native_v4_arm_pause_.Measured() == first);
  md_wla::ArmPause::Pose target{};
  target.fill(7.0F);
  auto held = c.native_v4_arm_pause_.Apply(target);
  for (int j = 0; j < 29; ++j) assert(held[j] == (j < 15 ? 7.0F : first[j]));
  endpoint.paused = false;
  assert(c.UpdateNativeV4ArmPause());
  assert(c.native_v4_arm_pause_.Active()); // Resume waits for a fresh token.
  endpoint.token = true;
  assert(c.UpdateNativeV4ArmPause());
  assert(!c.native_v4_arm_pause_.Active());
  assert(c.native_v4_arm_pause_.Apply(target) == target);
  for (int j = 0; j < 29; ++j)
    assert(c.native_v4_stationary_reference_->positions[c.isaaclab_to_mujoco[j]] == c.default_angles[j]);
  endpoint.paused = true;
  c.fresh = false;
  assert(!c.UpdateNativeV4ArmPause());
  assert(c.fault == "pause_pose_unavailable" && !c.native_v4_arm_pause_.Active());
}
''')
    binary = tmp_path / 'arm-pause'
    build = subprocess.run([compiler, '-std=c++17', '-Wall', '-Wextra', '-Werror', '-pthread',
                            '-I', str(ROOT / 'native/md_wla'), str(source), '-o', str(binary)],
                           capture_output=True, text=True, timeout=60)
    assert build.returncode == 0, build.stderr
    run = subprocess.run([str(binary)], capture_output=True, text=True, timeout=15)
    assert run.returncode == 0, run.stderr
