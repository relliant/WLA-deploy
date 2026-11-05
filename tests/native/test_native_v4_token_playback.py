"""Exercise generated token acceptance and reference playback without robot IO."""
import importlib.util
from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[2]
KIT = ROOT / 'src/md_wla_deploy_kit'


def load_generator(name):
    spec = importlib.util.spec_from_file_location(name, KIT / (name + '.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def generated():
    preparation = load_generator('prepare_md_wla_native')
    profile = load_generator('prepare_native_v4')
    return profile.specialize(preparation.base_texts())


def test_token_stream_does_not_replay_or_reset_the_stationary_reference(tmp_path, generated):
    compiler = shutil.which('g++') or shutil.which('c++')
    if compiler is None:
        pytest.skip('C++ compiler unavailable')
    endpoint = generated['include/input_interface/zmq_endpoint_interface.hpp']
    controller = generated['src/g1_deploy_onnx_ref.cpp']
    # Compile the emitted acceptance block and intake gates, rather than a
    # Python simulation of their behavior. Transport and time are test doubles.
    accept = endpoint.split('// Keep robot active', 1)[1].split(
        '// Count only successfully decoded/applied data as live.', 1)[0]
    intake = endpoint.split('    // A token is consumable only after', 1)[1].split(
        '    void DisableZmqAndReset(', 1)[0]
    intake = '    // A token is consumable only after' + intake
    setup = controller.split('      current_motion_ = reference;', 1)[1].split(
        '      reinitialize_heading_ = true;', 1)[0]
    setup = '      current_motion_ = reference;' + setup
    advancement = controller.split('    bool CurrentFrameAdvancement() {', 1)[1].split(
        '    /**', 1)[0]
    # This profile has no planner. Keep the real entry guard, mutex and complete
    # non-planner path; the omitted planner branch requires robot-only types.
    prefix = advancement.split('      if (planner_ &&', 1)[0]
    playback = advancement.split('      // Update motion frame playback for non-planner motion', 1)[1]
    source = tmp_path / 'token-playback.cpp'
    source.write_text(r'''
#include <atomic>
#include <cassert>
#include <cstdint>
#include <iostream>
#include <memory>
#include <mutex>
#include <sstream>
#include <stdexcept>
#include <string>
#include <utility>
#include <vector>

struct OperatorState { bool start = false, stop = false, play = false; };
struct TokenBuffer {
  std::vector<double> values;
  void SetData(const std::vector<double>& value) { values = value; }
};
struct InputInterface {
  TokenBuffer external_token_state_;
  bool has_external_token_state_ = false;
  virtual ~InputInterface() = default;
  virtual std::pair<bool, std::vector<double>> GetExternalTokenState() const {
    return {has_external_token_state_, external_token_state_.values};
  }
  virtual bool HasExternalTokenState() const { return has_external_token_state_; }
};
struct Endpoint : InputInterface {
  std::atomic<bool> token_handover_latched_{false};
  std::atomic<bool> token_operator_paused_{false};
  std::atomic<std::int64_t> token_accepted_ns_{0};
  std::int64_t now = 1000000000;
  std::int64_t TokenSteadyNs() const { return now; }
''' + intake + r'''
  void Accept(const std::vector<double>& token, OperatorState& operator_state,
              std::mutex& current_motion_mutex) {
    (void)operator_state;
    struct Result { std::vector<double> token_data; } result{token};
''' + accept + r'''
  }
};
struct MotionSequence { std::string name; int timesteps = 1; };
struct Controller {
  OperatorState operator_state;
  std::mutex current_motion_mutex_;
  std::shared_ptr<const MotionSequence> current_motion_, planner_motion_;
  std::shared_ptr<const MotionSequence> native_v4_stationary_reference_;
  struct { int current_motion_index_ = 0; } motion_reader_;
  int current_frame_ = 0, saved_frame_for_observation_window_ = 0;
  bool reinitialize_heading_ = false;
  void InstallReference() {
    auto reference = std::make_shared<MotionSequence>();
    reference->name = "local_stationary_default_angles";
''' + setup + r'''
  }
  bool CurrentFrameAdvancement() {
''' + prefix + playback + r'''
};

int main() {
  Endpoint endpoint;
  Controller controller;
  controller.InstallReference();
  std::ostringstream captured;
  auto* original = std::cout.rdbuf(captured.rdbuf());
  assert(!endpoint.HasExternalTokenState());
  for (int tick = 0; tick < 300; ++tick) {
    endpoint.now += 20000000;
    const std::vector<double> token(64, tick / 100.0);
    endpoint.Accept(token, controller.operator_state, controller.current_motion_mutex_);
    assert(!controller.operator_state.play);
    assert(!controller.operator_state.start && !controller.operator_state.stop);
    if (tick == 0) {
      assert(!endpoint.HasExternalTokenState()); // Reception cannot grant control.
      endpoint.token_handover_latched_.store(true);
    }
    assert(endpoint.TokenIntakeAllowed());
    assert(endpoint.GetExternalTokenState().second == token);
    assert(endpoint.TokenAcceptedNs() == endpoint.now);
    assert(controller.CurrentFrameAdvancement());
    assert(controller.current_frame_ == 0);
    assert(!controller.reinitialize_heading_);
  }
  // Even if a different input path enables play, a stationary reference never
  // completes or changes the heading. A genuine operator reset stays pending.
  controller.operator_state.play = true;
  assert(controller.CurrentFrameAdvancement());
  assert(controller.current_frame_ == 0 && !controller.reinitialize_heading_);
  controller.reinitialize_heading_ = true;
  assert(controller.CurrentFrameAdvancement());
  assert(controller.reinitialize_heading_);
  assert(captured.str().empty());
  endpoint.PauseTokenControl();
  assert(endpoint.TokenOperatorPaused() && !endpoint.TokenIntakeAllowed());
  endpoint.Accept(std::vector<double>(64, 3.0), controller.operator_state,
                  controller.current_motion_mutex_);
  assert(!endpoint.TokenIntakeAllowed());
  endpoint.ResumeTokenControl();
  assert(!endpoint.TokenOperatorPaused() && !endpoint.TokenIntakeAllowed());
  endpoint.Accept(std::vector<double>(64, 4.0), controller.operator_state,
                  controller.current_motion_mutex_);
  assert(endpoint.TokenIntakeAllowed());
  const auto accepted = endpoint.TokenAcceptedNs();
  endpoint.now += 6LL * 60 * 60 * 1000000000; // Six hours does not change source.
  assert(endpoint.TokenIntakeAllowed());
  assert(endpoint.HasExternalTokenState());
  assert(endpoint.GetExternalTokenState().first);
  assert(endpoint.GetExternalTokenState().second == std::vector<double>(64, 4.0));
  assert(endpoint.TokenAcceptedNs() == accepted); // Age grows; receipt is not refreshed.
  endpoint.now = accepted - 1;
  assert(!endpoint.TokenIntakeAllowed()); // A backwards steady clock remains rejected.
  assert(!endpoint.HasExternalTokenState());
  assert(!endpoint.GetExternalTokenState().first);
  endpoint.now = accepted + 6LL * 60 * 60 * 1000000000;
  controller.operator_state.play = false;
  controller.reinitialize_heading_ = false;
  endpoint.Accept(std::vector<double>(64, 2.0), controller.operator_state,
                  controller.current_motion_mutex_);
  assert(endpoint.TokenIntakeAllowed());
  assert(controller.CurrentFrameAdvancement());
  assert(!controller.reinitialize_heading_ && !controller.operator_state.play);
  assert(captured.str().empty());

  // Other reference motions retain completion/reset semantics. Even an object
  // with the same display name is not the installed stationary reference.
  controller.current_motion_ = std::make_shared<MotionSequence>(
      MotionSequence{"local_stationary_default_angles", 1});
  controller.operator_state.play = true;
  assert(controller.CurrentFrameAdvancement());
  assert(!controller.operator_state.play && controller.reinitialize_heading_);
  assert(captured.str().find("completed.") != std::string::npos);
  std::cout.rdbuf(original);
}
''')
    binary = tmp_path / 'token-playback'
    build = subprocess.run(
        [compiler, '-std=c++17', '-Wall', '-Wextra', '-Werror', '-pthread',
         str(source), '-o', str(binary)],
        capture_output=True, text=True, timeout=60,
    )
    assert build.returncode == 0, build.stderr
    run = subprocess.run([str(binary)], capture_output=True, text=True, timeout=15)
    assert run.returncode == 0, run.stdout + run.stderr


def test_packet_debug_output_is_opt_in(generated):
    endpoint = generated['include/input_interface/zmq_endpoint_interface.hpp']
    assert 'DEBUG_LOGGING = true' not in endpoint
    assert 'if constexpr (DEBUG_LOGGING)' not in endpoint
    decode_log = endpoint.split('            std::string frame_info', 1)
    assert decode_log[0].rstrip().endswith('if (verbose_) {')
    assert decode_log[1].split('// Store tokens', 1)[0].rstrip().endswith('}')
    main = generated['src/g1_deploy_onnx_ref.cpp']
    assert 'if (NativeV4LoopTimingEnabled() && token_copy_count % 50 == 0)' in main
