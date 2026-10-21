#include "lease_guard.hpp"
#include "local_authority.hpp"
#include "continuous_policy.hpp"
#include "pico_session_consumer.hpp"
#include <atomic>
#include <cassert>
#include <iostream>
#include <chrono>
namespace sonic {
namespace signal_stop { bool IsStopRequested() { return false; } }
}
namespace md_wla { constexpr Ns kStandWriteFreshNs = 150000000; }
constexpr int G1_NUM_MOTOR = 1;
struct Command {
  md_wla::Ns wla_created_ns = md_wla::NowNs();
  md_wla::Ticket wla_row;
  bool wla_model_ready = false;
  std::array<float, 1> q_target{1};
};
struct Motor { float q() const { return 0.25F; } };
struct LowState { std::array<Motor, 1> motor_state() const { return {}; } };
struct Sensors {
  struct Snapshot {
    std::shared_ptr<LowState> data;
    std::chrono::steady_clock::time_point timestamp;
  };
  Snapshot GetDataWithTime() { return {std::make_shared<LowState>(), std::chrono::steady_clock::now()}; }
};
struct Buffer {
  std::shared_ptr<Command> data = std::make_shared<Command>();
  struct Snapshot { std::shared_ptr<Command> data; };
  Snapshot GetDataWithTime() { return {data}; }
};
using Blend = md_wla::RepeatableSourceBlend<sonic::pico_session::PolicyHandover<1>>;
void Complete(Blend& blend) {
  for (int i = 0; i < 160; ++i) blend.Apply(std::array<float, 1>{1}, 0.02);
  assert(!blend.Active());
}
struct Startup { bool Started() { return true; } };
struct Intent { std::atomic<std::uint64_t> press_seq{0}; };
struct Controller {
  md_wla::Ns now = md_wla::NowNs();
  md_wla::Guard guard{"", [&] { return now; }, md_wla::SessionMode::FixedEndpoint};
  md_wla::LocalAuthority authority;
  md_wla::Guard* wla_guard_ = &guard;
  md_wla::LocalAuthority* wla_local_ = &authority;
  Buffer local_policy_written_command_;
  Sensors low_state_buffer_;
  std::atomic<md_wla::Ns> wla_model_written_ns_{0};
  Blend local_policy_blend_;
  Startup motor_startup_;
  Intent intent;
  Intent* wla_handover_ = &intent;
  bool reinitialize_heading_ = false, local_policy_active_ = true, thor_policy_active_ = false;
  int local_policy_inferences_ = 1;
  std::uint64_t thor_inferences_ = 0;
  sonic::body_control::State status = sonic::body_control::State::kArmed;
  std::string sensor_failure;
  std::string LocalPolicySensorFailure() { return sensor_failure; }
  void PublishBodyControlStatus(sonic::body_control::State value, bool, const char*) { status = value; }
  Controller() {
    guard.EnableContinuous(); guard.Start();
    assert(authority.AuthorizeStanding([] { return true; }));
    // The real robot already used this object for its initial standing blend.
    assert(local_policy_blend_.Begin(std::array<float, 1>{1}, 3.0));
    Complete(local_policy_blend_);
    now += 1000000;
  }
#include "continuous_policy_methods.hpp"
};
md_wla::Row row(Controller& c, int sequence, char session = 'a') {
  md_wla::Row r;
  r.session = std::string(32, session); r.plan = "plan" + std::to_string(sequence);
  r.plan_seq = sequence; r.frame = sequence; r.anchor = c.now; r.sent = c.now;
  r.expires = r.anchor + 3 * md_wla::kSecond;
  r.clock_until = c.now + 120 * md_wla::kSecond;
  return r;
}
int main() {
  // Independent limits: ordinary late rows, bounded final-row holding,
  // transport silence and clock expiry. Increasing one never renews another.
  {
    Controller limits;
    auto tail = row(limits, 1);
    tail.index = 29;
    limits.now = tail.anchor + 1000000000;
    tail.sent = limits.now;
    assert(limits.guard.Accept(tail) == md_wla::Result::Accepted);
    limits.now = tail.anchor + 1999999999;
    assert(limits.guard.Acquire());
    limits.now += 1;
    assert(!limits.guard.Acquire() && limits.guard.FaultReason().empty());
  }
  {
    Controller limits;
    auto tail = row(limits, 1);
    tail.index = 29;
    limits.now = tail.anchor + 966666667;
    tail.sent = limits.now;
    assert(limits.guard.Accept(tail) == md_wla::Result::Accepted);
    limits.now += 1000000000;
    assert(!limits.guard.Acquire()); // Transport expires before the tail does.
  }
  {
    Controller limits;
    auto tail = row(limits, 1);
    tail.index = 29;
    tail.clock_until = tail.anchor + 1500000000;
    limits.now = tail.anchor + 1000000000;
    tail.sent = limits.now;
    assert(limits.guard.Accept(tail) == md_wla::Result::Accepted);
    limits.now = tail.clock_until;
    assert(!limits.guard.Acquire());
  }
  // A model stream can vanish after the last successful motor write is older
  // than the command lease. A fresh measured origin must still permit SONIC.
  {
    Controller gap;
    assert(gap.guard.Accept(row(gap, 1)) == md_wla::Result::Accepted);
    gap.intent.press_seq = 1;
    gap.CheckContinuousSource();
    assert(gap.thor_policy_active_);
    gap.local_policy_written_command_.data->wla_created_ns = md_wla::NowNs() - 200000000;
    gap.now += 400000000;
    gap.CheckContinuousSource();
    assert(gap.authority.FaultReason().empty());
    assert(gap.authority.GetMode() == md_wla::LocalAuthority::Mode::Standing);
    assert(!gap.thor_policy_active_ && !gap.local_policy_blend_.Active());
    assert(gap.local_policy_blend_.Apply(std::array<float, 1>{1}, 0)[0] == 1.F);
    // A measured blend origin does not authorize replaying a stale Thor command.
    assert(!gap.guard.Acquire());
  }
  {
    Controller stale;
    assert(stale.guard.Accept(row(stale, 1)) == md_wla::Result::Accepted);
    stale.intent.press_seq = 1;
    stale.CheckContinuousSource();
    stale.sensor_failure = "local_policy_lowstate_stale";
    stale.now += 400000000;
    stale.CheckContinuousSource();
    assert(stale.authority.GetMode() == md_wla::LocalAuthority::Mode::Fault);
  }
  // Plan replacement invalidates the original result, never local authority.
  {
    Controller replace;
    auto old = row(replace, 1);
    assert(replace.guard.Accept(old) == md_wla::Result::Accepted);
    replace.intent.press_seq = 1; replace.CheckContinuousSource();
    auto ticket = replace.guard.Acquire();
    replace.now += 20000000;
    assert(replace.guard.Accept(row(replace, 2)) == md_wla::Result::Accepted);
    assert(!replace.guard.PublishIfApplicable(ticket, [] { assert(false); }));
    replace.HandleRejectedThorCommand();
    assert(replace.thor_policy_active_ && replace.continuous_discarded_results_ == 1);
    assert(replace.authority.GetMode() == md_wla::LocalAuthority::Mode::Model);
    bool wrote_new = false;
    assert(replace.guard.PublishIfApplicable(replace.guard.Acquire(), [&] { wrote_new = true; }));
    assert(wrote_new && !replace.local_policy_blend_.Active());
    replace.now += 400000000;
    replace.HandleRejectedThorCommand(); // Actual expiry still returns to SONIC.
    assert(!replace.thor_policy_active_ && !replace.local_policy_blend_.Active());
    assert(replace.local_policy_blend_.Apply(std::array<float,1>{-0.7F}, 0.02)[0] == -0.7F);
  }
  {
    Controller stop;
    assert(stop.guard.Accept(row(stop, 1)) == md_wla::Result::Accepted);
    stop.intent.press_seq = 1; stop.CheckContinuousSource();
    auto stopped = row(stop, 2); stopped.stop = true;
    assert(stop.guard.Accept(stopped) == md_wla::Result::Fault);
    stop.HandleRejectedThorCommand();
    assert(stop.authority.GetMode() == md_wla::LocalAuthority::Mode::Fault);
    assert(stop.authority.FaultReason() == "md_wla_sender_stop");
  }
  {
    Controller epoch;
    assert(epoch.guard.Accept(row(epoch, 1)) == md_wla::Result::Accepted);
    epoch.intent.press_seq = 1; epoch.CheckContinuousSource();
    epoch.now += 20000000;
    assert(epoch.guard.Accept(row(epoch, 0, 'b')) == md_wla::Result::Accepted);
    epoch.HandleRejectedThorCommand();
    assert(!epoch.thor_policy_active_ && !epoch.local_policy_blend_.Active());
  }
  Controller c;
  c.intent.press_seq = 1; c.CheckContinuousSource(); // Missing row consumes early key.
  auto first = row(c, 1);
  assert(c.guard.Accept(first) == md_wla::Result::Accepted);
  c.CheckContinuousSource(); assert(!c.thor_policy_active_);
  c.intent.press_seq = 2; c.CheckContinuousSource(); assert(c.thor_policy_active_);
  assert(c.continuous_native_history_ && !c.local_policy_blend_.Active());
  auto ticket = c.guard.Acquire();
  c.now += 200000000; assert(c.guard.Acquire()); // 300 ms ordinary row tolerance.
  c.now += 140000000; assert(!c.guard.Acquire());
  assert(c.guard.FaultReason().empty());
  c.CheckContinuousSource(); assert(!c.thor_policy_active_);
  assert(c.authority.GetMode() == md_wla::LocalAuthority::Mode::Standing);
  assert(!c.guard.PublishIfApplicable(ticket, [] { assert(false); }));
  Complete(c.local_policy_blend_);
  c.now += 2000000000;
  assert(c.guard.Accept(row(c, 2)) == md_wla::Result::Accepted);
  c.CheckContinuousSource(); assert(c.thor_policy_active_); // No second press.
  md_wla::enable_hands = true;
  c.PublishContinuousStatus(); assert(c.status == sonic::body_control::State::kArmed);
  c.local_policy_written_command_.data->wla_row = c.guard.Acquire();
  c.local_policy_written_command_.data->wla_model_ready = true;
  c.PublishContinuousStatus(); assert(c.status == sonic::body_control::State::kEnabled);
  // A fresh command from an old session cannot attest current body control.
  auto written = c.local_policy_written_command_.data->wla_row;
  c.local_policy_written_command_.data->wla_row = ticket;
  c.PublishContinuousStatus(); assert(c.status == sonic::body_control::State::kArmed);
  c.local_policy_written_command_.data->wla_row = written;
  c.now += 121 * md_wla::kSecond;
  c.CheckContinuousSource(); c.PublishContinuousStatus();
  assert(!c.thor_policy_active_ && c.guard.FaultReason().empty());
  assert(c.continuous_native_history_); // Fallback must not rewrite raw action history.
  assert(c.status == sonic::body_control::State::kArmed);
  auto fresh = row(c, 0, 'b'); // Clock renewal/new sender may reset its own sequence.
  assert(c.guard.Accept(fresh) == md_wla::Result::Accepted);
  assert(c.guard.Accept(first) == md_wla::Result::Rejected); // Old sender cannot revive.
  Complete(c.local_policy_blend_);
  c.CheckContinuousSource(); assert(c.thor_policy_active_);
  fresh.stop = true; fresh.frame = 1;
  assert(c.guard.Accept(fresh) == md_wla::Result::Fault);
  assert(c.guard.SenderStopRequested());
  assert(!c.guard.PublishLocalUnlessStopped([] { assert(false); }));
  c.authority.Fault("operator_stop");
  assert(!c.authority.ReturnToStanding([] { return true; }));
  assert(!c.authority.AuthorizeStanding([] { return true; }));
  std::cout << "CONTINUOUS_CONTROLLER_CHECKS_PASSED\n";
}
