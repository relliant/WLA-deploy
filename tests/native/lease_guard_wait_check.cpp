// Local behaviour check for the r6 observation-bootstrap deadline.
//
// The deadline used to be a hard-coded 300 s: a receiver whose sender was not up
// yet faulted md_wla_initial_observation_wait_timeout and exited cleanly, which
// looked like a spontaneous stop. r6 makes it an explicit deployment value where
// 0 means "wait indefinitely". The safety-relevant properties are that waiting
// longer never authorizes anything, that an explicit bound still fails closed,
// and that a faulted session never revives. This program asserts those directly
// against the real header; tests/native/test_lease_guard_wait.py compiles it.
#include <cassert>
#include <functional>
#include <iostream>
#include <string>

#include "lease_guard.hpp"

using md_wla::Guard;
using md_wla::Ns;
using md_wla::Row;

static const Ns kS = md_wla::kSecond;

// std::function copies its target, so the injected clock must sample live state
// through a by-reference lambda; storing the functor itself freezes the clock.
struct FakeClock {
  Ns now = 1000 * kS;
  std::function<Ns()> fn() { return [this] { return now; }; }
  void advance(Ns ns) { now += ns; }
};

static Row MakeRow(Ns anchor, Ns uncertainty = 1000000) {
  Row row;
  row.session = std::string(32, 'a');
  row.plan = "plan-0";
  row.frame = 0;
  row.plan_seq = 0;
  row.anchor = anchor;
  row.sent = anchor;
  row.uncertainty = uncertainty;
  row.expires = anchor + 3 * kS - uncertainty;
  row.clock_until = anchor + 60 * kS;
  row.index = 0;
  row.stop = false;
  return row;
}

int main() {
  // 1. A receiver that never sets a value keeps the historical 300 s fail-closed
  //    deadline, so an unattended un-fed controller still ends by itself.
  {
    FakeClock clock;
    Guard guard("", clock.fn(), md_wla::SessionMode::FixedEndpoint);
    guard.Start();
    clock.advance(299 * kS);
    assert(guard.GetStatus() == md_wla::Status::Waiting);
    assert(guard.FaultReason().empty());
    clock.advance(2 * kS);
    assert(guard.GetStatus() == md_wla::Status::Fault);
    assert(guard.FaultReason() == "md_wla_initial_observation_wait_timeout");
    std::cout << "1 default_bootstrap_deadline_fails_closed: ok\n";
  }
  // 2. Zero waits indefinitely, and waiting never mints a ticket by itself.
  {
    FakeClock clock;
    Guard guard("", clock.fn(), md_wla::SessionMode::FixedEndpoint);
    guard.SetInitialObservationWait(0);
    assert(guard.InitialObservationWait() == 0);
    guard.Start();
    for (int hour = 0; hour < 120; ++hour) {
      clock.advance(300 * kS);
      assert(guard.FaultReason().empty());
      assert(guard.GetStatus() == md_wla::Status::Waiting);
      assert(guard.Acquire() == nullptr);
    }
    std::cout << "2 zero_waits_ten_hours_without_fault: ok\n";
  }
  // 3. A late but valid row is admitted with unchanged admission semantics.
  {
    FakeClock clock;
    Guard guard("", clock.fn(), md_wla::SessionMode::FixedEndpoint);
    guard.SetInitialObservationWait(0);
    guard.Start();
    clock.advance(3600 * kS);
    const Row row = MakeRow(clock.now);
    clock.advance(2 * 1000000);  // applicable only after its own uncertainty
    assert(guard.Accept(row) == md_wla::Result::Accepted);
    assert(guard.GetStatus() == md_wla::Status::Applicable);
    assert(guard.Acquire() != nullptr);
    std::cout << "3 late_valid_row_still_admitted: ok\n";
  }
  // 4. With an explicit bound, a row after the deadline cannot revive the session.
  {
    FakeClock clock;
    Guard guard("", clock.fn(), md_wla::SessionMode::FixedEndpoint);
    guard.SetInitialObservationWait(60 * kS);
    guard.Start();
    const Row row = MakeRow(clock.now);
    clock.advance(61 * kS);
    assert(guard.GetStatus() == md_wla::Status::Fault);
    assert(guard.Accept(row) == md_wla::Result::Fault);
    assert(guard.Acquire() == nullptr);
    std::cout << "4 bounded_deadline_has_no_revival: ok\n";
  }
  // 5. The value is fixed once the receiver is armed: this is not a rearm.
  {
    FakeClock clock;
    Guard guard("", clock.fn(), md_wla::SessionMode::FixedEndpoint);
    guard.Start();
    bool threw = false;
    try {
      guard.SetInitialObservationWait(0);
    } catch (const std::logic_error&) {
      threw = true;
    }
    assert(threw);
    assert(guard.InitialObservationWait() == md_wla::kInitialObservationWait);
    std::cout << "5 wait_is_immutable_after_arm: ok\n";
  }
  // 6. The data path's peer address is configuration; refusing names is not.
  {
    for (const char* good : {"192.168.103.188", "10.42.0.2", "127.0.0.1", "172.16.9.201"})
      assert(md_wla::ValidIpv4Literal(good));
    for (const char* bad : {"", "robot", "robot.local", "192.168.103", "192.168.103.74.1",
                            "0.0.0.0", "255.255.255.255", "192.168.103.256", "192.168.103.074",
                            " 10.0.0.1", "10.0.0.1 ", "10.0.0.-1", "10.0.0.1:5556"})
      assert(!md_wla::ValidIpv4Literal(bad));
    std::cout << "6 ipv4_literal_is_explicit_not_a_name: ok\n";
  }
  std::cout << "ALL_GUARD_CHECKS_PASSED\n";
  return 0;
}
