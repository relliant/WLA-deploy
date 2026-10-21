"""Exercise generated handover intent consumption with failed/late commits."""
import importlib.util
from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[2]


def test_failed_handover_needs_a_new_press(tmp_path):
    compiler = shutil.which('g++') or shutil.which('c++')
    if compiler is None:
        pytest.skip('C++ compiler unavailable')
    specification = importlib.util.spec_from_file_location(
        'handover_prepare', ROOT / 'src/md_wla_deploy_kit/prepare_md_wla_native.py')
    preparation = importlib.util.module_from_spec(specification)
    specification.loader.exec_module(preparation)
    controller = preparation.candidate_texts()['src/g1_deploy_onnx_ref.cpp']
    wait = controller.split('case ProgramState::WAIT_FOR_CONTROL: {', 1)[1].split(
        'case ProgramState::CONTROL:', 1)[0]
    convergence_gate = 'if (wla_guard_ && !InitControl()) {' + wait.split(
        'if (wla_guard_ && !InitControl()) {', 1)[1].split('// Standing dwell:', 1)[0]
    attempt = wait.split('if (wla_handover_ready && operator_state.start', 1)[1]
    attempt = attempt.split('if (wla_guard_) {', 1)[1].split('wla_handover_done_ = true;', 1)[0]
    source = tmp_path / 'handover-intent.cpp'
    source.write_text(r'''
#include "local_authority.hpp"
#include <array>
#include <atomic>
#include <cassert>
#include <cstdint>
#include <iostream>
namespace md_wla {
using Ns = std::int64_t;
constexpr Ns kStandWriteFreshNs = 150000000;
inline Ns NowNs() { return 100; }
}
namespace sonic { namespace body_control { enum class State { kArmed }; } }
struct Guard {
  bool available = true, commit_ok = true;
  int Acquire() { return available ? 1 : 0; }
  template<class Callback> bool PublishIfApplicable(int, Callback callback) {
    if (!commit_ok) return false;
    callback(); return true;
  }
};
struct Handover { std::atomic<std::uint64_t> press_seq{0}; };
struct Standing {
  int begins = 0;
  void BeginHandover(md_wla::Ns, const std::array<float, 1>&) { ++begins; }
};
struct Command { bool wla_precontrol = true; std::array<float, 1> q_target{}; };
struct Buffer {
  struct Snapshot { Command* data; };
  Command command;
  Snapshot GetDataWithTime() { return {&command}; }
};
struct Controller {
  Guard guard;
  Guard* wla_guard_ = &guard;
  Handover handover;
  Handover* wla_handover_ = &handover;
  md_wla::LocalAuthority authority;
  md_wla::LocalAuthority* wla_local_ = &authority;
  Standing wla_standing_;
  Buffer motor_command_buffer_;
  std::atomic<md_wla::Ns> wla_stand_written_ns_{99};
  std::uint64_t wla_stand_entered_seq_ = 0;
  bool converged = true;
  Controller() { assert(authority.AuthorizeStanding([] { return true; })); }
  bool InitControl() { return converged; }
  void PublishBodyControlStatus(sonic::body_control::State, bool, const char*) {}
  void Tick() {
''' + convergence_gate + r'''
    if (handover.press_seq.load() <= wla_stand_entered_seq_) return;
''' + attempt + r'''
  }
};
int main() {
  Controller controller;
  controller.handover.press_seq.store(1);
  controller.guard.commit_ok = false; // The acquired row expires before commit.
  controller.Tick();
  assert(controller.wla_standing_.begins == 0);
  controller.guard.commit_ok = true;
  controller.Tick();
  assert(controller.wla_standing_.begins == 0);
  controller.handover.press_seq.store(2);
  controller.Tick();
  assert(controller.wla_standing_.begins == 1);

  Controller unavailable;
  unavailable.guard.available = false;
  unavailable.handover.press_seq.store(1);
  unavailable.Tick();
  unavailable.guard.available = true;
  unavailable.Tick();
  assert(unavailable.wla_standing_.begins == 0);

  Controller moving;
  moving.converged = false;
  moving.handover.press_seq.store(1);
  moving.Tick();
  moving.converged = true;
  moving.Tick();
  assert(moving.wla_standing_.begins == 0);
  moving.handover.press_seq.store(2);
  moving.Tick();
  assert(moving.wla_standing_.begins == 1);
}
''')
    binary = tmp_path / 'handover-intent'
    build = subprocess.run(
        [compiler, '-std=c++17', '-Wall', '-Wextra', '-Werror',
         '-I', str(ROOT / 'native/md_wla'), str(source), '-o', str(binary)],
        capture_output=True, text=True, timeout=30,
    )
    assert build.returncode == 0, build.stderr
    result = subprocess.run([str(binary)], capture_output=True, text=True, timeout=5)
    assert result.returncode == 0, result.stdout + result.stderr
