"""Run production sensor validation with deterministic callback interleavings."""
from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[2]


def test_fresh_callback_during_snapshot_is_not_a_future_timestamp(tmp_path):
    compiler = shutil.which('g++') or shutil.which('c++')
    if compiler is None:
        pytest.skip('C++ compiler unavailable')
    methods = (ROOT / 'native/md_wla/local_policy_methods.hpp').read_text()
    start = methods.index('    std::string LocalPolicySensorFailure() {')
    end = methods.index('    bool BufferLocalPolicyCommand(', start)
    validation = methods[start:end].replace('std::chrono::steady_clock::now()', 'clock.Now()')
    source = tmp_path / 'sensor-snapshot.cpp'
    source.write_text(r'''
#include <array>
#include <cassert>
#include <chrono>
#include <cmath>
#include <functional>
#include <iostream>
#include <limits>
#include <memory>
#include <string>
using TimePoint = std::chrono::steady_clock::time_point;
constexpr int G1_NUM_MOTOR = 2;
struct FakeClock {
  TimePoint current{std::chrono::seconds(1)};
  TimePoint Now() const { return current; }
};
struct Imu {
  std::array<float,4> rotation{1,0,0,0};
  std::array<float,3> angular_velocity{};
  const auto& quaternion() const { return rotation; }
  const auto& gyroscope() const { return angular_velocity; }
};
struct Motor {
  float position=0, velocity=0;
  float q() const { return position; }
  float dq() const { return velocity; }
};
struct State {
  Imu imu;
  std::array<Motor,2> motors{};
  const Imu& imu_state() const { return imu; }
  const auto& motor_state() const { return motors; }
};
template<class Value> struct Snapshot {
  std::shared_ptr<Value> data = std::make_shared<Value>();
  TimePoint timestamp{std::chrono::seconds(1)};
};
template<class Value> struct Buffer {
  Snapshot<Value> latest;
  std::function<void()> before_read;
  Snapshot<Value> GetDataWithTime() {
    if (before_read) before_read();
    return latest; // Immutable snapshot after the simulated callback.
  }
};
struct Controller {
  FakeClock clock;
  Buffer<State> low_state_buffer_;
  Buffer<Imu> imu_torso_buffer_;
''' + validation + r'''
};
int main() {
  // Simulate a perfectly healthy callback arriving between the clock read and
  // either snapshot read. Only 1 us passes; the 150 ms age bound is nowhere near.
  for (bool update_lowstate : {false,true}) {
    Controller controller;
    const auto callback = [&] {
      controller.clock.current += std::chrono::microseconds(1);
      if (update_lowstate) controller.low_state_buffer_.latest.timestamp = controller.clock.Now();
      else controller.imu_torso_buffer_.latest.timestamp = controller.clock.Now();
    };
    if (update_lowstate) controller.low_state_buffer_.before_read = callback;
    else controller.imu_torso_buffer_.before_read = callback;
    if (!controller.ValidateLocalPolicySensors()) {
      std::cerr << "healthy callback misclassified as invalid: "
                << (update_lowstate ? "lowstate" : "torso") << std::endl;
      return 1;
    }
  }
  // Waiting for the second snapshot must not hide aging of the first one.
  Controller delayed;
  delayed.imu_torso_buffer_.before_read = [&] {
    delayed.clock.current += std::chrono::milliseconds(150);
    delayed.imu_torso_buffer_.latest.timestamp = delayed.clock.Now();
  };
  assert(!delayed.ValidateLocalPolicySensors());
  assert(delayed.LocalPolicySensorFailure() == "local_policy_lowstate_stale");

  for (bool lowstate : {false,true}) {
    Controller stale;
    if (lowstate) stale.low_state_buffer_.latest.timestamp -= std::chrono::milliseconds(150);
    else stale.imu_torso_buffer_.latest.timestamp -= std::chrono::milliseconds(150);
    assert(!stale.ValidateLocalPolicySensors());
    assert(stale.LocalPolicySensorFailure() == (lowstate ? "local_policy_lowstate_stale" : "local_policy_torso_stale"));
    Controller future;
    if (lowstate) future.low_state_buffer_.latest.timestamp += std::chrono::microseconds(1);
    else future.imu_torso_buffer_.latest.timestamp += std::chrono::microseconds(1);
    assert(!future.ValidateLocalPolicySensors());
    assert(future.LocalPolicySensorFailure() == (lowstate ? "local_policy_lowstate_timestamp_future" : "local_policy_torso_timestamp_future"));
    Controller missing;
    if (lowstate) missing.low_state_buffer_.latest.data.reset();
    else missing.imu_torso_buffer_.latest.data.reset();
    assert(!missing.ValidateLocalPolicySensors());
    assert(missing.LocalPolicySensorFailure() == (lowstate ? "local_policy_lowstate_missing" : "local_policy_torso_missing"));
  }
  Controller boundary;
  boundary.clock.current += std::chrono::milliseconds(150) - std::chrono::nanoseconds(1);
  assert(boundary.ValidateLocalPolicySensors());
  Controller invalid;
  invalid.low_state_buffer_.latest.data->imu.rotation = {0,0,0,0};
  assert(!invalid.ValidateLocalPolicySensors());
  assert(invalid.LocalPolicySensorFailure() == "local_policy_quaternion_norm");
  invalid.low_state_buffer_.latest.data->imu.rotation = {1,0,0,0};
  invalid.low_state_buffer_.latest.data->motors[0].velocity = -36;
  assert(!invalid.ValidateLocalPolicySensors());
  assert(invalid.LocalPolicySensorFailure() == "local_policy_joint_speed");
  invalid.low_state_buffer_.latest.data->motors[0].velocity = 0;
  invalid.low_state_buffer_.latest.data->motors[0].position = std::numeric_limits<float>::quiet_NaN();
  assert(invalid.LocalPolicySensorFailure() == "local_policy_joint_nonfinite");
  invalid.low_state_buffer_.latest.data->motors[0].position = 0;
  invalid.low_state_buffer_.latest.data->imu.rotation[0] = std::numeric_limits<float>::quiet_NaN();
  assert(invalid.LocalPolicySensorFailure() == "local_policy_quaternion_nonfinite");
  invalid.low_state_buffer_.latest.data->imu.rotation[0] = 1;
  invalid.low_state_buffer_.latest.data->imu.angular_velocity[0] = std::numeric_limits<float>::infinity();
  assert(invalid.LocalPolicySensorFailure() == "local_policy_gyroscope_nonfinite");
}
''')
    binary = tmp_path / 'sensor-snapshot'
    build = subprocess.run([compiler, '-std=c++17', '-Wall', '-Wextra', '-Werror',
                            str(source), '-o', str(binary)], capture_output=True, text=True, timeout=30)
    assert build.returncode == 0, build.stderr
    result = subprocess.run([str(binary)], capture_output=True, text=True, timeout=5)
    assert result.returncode == 0, result.stdout + result.stderr
