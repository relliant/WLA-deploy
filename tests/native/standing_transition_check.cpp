#include "standing_transition.hpp"
#ifdef MD_WLA_TEST_GUARD
#include "lease_guard.hpp"
#endif
#include <cassert>
#include <iostream>
#include <limits>

using Transition = md_wla::StandingTransition<2>;
using Pose = Transition::Pose;
using Ns = std::int64_t;
constexpr Ns ms = 1000000;

void NoWritesCannotComplete() {
  Transition stand;
  for (Ns now = 100 * ms; now < 14000 * ms; now += 20 * ms)
    assert(!stand.Prepare(now, Pose{}, Pose{}, Pose{}, 0).ready);
  bool failed = false;
  try { stand.Prepare(15100 * ms, Pose{}, Pose{}, Pose{}, 0); }
  catch (const std::runtime_error&) { failed = true; }
  assert(failed);
  std::cout << "no writes cannot complete: ok\n";
}

void TimerCannotProvePose() {
  Transition stand;
  Pose goal{1.F, -1.F};
  for (Ns now = 100 * ms; now < 15000 * ms; now += 20 * ms)
    assert(!stand.Prepare(now, Pose{}, Pose{}, goal, now - ms).ready);
  bool failed = false;
  try { stand.Prepare(15100 * ms, Pose{}, Pose{}, goal, 15099 * ms); }
  catch (const std::runtime_error&) { failed = true; }
  assert(failed);
  std::cout << "timer cannot prove pose: ok\n";
}

void MeasuredConvergenceAndBlend() {
  Transition stand;
  Pose goal{1.F, -1.F}, measured{}, commanded{};
  bool ready = false;
  for (Ns now = 100 * ms; now <= 4500 * ms; now += 20 * ms) {
    // Perfect fake plant follows only the previous commanded target.
    measured = commanded;
    auto step = stand.Prepare(now, measured, Pose{}, goal, now == 100 * ms ? 0 : now - ms);
    commanded = step.target;
    ready = step.ready;
  }
  assert(ready);
  auto stale = stand.Prepare(4520 * ms, measured, Pose{}, goal, 4000 * ms);
  assert(!stale.ready);
  auto moving = stand.Prepare(4540 * ms, measured, Pose{1.F, 0.F}, goal, 4539 * ms);
  assert(!moving.ready);
  for (Ns now = 4560 * ms; now < 5300 * ms; now += 20 * ms)
    ready = stand.Prepare(now, measured, Pose{}, goal, now - ms).ready;
  assert(ready);
  stand.BeginHandover(5300 * ms, commanded);
  Pose desired{2.F, -2.F};
  Pose previous = commanded;
  assert(stand.Blend(5300 * ms, desired) == previous); // first model tick cannot jump
  for (Ns now = 5320 * ms; now < 10000 * ms; now += 20 * ms) {
    const auto out = stand.Blend(now, desired);
    for (std::size_t i = 0; i < out.size(); ++i)
      assert(std::abs(out[i] - previous[i]) <= 0.01001F);
    previous = out;
  }
  assert(stand.BlendComplete());
  assert(std::abs(previous[0] - desired[0]) < 1e-5F);
  // A scheduler gap must not become a large catch-up jump.
  const auto after_gap = stand.Blend(13000 * ms, Pose{-2.F, 2.F});
  assert(std::abs(after_gap[0] - previous[0]) <= 0.02501F);
  std::cout << "measured convergence and bounded blend: ok\n";
}

void InvalidStateFails() {
  Transition stand;
  bool failed = false;
  try { stand.BeginHandover(100 * ms, Pose{}); }
  catch (const std::logic_error&) { failed = true; }
  assert(failed);
  failed = false;
  try { stand.Prepare(100 * ms, Pose{std::numeric_limits<float>::quiet_NaN(), 0}, Pose{}, Pose{}, 0); }
  catch (const std::invalid_argument&) { failed = true; }
  assert(failed);
  std::cout << "invalid state fails: ok\n";
}

