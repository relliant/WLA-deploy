"""Compile production telemetry and generated native-v4 taps without robot IO."""
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[2]
KIT = ROOT / 'src/md_wla_deploy_kit'


def load_generator(name):
    specification = importlib.util.spec_from_file_location(name, KIT / f'{name}.py')
    module = importlib.util.module_from_spec(specification)
    specification.loader.exec_module(module)
    return module


def test_generated_native_v4_targets_are_measured_decoded_and_dds_distinct(tmp_path):
    compiler = shutil.which('g++') or shutil.which('c++')
    if compiler is None:
        pytest.skip('C++ compiler unavailable')
    json_include = next((candidate for candidate in (
        Path(os.environ.get('MD_WLA_JSON_INCLUDE', '/usr/include')),
        Path.home() / 'miniconda3/include',
    ) if (candidate / 'nlohmann/json.hpp').is_file()), None)
    if json_include is None:
        pytest.skip('nlohmann/json.hpp unavailable')
    preparation = load_generator('prepare_md_wla_native')
    profile = load_generator('prepare_native_v4')
    texts = profile.specialize(preparation.base_texts())
    controller = texts[profile.MAIN]
    parameters = texts['include/robot_parameters.hpp']
    command_struct = 'struct MotorCommand {' + parameters.split(
        'struct MotorCommand {', 1)[1].split('\n};', 1)[0] + '\n};'
    writer = 'void WriteLowCommandOnce(' + controller.split(
        'void WriteLowCommandOnce(', 1)[1].split('    /// Gracefully stop', 1)[0]
    policy = controller.split('bool CreatePolicyCommand() {', 1)[1]
    mapping_and_tap = policy.split(
        "      // Access actions from control policy's internal buffer (already populated by Infer)\n",
        1,
    )[1]
    mapping_and_tap = mapping_and_tap.split('      if(pico_session_init_on_arm_', 1)[0]
    final_blend = policy.split(
        '      motor_command_tmp.q_target=pose_resume_handover_.Apply', 1)[1]
    final_blend = '      motor_command_tmp.q_target=pose_resume_handover_.Apply' + final_blend
    final_blend = final_blend.split('      return true;', 1)[0]
    publish_observation = 'void PublishNativeV4Observation() {' + controller.split(
        'void PublishNativeV4Observation() {', 1)[1].split(
            '    // Hands follow a fresh successful DDS write', 1)[0]
    source = tmp_path / 'body-targets.cpp'
    source.write_text(r'''
#include "body_target_telemetry.hpp"
#include "motor_gain_scaling.hpp"
#include "arm_pause.hpp"
#include "source_handover.hpp"
#include <atomic>
#include <cassert>
#include <chrono>
#include <cstdlib>
#include <iostream>
#include <limits>
#include <new>
#include <optional>
#include <thread>

thread_local bool track_allocations = false;
std::atomic<int> writer_allocations{0};
void* operator new(std::size_t size) {
  if (track_allocations) ++writer_allocations;
  if (void* allocation = std::malloc(size)) return allocation;
  throw std::bad_alloc();
}
void operator delete(void* allocation) noexcept { std::free(allocation); }
void operator delete(void* allocation, std::size_t) noexcept { std::free(allocation); }

constexpr int G1_NUM_MOTOR = 29;
''' + command_struct + r'''
struct Motor {
  float position = 0, velocity = 0, torque = 0, proportional = 0, derivative = 0;
  std::uint8_t enabled = 0;
  auto& q() { return position; }
  float q() const { return position; }
  auto& dq() { return velocity; }
  float dq() const { return velocity; }
  auto& tau() { return torque; }
  auto& kp() { return proportional; }
  auto& kd() { return derivative; }
  auto& mode() { return enabled; }
};
struct LowCmd_ {
  std::array<Motor, 29> motors{};
  std::uint8_t mode = 0, machine = 0;
  std::uint32_t checksum = 0;
  auto& motor_cmd() { return motors; }
  const auto& motor_cmd() const { return motors; }
  auto& mode_pr() { return mode; }
  auto& mode_machine() { return machine; }
  auto& crc() { return checksum; }
};
struct ImuState {
  std::array<double, 4> quaternion_{{1.0, 0.0, 0.0, 0.0}};
  const auto& quaternion() const { return quaternion_; }
};
struct LowState {
  std::array<Motor, 29> motors{};
  ImuState imu{};
  const auto& motor_state() const { return motors; }
  const auto& imu_state() const { return imu; }
};
std::uint32_t Crc32Core(std::uint32_t*, std::size_t) { return 123; }
namespace sonic { namespace signal_stop {
bool stopped = false;
bool IsStopRequested() { return stopped; }
} }
template<class Value> struct Buffer {
  std::shared_ptr<const Value> data;
  std::chrono::steady_clock::time_point timestamp = std::chrono::steady_clock::now();
  struct Snapshot {
    std::shared_ptr<const Value> data;
    std::chrono::steady_clock::time_point timestamp;
  };
  Snapshot GetDataWithTime() const { return {data, timestamp}; }
  void SetData(const Value& value) { data = std::make_shared<const Value>(value); }
};
// File-scope gain factors, mirroring the generated controller. Empty means the
// built-in gains, which is what every assertion above this point expects.
static md_wla::MotorGainScales native_v4_kp_scale{};
static md_wla::MotorGainScales native_v4_kd_scale{};

struct Output { virtual ~Output() = default; };
struct ZMQOutputHandler : Output {
  bool fail = false;
  int attempts = 0;
  nlohmann::json packet;
  bool publish_wla_observation(const nlohmann::json& value) {
    ++attempts;
    if (fail) throw std::runtime_error("simulated socket failure");
    packet = value;
    return true;
  }
};
struct Publisher {
  bool accepted = true;
  int attempts = 0;
  LowCmd_ last;
  bool Write(const LowCmd_& command) { ++attempts; last = command; return accepted; }
};
struct Startup { bool started = true; bool Started() const { return started; } };
struct Hands { int attempts = 0; void writeOnce() { ++attempts; } };
struct Blend {
  float offset = 0;
  std::array<float, 29> Apply(std::array<float, 29> target, double) {
    for (auto& position : target) position += offset;
    return target;
  }
  bool Active() const { return false; }
};
struct Policy {
  std::array<float, 29> actions{};
  auto& GetActionBuffer() { return actions; }
};
struct FaultInjectingTelemetry : md_wla::BodyTargetTelemetry {
  bool fail_sample = false;
  nlohmann::json Sample(const md_wla::BodyTargetSample& decoded, std::int64_t now_ns) {
    if (fail_sample) throw std::runtime_error("simulated optional serialization failure");
    return md_wla::BodyTargetTelemetry::Sample(decoded, now_ns);
  }
};
struct Controller {
  Startup motor_startup_;
  int mode_pr_ = 0;
  std::uint8_t mode_machine_ = 7;
  Buffer<MotorCommand> motor_command_buffer_;
  Buffer<LowState> low_state_buffer_;
  std::string body_control_run_id_ = std::string(32, 'a');
  std::string body_controller_boot_id_ = "boot";
  md_wla::BodyObservation native_v4_body_observation_;
  std::vector<std::unique_ptr<Output>> output_interfaces_;
  Publisher publisher;
  Publisher* lowcmd_publisher_ = &publisher;
  bool dex3_hands_enabled_ = true;
  Hands dex3_hands_;
  std::atomic<std::int64_t> native_v4_write_ns_{0};
  std::atomic<bool> native_v4_write_from_token_{false};
  bool is_using_encoder_ = false;
  FaultInjectingTelemetry native_v4_body_targets_;
  md_wla::BodyTargetSample native_v4_decoded_target_;
  std::uint64_t native_v4_inference_index_ = 0;
  std::int64_t clock_ns = 100;
  std::int64_t NativeV4SteadyNs() const { return clock_ns; }
  Policy policy;
  Policy* policy_engine_ = &policy;
  std::array<int, 29> isaaclab_to_mujoco{};
  std::array<double, 29> g1_action_scale{}, default_angles{}, last_action{}, kps{}, kds{};
  Blend pose_resume_handover_{0.5f};
  std::optional<Blend> native_v4_blend_ = Blend{1.25f};
  md_wla::SourceHandover<29> native_v4_base_handover_;
  md_wla::ArmPause native_v4_arm_pause_;
  bool NativeV4OperatorPaused() const { return native_v4_arm_pause_.Active(); }
  void StopForBodyControlFault(const char*) {}
  bool PrepareNativeV4SourceTransition(md_wla::BodyTargetSource, const std::array<float, 29>&) {
    return true;
  }
  double control_dt_ = 0.02;
  bool MapPolicy(md_wla::BodyTargetSource native_v4_inference_source) {
    is_using_encoder_ = native_v4_inference_source == md_wla::BodyTargetSource::kLocalReference;
    // The following mapping/tap and final blend are generated production code.
''' + mapping_and_tap + final_blend + r'''
    return true;
  }
''' + writer + publish_observation + r'''
};

int main() {
  Controller controller;
  auto packet = controller.native_v4_body_targets_.Sample({}, 100);
  assert(packet["decoded"].is_null() && packet["commanded"].is_null());
  for (int joint = 0; joint < G1_NUM_MOTOR; ++joint) {
    controller.isaaclab_to_mujoco[joint] = G1_NUM_MOTOR - 1 - joint;
    controller.policy.actions[joint] = static_cast<float>(joint) / 8;
    controller.g1_action_scale[joint] = 0.125 + joint / 32.0;
    controller.default_angles[joint] = -0.25 + joint / 64.0;
    controller.kps[joint] = joint + 10;
    controller.kds[joint] = joint + 1;
  }
  controller.MapPolicy(md_wla::BodyTargetSource::kThorToken);
  assert(controller.motor_command_buffer_.data->native_v4_from_token);
  const auto original = controller.motor_command_buffer_.data;
  assert(original->native_v4_decoded_target.source_monotonic_ns == 100);
  for (int joint = 0; joint < G1_NUM_MOTOR; ++joint) {
    const auto expected = static_cast<float>(controller.default_angles[joint] +
        controller.policy.actions[28 - joint] * controller.g1_action_scale[joint]);
    assert(controller.native_v4_decoded_target_.q[joint] == expected);
    // This telemetry fixture leaves the source handover inactive; arms retain
    // their existing blend while base targets pass through unchanged.
    assert(original->q_target[joint] == expected + 0.5f + (joint < 15 ? 0.0f : 1.25f));
    assert(controller.last_action[joint] == controller.policy.actions[joint]);
  }
  // A newer decoder/source does not relabel the older command in the buffer.
  controller.clock_ns = 200;
  controller.MapPolicy(md_wla::BodyTargetSource::kLocalReference);
  assert(!controller.motor_command_buffer_.data->native_v4_from_token);
  controller.motor_command_buffer_.data = original;
  controller.publisher.accepted = false;
  controller.native_v4_write_from_token_.store(true);
  track_allocations = true;
  controller.WriteLowCommandOnce(false);
  track_allocations = false;
  assert(controller.native_v4_write_ns_.load() == 0);
  assert(controller.native_v4_write_from_token_.load()); // Rejection preserves prior bookkeeping.
  packet = controller.native_v4_body_targets_.Sample(controller.native_v4_decoded_target_, 250);
  assert(packet["decoded"]["source"] == "local_reference");
  assert(packet["commanded"].is_null());
  assert(controller.dex3_hands_.attempts == 1);

  controller.clock_ns = 300;
  controller.publisher.accepted = true;
  track_allocations = true;
  controller.WriteLowCommandOnce(false);
  track_allocations = false;
  assert(writer_allocations.load() == 0);
  assert(controller.native_v4_write_ns_.load() == 300);
  // Heartbeat attribution follows the exact immutable buffered command too.
  assert(controller.native_v4_write_from_token_.load());
  assert(controller.publisher.last.crc() == 123);
  packet = controller.native_v4_body_targets_.Sample(controller.native_v4_decoded_target_, 400);
  assert(packet["commanded"]["source"] == "thor_token");
  assert(packet["commanded"]["source_monotonic_ns"] == 300);
  assert(packet["decoded"]["source_monotonic_ns"] == 200);
  assert(packet["decoded"]["index"] == 1);
  for (int joint = 0; joint < G1_NUM_MOTOR; ++joint) {
    assert(packet["commanded"]["q"][joint] == controller.publisher.last.motors[joint].q());
    assert(controller.publisher.last.motors[joint].q() == original->q_target[joint]);
    assert(controller.publisher.last.motors[joint].proportional == controller.kps[joint]);
  }

  // Per-joint hardware gains scale the published command only. A separate
  // controller keeps the bookkeeping asserted below untouched.
  {
    Controller scaled;
    MotorCommand command;
    command.kp[4] = 40.0F;
    command.kd[10] = 2.0F;
    command.kp[5] = 12.0F;
    scaled.motor_command_buffer_.SetData(command);
    scaled.publisher.accepted = true;
    native_v4_kp_scale[4] = 1.5F;
    native_v4_kd_scale[10] = 1.5F;
    scaled.WriteLowCommandOnce(false);
    assert(scaled.publisher.last.motors[4].proportional == 60.0F);
    assert(scaled.publisher.last.motors[10].derivative == 3.0F);
    assert(scaled.publisher.last.motors[5].proportional == 12.0F);
    // The buffered command keeps the model's own gains; only the write scales.
    assert(scaled.motor_command_buffer_.data->kp[4] == 40.0F);
    native_v4_kp_scale = md_wla::MotorGainScales{};
    native_v4_kd_scale = md_wla::MotorGainScales{};
  }

  const auto retained = packet;
  controller.clock_ns = 500;
  controller.publisher.accepted = false;
  controller.WriteLowCommandOnce(false);
  assert(controller.native_v4_write_ns_.load() == 300);
  assert(controller.native_v4_write_from_token_.load());
  assert(controller.native_v4_body_targets_.Sample(controller.native_v4_decoded_target_, 600) == retained);
  assert(controller.native_v4_body_targets_.Sample(controller.native_v4_decoded_target_, 150)["commanded"].is_null());

  // Unattributed startup/stop commands still report the actual accepted DDS q,
  // but do not borrow the most recent policy's source or decoder target.
  MotorCommand damping;
  damping.kd.fill(8);
  controller.motor_command_buffer_.SetData(damping);
  controller.publisher.accepted = true;
  sonic::signal_stop::stopped = true;
  const auto previous_attempts = controller.publisher.attempts;
  controller.WriteLowCommandOnce(false);
  assert(controller.publisher.attempts == previous_attempts);
  controller.WriteLowCommandOnce(true);
  assert(controller.publisher.attempts == previous_attempts + 1);
  auto unattributed = controller.native_v4_body_targets_.Sample({}, 600);
  assert(unattributed["commanded"]["source"].is_null());
  assert(unattributed["decoded"].is_null());
  assert(!controller.native_v4_write_from_token_.load()); // The exact damping command is unattributed.
  for (const auto& position : unattributed["commanded"]["q"]) assert(position == 0);
  controller.motor_startup_.started = false;
  controller.WriteLowCommandOnce(true);
  assert(controller.publisher.attempts == previous_attempts + 1);

  // Invalid targets are unavailable rather than JSON null/NaN array members.
  std::array<float, 29> invalid{};
  invalid[5] = std::numeric_limits<float>::quiet_NaN();
  assert(!md_wla::MakeDecodedBodyTarget(invalid, 100, 0,
      md_wla::BodyTargetSource::kLocalReference).available);
  controller.publisher.last.motors[7].position = std::numeric_limits<float>::infinity();
  controller.native_v4_body_targets_.RecordAccepted(controller.publisher.last, {}, 700);
  assert(controller.native_v4_body_targets_.Sample({}, 800)["commanded"].is_null());

  // Exercise concurrent read/write snapshots: each array and source belong to
  // one accepted write, and the writer never allocates under reader contention.
  md_wla::BodyTargetTelemetry concurrent;
  std::atomic<bool> done{false};
  std::thread writer_thread([&] {
    track_allocations = true;
    for (int iteration = 1; iteration <= 10000; ++iteration) {
      LowCmd_ command;
      for (auto& motor : command.motors) motor.position = static_cast<float>(iteration);
      md_wla::BodyTargetSample decoded;
      decoded.source = iteration % 2 ? md_wla::BodyTargetSource::kThorToken
                                    : md_wla::BodyTargetSource::kLocalReference;
      concurrent.RecordAccepted(command, decoded, iteration);
    }
    track_allocations = false;
    done.store(true);
  });
  do {
    const auto snapshot = concurrent.Sample({}, 10001)["commanded"];
    if (snapshot.is_null()) continue;
    const int iteration = snapshot["source_monotonic_ns"];
    for (const auto& position : snapshot["q"]) assert(position == iteration);
    assert(snapshot["source"] == (iteration % 2 ? "thor_token" : "local_reference"));
    assert(snapshot["index"] == iteration - 1);
  } while (!done.load());
  writer_thread.join();
  assert(writer_allocations.load() == 0);

  // Adding target telemetry must leave the measured observation identical.
  LowState state;
  for (int joint = 0; joint < G1_NUM_MOTOR; ++joint) {
    state.motors[joint].position = static_cast<float>(joint) / 16;
    state.motors[joint].velocity = -static_cast<float>(joint) / 32;
  }
  md_wla::BodyObservation observation;
  auto measured = observation.Sample(state, 100, 200, std::string(32, 'a'), "boot");
  const auto measured_original = measured;
  measured["body_targets"] = retained;
  std::cout << measured << '\n';
  measured.erase("body_targets");
  assert(measured == measured_original);

  Controller publishing;
  publishing.low_state_buffer_.SetData(state);
  auto output = std::make_unique<ZMQOutputHandler>();
  auto* publisher = output.get();
  publishing.output_interfaces_.push_back(std::move(output));
  publishing.PublishNativeV4Observation();
  assert(publisher->packet["body_q"] == measured_original["body_q"]);
  assert(publisher->packet["body_dq"] == measured_original["body_dq"]);
  assert(publisher->packet["body_targets"]["decoded"].is_null());
  assert(publisher->packet["body_targets"]["commanded"].is_null());
  publishing.native_v4_body_targets_.fail_sample = true;
  publishing.low_state_buffer_.timestamp = std::chrono::steady_clock::now();
  publishing.PublishNativeV4Observation();
  assert(publisher->attempts == 2);
  assert(!publisher->packet.contains("body_targets"));
  assert(publisher->packet["body_q"] == measured_original["body_q"]);
  assert(publisher->packet["body_dq"] == measured_original["body_dq"]);
  publishing.native_v4_body_targets_.fail_sample = false;
  publisher->fail = true;
  publishing.low_state_buffer_.timestamp = std::chrono::steady_clock::now();
  publishing.PublishNativeV4Observation(); // The generated hook contains the exception.
  assert(publisher->attempts == 3);
  assert(publishing.publisher.attempts == 0); // Telemetry cannot issue DDS writes.
}
''')
    binary = tmp_path / 'body-targets'
    build = subprocess.run(
        [compiler, '-std=c++17', '-Wall', '-Wextra', '-Werror', '-pthread',
         '-I', str(json_include), '-I', str(ROOT / 'native/md_wla'),
         str(source), '-o', str(binary)],
        capture_output=True, text=True, timeout=60,
    )
    assert build.returncode == 0, build.stderr
    result = subprocess.run([str(binary)], capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stdout + result.stderr
    observation = json.loads(result.stdout)
    assert observation['schema'] == 'md_wla.body_observation.v1'
    assert observation['body_q'] == [joint / 16 for joint in range(29)]
    assert observation['body_dq'] == [-joint / 32 for joint in range(29)]
    targets = observation['body_targets']
    assert targets['schema'] == 'md_wla.body_targets.v1'
    assert targets['joint_names'] == observation['body_joint_names']
    assert targets['unit'] == 'radian'
    assert targets['timestamp_semantics'] == 'robot_monotonic_control'
    assert targets['command_acknowledgement'] == 'dds_write_accepted_not_actuator_ack'
    assert len(targets['decoded']['q']) == len(targets['commanded']['q']) == 29
