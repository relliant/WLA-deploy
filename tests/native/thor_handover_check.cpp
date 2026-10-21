#include "thor_handover.hpp"
#include <cassert>
#include <iostream>

using Handover = md_wla::ThorHandover;
using Authority = md_wla::LocalAuthority;

int main() {
  md_wla::Ns now = 1000000000;
  md_wla::Guard guard("", [&] { return now; }, md_wla::SessionMode::FixedEndpoint);
  guard.SetInitialObservationWait(0); guard.Start();
  Authority authority;
  assert(authority.AuthorizeStanding([] { return true; }));
  Handover handover;
  int commits = 0;
  const auto commit = [&] { ++commits; return true; };
  assert(handover.Try(0, true, authority, guard, commit) == Handover::Result::NoRequest);
  assert(handover.Try(1, false, authority, guard, commit) == Handover::Result::NotReady);
  assert(handover.Try(1, true, authority, guard, commit) == Handover::Result::NoRequest);
  assert(handover.Try(2, true, authority, guard, commit) == Handover::Result::NoRow);
  md_wla::Row row;
  row.session = std::string(32, 'a'); row.plan = "live-plan";
  now += 10000000;
  row.anchor = now; row.sent = now; row.expires = now + 3 * md_wla::kSecond;
  row.clock_until = now + 60 * md_wla::kSecond;
  assert(guard.Accept(row) == md_wla::Result::Accepted);
  assert(handover.Try(2, true, authority, guard, commit) == Handover::Result::NoRequest);
  assert(handover.Try(3, true, authority, guard, [] { return false; }) == Handover::Result::CommitRejected);
  assert(handover.Try(3, true, authority, guard, commit) == Handover::Result::NoRequest);
  assert(authority.GetMode() == Authority::Mode::Standing && commits == 0);
  assert(handover.Try(4, true, authority, guard, commit) == Handover::Result::Committed);
  assert(authority.GetMode() == Authority::Mode::Model && commits == 1);
  assert(handover.Try(5, true, authority, guard, commit) == Handover::Result::NotReady);

  // Inference must retain the original ticket through buffer and DDS publication.
  const auto original = guard.Acquire();
  int writes = 0;
  assert(guard.PublishIfApplicable(original, [&] { ++writes; }));
  now += 60000000;
  row.frame = 1; row.index = 1; row.sent = now;
  assert(guard.Accept(row) == md_wla::Result::Accepted);
  assert(!guard.PublishIfApplicable(original, [&] { ++writes; }));
  assert(guard.PublishIfApplicable(guard.Acquire(), [&] { ++writes; }));
  now += 500000000;
  assert(guard.FaultReason() == "md_wla_transport_timeout");
  assert(!guard.Acquire());
  authority.Fault(guard.FaultReason());
  assert(!authority.AuthorizeStanding([] { return true; }));
  assert(handover.Try(6, true, authority, guard, commit) == Handover::Result::NotReady);
  assert(writes == 2 && commits == 1);

  // Explicit STOP remains effective before handover and cannot be rearmed.
  md_wla::Guard stopped("", [&] { return now; }, md_wla::SessionMode::FixedEndpoint);
  stopped.Start();
  row.stop = true; row.frame = 2;
  assert(stopped.Accept(row) == md_wla::Result::Fault);
  Authority standing;
  assert(standing.AuthorizeStanding([] { return true; }));
  Handover refused;
  assert(refused.Try(1, true, standing, stopped, commit) == Handover::Result::NoRow);
  assert(commits == 1);
  std::cout << "THOR_HANDOVER_CHECKS_PASSED\n";
}
