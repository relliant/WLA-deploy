"""Execute the actual local tick body using fake sensors/engines, never hardware."""
from pathlib import Path
import importlib.util
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize('thor', [False, True, 'continuous'])
def test_policy_starts_after_written_ramp_and_stops_on_invalid_history(tmp_path, thor):
    compiler = shutil.which('g++') or shutil.which('c++')
    if compiler is None:
        pytest.skip('C++ compiler unavailable')
    methods = (ROOT / 'native/md_wla/local_policy_methods.hpp').read_text()
    tick = 'void RunLocalStandingTick() {' + methods.split('void RunLocalStandingTick() {', 1)[1]
    if thor:
        texts = None
        names = ['prepare_md_wla_native', 'prepare_local_policy', 'prepare_thor_policy']
        if thor == 'continuous':
            names.append('prepare_controller')
        for name in names:
            specification = importlib.util.spec_from_file_location(
                name, ROOT / 'src/md_wla_deploy_kit' / (name + '.py'))
            module = importlib.util.module_from_spec(specification)
            specification.loader.exec_module(module)
            texts = module.candidate_texts() if texts is None else module.specialize(texts)
        main = texts['src/g1_deploy_onnx_ref.cpp']
        tick = 'void RunLocalStandingTick() {' + main.split('void RunLocalStandingTick() {', 1)[1].split(
            'void ReportWlaStandProgress', 1)[0]
    if thor == 'continuous':
        tick += 'void HandleRejectedThorCommand() {' + main.split(
            'void HandleRejectedThorCommand() {', 1)[1].split('    void CheckContinuousSource()', 1)[0]
    source = tmp_path / 'local-tick.cpp' 
    # Independent reference: execute the original SONIC action mapping and
    # history assignment, not a second copy of the formal implementation.
    original = (ROOT / 'assets/agx-sonic-source-20261012-r1/sonic-controller/src/g1/g1_deploy_onnx_ref/src/g1_deploy_onnx_ref.cpp').read_text()
    original = original.split('    bool CreatePolicyCommand() {', 1)[1]
    native_mapping = '      MotorCommand motor_command_tmp;' + original.split(
        '      MotorCommand motor_command_tmp;', 1)[1].split(
        '      if(pico_session_init_on_arm_', 1)[0]
    source.write_text(r'''
#include "local_authority.hpp"
#include "standing_transition.hpp"
#include <atomic>
#include <cassert>
#include <chrono>
#include <functional>
#include <iostream>
#include <memory>
#include <string>
#include <vector>
namespace md_wla {
using Ns = std::int64_t;
constexpr Ns kSecond = 1000000000;
Ns now = kSecond;
Ns NowNs() { return now; }
struct Row { std::array<float,2> token{0.4F,-0.2F}; std::string session = "test-session"; int plan_seq=1,index=1,frame=1; };
using Ticket = std::shared_ptr<const Row>;
}
namespace sonic {
template<class Value> const Value& span(const Value& value) { return value; }
namespace body_control { enum class State { kArmed }; }
}
constexpr int G1_NUM_MOTOR = 2;
const std::array<double,2> default_angles{0.2,-0.4}, g1_action_scale{0.5,0.5};
const std::array<int,2> mujoco_to_isaaclab{1,0}, isaaclab_to_mujoco{1,0};
const std::array<float,2> kps{20,20}, kds{1,1};
struct MotorCommand {
  std::array<float,2> kp{},kd{},q_target{},tau_ff{},dq_target{};
  md_wla::Ns wla_created_ns = 0;
};
struct Motor { float q() const { return 0; } float dq() const { return 0; } };
struct State { std::array<Motor,2> motor_state() const { return {}; } };
template<class Value> struct Buffer {
  std::shared_ptr<Value> data;
  struct Snapshot { std::shared_ptr<Value> data; std::chrono::steady_clock::time_point timestamp; };
  Snapshot GetDataWithTime() { return {data, std::chrono::steady_clock::time_point(std::chrono::nanoseconds(md_wla::now))}; }
};
struct Blend {
  bool active = false;
  int applies = 0;
  void Begin(const std::array<float,2>&, double) { active = true; }
  std::array<float,2> Apply(std::array<float,2> target, double) { ++applies; return target; }
  bool Active() const { return active; }
};
struct Logger { template<class Values> void LogPostState(const Values&,int,const std::string&,bool) {} };
struct Policy {
  std::vector<float> input{0,0}, action{0.2F,-0.2F};
  int calls = 0;
  std::vector<float>& GetInputBuffer() { return input; }
  std::vector<float>& GetActionBuffer() { return action; }
  std::function<void()> after_infer;
  bool Infer() { ++calls; if (after_infer) after_infer(); return true; }
};
struct Guard {
  md_wla::Ticket row = std::make_shared<md_wla::Row>();
  md_wla::Ticket Acquire() { return row; }
  std::string FaultReason() { return {}; }
};
struct Motion { std::string name = "stationary"; };
MotorCommand NativeMap(std::vector<float>& action, std::array<double,2>& last_action) {
  float* floatarr = action.data();
''' + native_mapping + r'''
  return motor_command_tmp;
}
struct Controller {
  md_wla::LocalAuthority local;
  md_wla::LocalAuthority* wla_local_ = &local;
  md_wla::StandingTransition<2> wla_standing_;
  Buffer<State> low_state_buffer_{std::make_shared<State>()};
  Buffer<MotorCommand> local_policy_written_command_;
  Blend local_policy_blend_;
  std::atomic<md_wla::Ns> wla_stand_written_ns_{0},wla_max_dds_gap_ns_{0};
  std::atomic<unsigned> wla_dds_accepted_{0};
  md_wla::Ns local_policy_started_ns_=0,local_policy_history_first_ns_=0,local_policy_last_sample_ns_=0,local_policy_report_ns_=0;
  std::uint64_t local_policy_history_samples_=0,local_policy_inferences_=0;
  bool local_policy_active_=false, sensors_valid=true, is_using_encoder_=false;
  struct { bool play=false; } operator_state;
  int current_frame_=0, encoder_calls=0;
  double control_dt_=0.02;
  std::array<double,2> last_action{};
  std::vector<double> token_state_data_{0,0}, obs_buffer_{0,0};
  Logger logger; Logger* state_logger_=&logger;
  Policy policy; Policy* policy_engine_=&policy;
  Guard guard; Guard* wla_guard_ = &guard;
  bool thor_policy_active_ = false;
  bool continuous_native_history_ = false;
  std::string continuous_session_ = "test-session";
  std::uint64_t continuous_discarded_results_ = 0;
  std::array<double,2> observed_last_action{};
  std::uint64_t thor_inferences_ = 0;
  Blend thor_policy_blend_;
  int fallback_calls = 0;
  bool ReturnToSonic(const char*) { ++fallback_calls; thor_policy_active_ = false; return true; }
  Motion motion; Motion* current_motion_=&motion;
  Controller() { assert(local.AuthorizeStanding([] {return true;})); }
  bool ValidateLocalPolicySensors() { return sensors_valid; }
  std::string LocalPolicySensorFailure() {
    return sensors_valid ? "" : "local_policy_lowstate_stale";
  }
  bool GatherRobotStateToLogger() { observed_last_action = last_action; return sensors_valid; }
  bool BufferLocalPolicyCommand(const MotorCommand& command) {
    if (!local.FaultReason().empty()) return false;
    local_policy_written_command_.data=std::make_shared<MotorCommand>(command);
    wla_stand_written_ns_=md_wla::now; ++wla_dds_accepted_; return true;
  }
  void UpdateHeadingState() {}
  bool GatherObservations() {
    if (is_using_encoder_) ++encoder_calls;
    else {
      assert(thor_policy_active_);
      assert(std::abs(token_state_data_[0]-0.4) < 1e-6);
      assert(std::abs(token_state_data_[1]+0.2) < 1e-6);
    }
    return true;
  }
  bool BufferThorPolicyCommand(const MotorCommand& command, const md_wla::Ticket& row) {
    if (!row || row != guard.row) return false;
    local_policy_written_command_.data=std::make_shared<MotorCommand>(command);
    ++wla_dds_accepted_; return true;
  }
  void PublishBodyControlStatus(sonic::body_control::State,bool,const char*) {}
  void PublishContinuousStatus() {}
''' + tick + r'''
};
int main() {
  Controller controller;
  for (int iteration=0; iteration<170; ++iteration) {
    controller.RunLocalStandingTick(); md_wla::now+=20000000;
  }
  assert(controller.local_policy_active_);
  assert(controller.policy.calls>0 && controller.encoder_calls==controller.policy.calls);
  assert(controller.local.FaultReason().empty());
  assert(controller.local_policy_inferences_==static_cast<unsigned>(controller.policy.calls));
''' + (r'''
  for (int iteration=0; iteration<6500; ++iteration) {
    controller.RunLocalStandingTick(); md_wla::now+=20000000;
  }
  assert(controller.local.FaultReason().empty());
  assert(controller.local_policy_inferences_ > 6500);
''' if thor == 'continuous' else '') + (r'''
  const auto local_inferences = controller.local_policy_inferences_;
  const auto local_encodes = controller.encoder_calls;
  controller.thor_policy_active_ = true;
''' + (r'''
  controller.continuous_native_history_ = true; // Set by the real source commit.
  const auto last_decoder_action = controller.last_action;
  const auto before_local_blends = controller.local_policy_blend_.applies;
  // SDK may still contain a different previous command when a source changes.
  controller.local_policy_written_command_.data->q_target = {0.91F,-1.1F};
  controller.policy.action = {0.8F,-0.6F};
''' if thor == 'continuous' else '') + r'''
  controller.RunLocalStandingTick(); md_wla::now+=20000000;
  assert(controller.thor_inferences_ == 1);
  assert(controller.local_policy_inferences_ == local_inferences);
  assert(controller.encoder_calls == local_encodes); // External token bypasses encoder.
''' + (r'''
  assert(controller.observed_last_action == last_decoder_action);
  std::array<double,2> native_history{};
  const auto native_command = NativeMap(controller.policy.action, native_history);
  assert(controller.last_action == native_history);
  assert(controller.local_policy_written_command_.data->q_target == native_command.q_target);
  assert(controller.local_policy_blend_.applies == before_local_blends);
  assert(controller.thor_policy_blend_.applies == 0);
  // The next observation retains raw output even if the DDS writer is lagging.
  controller.local_policy_written_command_.data->q_target = {-0.7F,1.3F};
''' if thor == 'continuous' else '') + r'''
''' + (r'''
  // A NEW VALID plan can arrive while the decoder is running. The old result
  // must be discarded, but a usable stream must not become SONIC fallback.
  controller.policy.after_infer = [&] { controller.guard.row = std::make_shared<md_wla::Row>(); };
  const auto before_replacement_writes = controller.wla_dds_accepted_.load();
  controller.RunLocalStandingTick(); md_wla::now+=20000000;
  assert(controller.thor_policy_active_ && controller.fallback_calls == 0);
  assert(controller.wla_dds_accepted_ == before_replacement_writes);
  controller.policy.after_infer = nullptr;
''' if thor == 'continuous' else '') + r'''
  controller.guard.row.reset();
  const auto before_gap = controller.policy.calls;
  controller.RunLocalStandingTick(); md_wla::now+=20000000;
''' + (r'''
  assert(controller.policy.calls == before_gap + 1); // Fresh SONIC inference in the same tick.
  assert(!controller.thor_policy_active_ && controller.fallback_calls == 1);
  assert(controller.thor_inferences_ == 1);
  assert(controller.encoder_calls == local_encodes + 1);
  assert(controller.observed_last_action == native_history);
  controller.thor_policy_active_ = true;
''' if thor == 'continuous' else r'''
  assert(controller.policy.calls == before_gap); // No inference on missing/expired token.
''') + r'''
  controller.guard.row = std::make_shared<md_wla::Row>();
  controller.policy.after_infer = [&] { controller.guard.row.reset(); };
  controller.RunLocalStandingTick(); md_wla::now+=20000000;
  assert(controller.thor_inferences_ == 1); // A superseded ticket cannot commit.
''' + (r'''
  assert(!controller.thor_policy_active_ && controller.fallback_calls == 2);
  controller.policy.after_infer = nullptr;
  controller.RunLocalStandingTick(); md_wla::now+=20000000;
  assert(controller.local.FaultReason().empty());
  assert(controller.local_policy_written_command_.data->wla_created_ns == md_wla::now - 20000000);
  // A rejected model publication still contributes native inference history.
  assert(controller.observed_last_action == native_history);
''' if thor == 'continuous' else '') + r'''
''' if thor else '') + r'''
  const auto prior_calls=controller.policy.calls;
  md_wla::now+=100000000;
  controller.RunLocalStandingTick();
  assert(controller.local.FaultReason()=="local_policy_history_gap");
  assert(controller.policy.calls==prior_calls);
  Controller failed;
  failed.sensors_valid=false;
  failed.RunLocalStandingTick();
  assert(failed.local.FaultReason()=="local_policy_lowstate_stale" && failed.policy.calls==0);
}
''')
    binary = tmp_path / 'local-tick'
    build = subprocess.run([compiler, '-std=c++17', '-Wall', '-Wextra', '-Werror',
                            '-I', str(ROOT / 'native/md_wla'), str(source), '-o', str(binary)],
                           capture_output=True, text=True, timeout=30)
    assert build.returncode == 0, build.stderr
    run = subprocess.run([str(binary)], capture_output=True, text=True, timeout=5)
    assert run.returncode == 0, run.stdout + run.stderr