void InspectionDoesNotAdvanceRamp() {
  Transition stand;
  assert(!stand.Inspect(100 * ms).begun);
  const Pose goal{1.F, -1.F};
  const auto initial = stand.Prepare(100 * ms, Pose{}, Pose{}, goal, 0);
  const auto idle = stand.Inspect(1000 * ms);
  assert(idle.begun && idle.wall_elapsed_ns == 900 * ms);
  assert(idle.ramp_elapsed_ns == 0 && idle.stable_elapsed_ns == 0);
  assert(idle.last_prepared_target == initial.target);
  const auto next = stand.Prepare(120 * ms, Pose{}, Pose{}, goal, 119 * ms);
  const auto active = stand.Inspect(120 * ms);
  assert(active.ramp_elapsed_ns == 20 * ms);
  assert(active.last_prepared_target == next.target);
  // A repeated or stale write cannot be converted into ramp progress by inspection.
  stand.Inspect(10000 * ms);
  stand.Prepare(140 * ms, Pose{}, Pose{}, goal, 119 * ms);
  assert(stand.Inspect(140 * ms).ramp_elapsed_ns == 20 * ms);
  bool failed = false;
  try { stand.Prepare(15100 * ms, Pose{}, Pose{}, goal, 15099 * ms); }
  catch (const std::runtime_error&) { failed = true; }
  assert(failed);
  const auto final = stand.Inspect(15100 * ms);
  assert(final.wall_elapsed_ns == 15000 * ms);
  assert(final.ramp_elapsed_ns == 20 * ms);
  assert(final.last_prepared_target == next.target);
  std::cout << "inspection never advances ramp or bypasses timeout: ok\n";
}

// Actual guard: a WAIT command attached to an INIT ticket must stop writing once
// that ticket expires. A newly generated local hold with a fresh ticket works;
// an expired model target is never re-ticketed and a fault still blocks both.
#ifdef MD_WLA_TEST_GUARD
void CurrentTicketRequired() {
  Ns now = 1000 * ms;
  md_wla::Guard guard("0123456789abcdef0123456789abcdef", [&] { return now; });
  guard.SetInitialObservationWait(0);
  guard.Start();
  md_wla::Row row;
  row.session = "0123456789abcdef0123456789abcdef";
  row.plan = "11111111111111111111111111111111";
  row.anchor = 1010 * ms;
  row.expires = row.anchor + 3 * md_wla::kSecond;
  row.clock_until = now + 100 * md_wla::kSecond;
  row.sent = row.anchor; row.frame = 0; row.index = 0; row.plan_seq = 0;
  now = row.anchor;
  assert(guard.Accept(row) == md_wla::Result::Accepted);
  const auto original = guard.Acquire();
  assert(original);
  int writes = 0;
  assert(guard.PublishIfApplicable(original, [&] { ++writes; }));
  now += 100 * ms;
  row.sent = now; row.frame = 1; row.index = 3;
  assert(guard.Accept(row) == md_wla::Result::Accepted);
  assert(!guard.PublishIfApplicable(original, [&] { ++writes; }));
  auto fresh = guard.Acquire();
  assert(fresh);
  assert(guard.PublishIfApplicable(fresh, [&] { ++writes; }));
  guard.Fault("test_stop");
  assert(!guard.PublishIfApplicable(fresh, [&] { ++writes; }));
  assert(writes == 2);
  std::cout << "fresh ticket hold and sticky stop: ok\n";
}
#endif

int main() {
  NoWritesCannotComplete(); TimerCannotProvePose(); MeasuredConvergenceAndBlend();
  InvalidStateFails(); InspectionDoesNotAdvanceRamp();
#ifdef MD_WLA_TEST_GUARD
  CurrentTicketRequired();
#endif
  std::cout << "ALL_STANDING_CHECKS_PASSED\n";
}
