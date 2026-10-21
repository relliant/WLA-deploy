"""Exercise the generated WLA writer with an in-memory SDK publisher."""
import importlib.util
from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[2]


def test_generated_writer_records_only_sdk_accepted_writes(tmp_path):
    compiler = shutil.which('g++') or shutil.which('c++')
    if compiler is None:
        pytest.skip('C++ compiler unavailable')
    preparation_path = ROOT / 'src/md_wla_deploy_kit/prepare_md_wla_native.py'
    specification = importlib.util.spec_from_file_location('writer_prepare', preparation_path)
    preparation = importlib.util.module_from_spec(specification)
    specification.loader.exec_module(preparation)
    controller = preparation.candidate_texts()['src/g1_deploy_onnx_ref.cpp']
    writer = controller.split('void WriteLowCommandOnce(', 1)[1].split('void Stop()', 1)[0]
    guarded_write = writer.split('if (wla_guard_ && !allow_during_signal_stop) {', 1)[1]
    guarded_write = guarded_write.split('} else {', 1)[0]
    source = tmp_path / 'writer-result.cpp'
    source.write_text(r'''
#include <algorithm>
#include <atomic>
#include <cassert>
#include <chrono>
#include <cstdint>
#include <functional>
#include <iostream>
#include <string>
#include "local_authority.hpp"

namespace md_wla {
std::int64_t current_time_ns = 100;
constexpr std::int64_t kStandWriteFreshNs = 150000000;
inline std::int64_t NowNs() { return current_time_ns; }
}
namespace sonic { namespace signal_stop {
bool stopped = false;
bool IsStopRequested() { return stopped; }
} }

struct Guard {
  bool applicable = true;
  bool in_callback = false;
  std::string fault;
  std::function<void()> before_publish;
  template<class Callback> bool PublishIfApplicable(int, Callback callback) {
    if (!applicable || !fault.empty()) return false;
    in_callback = true;
    if (before_publish) before_publish();
    callback();
    in_callback = false;
    return true;
  }
  void Fault(const std::string& reason) {
    assert(!in_callback); // Real Guard::Fault would deadlock under its own lock.
    if (fault.empty()) fault = reason;
  }
  template<class Callback> bool PublishLocalUnlessStopped(Callback callback) {
    in_callback = true;
    if (before_publish) before_publish();
    callback();
    in_callback = false;
    return true;
  }
};
struct Publisher {
  bool accepted = true;
  int attempts = 0;
  bool Write(int) { ++attempts; return accepted; }
};
struct Command {
  int wla_row = 1;
  bool wla_precontrol = false;
  bool wla_model_ready = true;
  std::int64_t wla_created_ns = 100;
};
struct Handover { std::atomic<std::int64_t> last_applied_ns{0}; };

struct Writer {
  Guard guard;
  Publisher publisher;
  Command command;
  Handover handover;
  Guard* wla_guard_ = &guard;
  md_wla::LocalAuthority authority;
  md_wla::LocalAuthority* wla_local_ = &authority;
  bool lowstate_fresh = true;
  bool WlaLowStateFresh() { return lowstate_fresh; }
  explicit Writer(bool model_mode = true) {
    assert(authority.AuthorizeStanding([] { return true; }));
    if (model_mode) assert(authority.Handover([] { return true; }));
    else {
      command.wla_precontrol = true;
      command.wla_model_ready = false;
      command.wla_row = 0;
    }
  }
  Publisher* lowcmd_publisher_ = &publisher;
  Command* mc = &command;
  Handover* wla_handover_ = &handover;
  int dds_low_command = 0;
  std::atomic<bool> wla_wrote_command_{false};
  std::atomic<std::int64_t> wla_stand_written_ns_{0};
  std::atomic<std::int64_t> wla_model_written_ns_{0};
  std::atomic<std::uint64_t> wla_dds_attempts_{0}, wla_dds_accepted_{0}, wla_dds_rejected_{0};
  std::atomic<std::uint64_t> wla_dds_guard_skipped_{0};
  std::atomic<std::int64_t> wla_last_dds_accepted_ns_{0}, wla_max_dds_gap_ns_{0};
  void Write() {
''' + guarded_write + r'''
  }
  void AssertNoSuccessRecorded() {
    assert(!wla_wrote_command_.load());
    assert(wla_stand_written_ns_.load() == 0);
    assert(wla_model_written_ns_.load() == 0);
    assert(wla_dds_accepted_.load() == 0);
    assert(wla_last_dds_accepted_ns_.load() == 0);
    assert(handover.last_applied_ns.load() == 0);
  }
};

int main() {
  Writer rejected;
  rejected.publisher.accepted = false;
  rejected.Write();
  assert(rejected.publisher.attempts == 1);
  assert(rejected.wla_dds_attempts_.load() == 1);
  assert(rejected.wla_dds_rejected_.load() == 1);
  assert(rejected.authority.FaultReason() == "md_wla_dds_write_failed");
  rejected.AssertNoSuccessRecorded();
  rejected.publisher.accepted = true;
  rejected.Write();
  assert(rejected.publisher.attempts == 1); // A fault cannot resume publication.

  Writer accepted;
  accepted.Write();
  assert(accepted.publisher.attempts == 1);
  assert(accepted.guard.fault.empty());
  assert(accepted.wla_wrote_command_.load());
  assert(accepted.wla_stand_written_ns_.load() == 0);
  assert(accepted.wla_model_written_ns_.load() == 100);
  assert(accepted.wla_dds_accepted_.load() == 1);
  assert(accepted.wla_max_dds_gap_ns_.load() == 0);
  assert(accepted.handover.last_applied_ns.load() > 0);
  md_wla::current_time_ns = 150;
  accepted.Write();
  assert(accepted.wla_dds_accepted_.load() == 2);
  assert(accepted.wla_max_dds_gap_ns_.load() == 50);
  const auto previous_applied_ns = accepted.handover.last_applied_ns.load();
  md_wla::current_time_ns = 200;
  accepted.publisher.accepted = false;
  accepted.Write();
  assert(accepted.authority.FaultReason() == "md_wla_dds_write_failed");
  assert(accepted.wla_stand_written_ns_.load() == 0); // Model writes never renew standing.
  assert(accepted.wla_model_written_ns_.load() == 150);
  assert(accepted.wla_last_dds_accepted_ns_.load() == 150);
  assert(accepted.wla_max_dds_gap_ns_.load() == 50);
  assert(accepted.wla_dds_attempts_.load() == 3);
  assert(accepted.wla_dds_accepted_.load() == 2);
  assert(accepted.wla_dds_rejected_.load() == 1);
  assert(accepted.handover.last_applied_ns.load() == previous_applied_ns);

  Writer expired;
  expired.guard.applicable = false;
  expired.Write();
  assert(expired.publisher.attempts == 0);
  assert(expired.wla_dds_guard_skipped_.load() == 1);
  assert(expired.guard.fault.empty());
  expired.AssertNoSuccessRecorded();

  Writer stopped;
  sonic::signal_stop::stopped = true;
  stopped.Write();
  assert(stopped.publisher.attempts == 0);
  assert(stopped.wla_dds_attempts_.load() == 0);
  stopped.AssertNoSuccessRecorded();
  sonic::signal_stop::stopped = false;

  Writer stale;
  md_wla::current_time_ns = 150000100;
  stale.Write();
  assert(stale.authority.FaultReason() == "md_wla_command_buffer_stale");
  assert(stale.publisher.attempts == 0);

  Writer lowstate;
  lowstate.lowstate_fresh = false;
  lowstate.Write();
  assert(lowstate.authority.FaultReason() == "md_wla_writer_lowstate_stale");
  assert(lowstate.publisher.attempts == 0);

  md_wla::current_time_ns = 100;
  Writer standing(false);
  standing.guard.applicable = false;
  standing.guard.Fault("md_wla_transport_timeout");
  standing.Write();
  assert(standing.publisher.attempts == 1);
  assert(standing.wla_stand_written_ns_.load() == 100);
  assert(standing.wla_model_written_ns_.load() == 0);
  assert(standing.authority.FaultReason().empty());

  Writer mislabeled(false);
  mislabeled.command.wla_row = 1;
  mislabeled.Write();
  assert(mislabeled.publisher.attempts == 0);
  assert(mislabeled.authority.FaultReason() == "md_wla_local_target_has_model_ticket");

  // Inject delay/state loss after initial validation and before the guarded IO.
  for (bool model_mode : {false, true}) {
    md_wla::current_time_ns = 100;
    Writer delayed(model_mode);
    delayed.guard.before_publish = [] { md_wla::current_time_ns = 150000100; };
    delayed.Write();
    assert(delayed.publisher.attempts == 0);
    assert(delayed.authority.FaultReason() == "md_wla_command_buffer_stale");
    assert(!delayed.guard.in_callback);
    delayed.AssertNoSuccessRecorded();

    md_wla::current_time_ns = 100;
    Writer state_lost(model_mode);
    state_lost.guard.before_publish = [&] { state_lost.lowstate_fresh = false; };
    state_lost.Write();
    assert(state_lost.publisher.attempts == 0);
    assert(state_lost.authority.FaultReason() == "md_wla_writer_lowstate_stale");
    state_lost.AssertNoSuccessRecorded();

    Writer signal_arrived(model_mode);
    signal_arrived.guard.before_publish = [] { sonic::signal_stop::stopped = true; };
    signal_arrived.Write();
    assert(signal_arrived.publisher.attempts == 0);
    assert(signal_arrived.authority.FaultReason() == "md_wla_process_signal");
    signal_arrived.AssertNoSuccessRecorded();
    sonic::signal_stop::stopped = false;
  }
}
''')
    binary = tmp_path / 'writer-result'
    build = subprocess.run(
        [compiler, '-std=c++17', '-Wall', '-Wextra', '-Werror',
         '-I', str(ROOT / 'native/md_wla'), str(source), '-o', str(binary)],
        capture_output=True, text=True, timeout=30,
    )
    assert build.returncode == 0, build.stderr
    result = subprocess.run([str(binary)], capture_output=True, text=True, timeout=5)
    assert result.returncode == 0, result.stdout + result.stderr
