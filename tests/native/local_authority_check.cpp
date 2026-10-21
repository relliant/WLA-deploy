#include "local_authority.hpp"
#include "startup_sequence.hpp"
#include "lease_guard.hpp"
#include <cassert>
#include <iostream>

using Authority = md_wla::LocalAuthority;
using Startup = md_wla::StartupSequence;

int main() {
  md_wla::Ns now = md_wla::kSecond;
  md_wla::Guard model("", [&] { return now; }, md_wla::SessionMode::FixedEndpoint);
  model.SetInitialObservationWait(0);
  model.Start();
  Authority local;
  int writes = 0;
  const auto publish_standing = [&] {
    return local.PublishIfAuthorized(Authority::Mode::Standing,
        [] { return std::string{}; }, [&] {
          model.PublishLocalUnlessStopped([&] { ++writes; });
        });
  };
  assert(!publish_standing()); // No motor IO before operator startup.
  Startup startup(false);
  Startup::Inputs input{now, false, false, true, false, ""};
  int queries = 0, releases = 0;
  const auto step = [&] {
    return startup.Step([&] { input.now = now; return input; }, [&] {
      ++queries;
      return Startup::Mode{0, "0", queries == 1 ? "ai" : ""};
    }, [&] { ++releases; return 0; }, [&] {
      return local.AuthorizeStanding([&] { return input.requested && input.lowstate_fresh && !input.stop; });
    });
  };
  assert(step() == Startup::Result::Waiting);
  input.requested = true;
  step(); step(); step();
  now += Startup::kReleaseSettleNs;
  step(); step();
  assert(step() == Startup::Result::Started);
  assert(queries == 2 && releases == 1 && !input.row_current);
  assert(publish_standing() && writes == 1);

  // Model transport failure cannot close or renew independent local authority.
  model.Fault("md_wla_transport_timeout");
  for (int iteration = 0; iteration < 1000; ++iteration) {
    now += 2000000;
    assert(publish_standing());
    assert(!model.Acquire());
  }
  assert(model.FaultReason() == "md_wla_transport_timeout");
  assert(!local.Handover([&] { return bool(model.Acquire()); }));
  assert(local.GetMode() == Authority::Mode::Standing);

  // STOP must still revoke local publication even after an earlier model fault.
  md_wla::Row stop;
  stop.session = std::string(32, 'a'); stop.plan = "stop-plan";
  stop.anchor = now; stop.sent = now;
  stop.expires = now + 3 * md_wla::kSecond; stop.clock_until = now;
  stop.stop = true;
  assert(model.Accept(stop) == md_wla::Result::Fault);
  assert(model.SenderStopRequested());
  const auto writes_before_stop = writes;
  publish_standing();
  assert(writes == writes_before_stop);
  assert(model.FaultReason() == "md_wla_transport_timeout");

  // Model handover permanently retires the local-target path.
  Authority handover;
  assert(handover.AuthorizeStanding([] { return true; }));
  assert(handover.Handover([] { return true; }));
  assert(!handover.PublishIfAuthorized(Authority::Mode::Standing,
      [] { return std::string{}; }, [&] { ++writes; }));
  assert(handover.PublishIfAuthorized(Authority::Mode::Model,
      [] { return std::string{}; }, [&] { ++writes; }));
  handover.Fault("md_wla_transport_timeout");
  assert(!handover.AuthorizeStanding([] { return true; }));
  assert(!handover.Handover([] { return true; }));
  assert(!handover.PublishIfAuthorized(Authority::Mode::Model,
      [] { return std::string{}; }, [&] { ++writes; }));

  // Fresh LowState and fresh local buffer remain mandatory, independently of the network.
  for (const std::string reason : {"md_wla_writer_lowstate_stale", "md_wla_command_buffer_stale",
                                   "md_wla_process_signal", "md_wla_operator_stop_or_source_change"}) {
    Authority failed;
    assert(failed.AuthorizeStanding([] { return true; }));
    assert(!failed.PublishIfAuthorized(Authority::Mode::Standing,
        [&] { return reason; }, [&] { ++writes; }));
    assert(failed.FaultReason() == reason);
    assert(!failed.AuthorizeStanding([] { return true; }));
  }
  std::cout << "LOCAL_AUTHORITY_CHECKS_PASSED\n";
}
