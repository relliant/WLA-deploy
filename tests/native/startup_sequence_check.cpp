// Hardware-free startup sequencing tests; injected RPCs and a controllable clock.
#include "startup_sequence.hpp"
#ifdef MD_WLA_TEST_GUARD
#include "lease_guard.hpp"
#endif
#include <cassert>
#include <functional>
#include <iostream>
#include <stdexcept>

using S = md_wla::StartupSequence;
constexpr S::Time ms = 1000000;

struct Fake {
  S sequence;
  S::Inputs input{1000 * ms, true, false, true, true, ""};
  int queries = 0, releases = 0, commits = 0;
  S::Mode first{0, "0", ""}, confirm{};
  int release_code = 0;
  bool commit_ok = true;
  std::function<void()> after_query, after_release, before_commit;
  S::Result step() {
    return sequence.Step([&] { return input; }, [&] {
      ++queries;
      if (after_query) after_query();
      return queries == 1 ? first : confirm;
    }, [&] {
      ++releases;
      if (after_release) after_release();
      return release_code;
    }, [&] {
      ++commits;
      if (before_commit) before_commit();
      return commit_ok;
    });
  }
};

void MissingRowWaitsBeforeAndAfterQuery() {
  Fake f;
  f.input.requested = false;
  assert(f.step() == S::Result::Waiting && f.queries == 0);
  f.input.requested = true; f.input.row_current = false;
  assert(f.step() == S::Result::Waiting && f.queries == 0);
  f.input.row_current = true;
  assert(f.step() == S::Result::Advanced);
  f.input.row_current = false;
  assert(f.step() == S::Result::Waiting && f.queries == 0);
  f.input.row_current = true;
  f.after_query = [&] { f.input.now += 60 * ms; f.input.row_current = false; };
  assert(f.step() == S::Result::Advanced);
  assert(f.sequence.GetPhase() == S::Phase::Authorize);
  for (int i = 0; i < 20; ++i) assert(f.step() == S::Result::Waiting);
  assert(f.queries == 1 && f.commits == 0 && f.sequence.Fault().empty());
  f.input.row_current = true;
  assert(f.step() == S::Result::Started && f.commits == 1);
  assert(f.step() == S::Result::Started && f.queries == 1 && f.commits == 1);
  std::cout << "row gaps before/after query wait without retry: ok\n";
}

void ReleaseAndConfirmRunOnce() {
  Fake f; f.first.name = "ai";
  f.step(); f.step();
  assert(f.sequence.GetPhase() == S::Phase::Release && f.queries == 1);
  f.input.row_current = false;
  assert(f.step() == S::Result::Waiting && f.releases == 0);
  f.input.row_current = true;
  f.after_release = [&] { f.input.row_current = false; };
  assert(f.step() == S::Result::Advanced && f.releases == 1);
  for (int i = 0; i < 249; ++i) {
    f.input.now += 20 * ms;
    assert(f.step() == S::Result::Waiting);
  }
  f.input.now += 20 * ms;
  assert(f.step() == S::Result::Advanced);
  assert(f.sequence.GetPhase() == S::Phase::Confirm);
  assert(f.step() == S::Result::Waiting && f.queries == 1);
  f.input.row_current = true;
  f.after_query = [&] { f.input.row_current = false; };
  assert(f.step() == S::Result::Advanced && f.queries == 2);
  assert(f.step() == S::Result::Waiting);
  f.input.row_current = true;
  assert(f.step() == S::Result::Started);
  assert(f.releases == 1 && f.queries == 2);
  std::cout << "release settle confirm consumed once across gaps: ok\n";
}

void CommitRaceDoesNotRepeatRpcs() {
  Fake f; f.step(); f.step();
  f.commit_ok = false;
  for (int i = 0; i < 5; ++i) assert(f.step() == S::Result::Waiting);
  assert(f.queries == 1 && f.releases == 0 && f.sequence.Fault().empty());
  f.commit_ok = true;
  assert(f.step() == S::Result::Started && f.commits == 6);
  std::cout << "atomic commit gap waits without rerunning RPCs: ok\n";
}

void SdkErrorsRemainFatal() {
  { Fake f; f.first.code = 3104; f.step();
    f.after_query = [&] { f.input.row_current = false; };
    assert(f.step() == S::Result::Failed);
    assert(f.sequence.Fault() == "md_wla_startup_check_mode_failed");
    assert(f.step() == S::Result::Failed && f.queries == 1); }
  { Fake f; f.first.name = "ai"; f.release_code = 3104; f.step(); f.step();
    f.after_release = [&] { f.input.row_current = false; };
    assert(f.step() == S::Result::Failed && f.releases == 1);
    assert(f.sequence.Fault() == "md_wla_startup_release_mode_failed"); }
  for (bool sdk_error : {false, true}) {
    Fake f; f.first.name = "ai";
    f.confirm = sdk_error ? S::Mode{7, "", ""} : S::Mode{0, "0", "ai"};
    f.step(); f.step(); f.step();
    f.input.now += S::kReleaseSettleNs; f.step();
    assert(f.step() == S::Result::Failed);
    assert(f.sequence.Fault() == "md_wla_startup_release_not_confirmed");
    assert(f.queries == 2 && f.releases == 1 && f.commits == 0);
  }
  std::cout << "SDK query/release/confirm failures stay fatal: ok\n";
}

void PersistentSafetyGates() {
  for (const auto fault : {"md_wla_transport_timeout", "md_wla_plan_expired",
                           "md_wla_clock_mapping_expired", "md_wla_sender_stop"}) {
    Fake f; f.step(); f.step(); f.input.row_current = false; f.input.guard_fault = fault;
    assert(f.step() == S::Result::Failed && f.sequence.Fault() == fault);
    f.input.guard_fault.clear(); f.input.row_current = true;
    assert(f.step() == S::Result::Failed && f.commits == 0);
  }
  { Fake f; f.step(); f.input.lowstate_fresh = false;
    assert(f.step() == S::Result::Failed && f.queries == 0);
    assert(f.sequence.Fault() == "md_wla_startup_lowstate_stale"); }
  { Fake f; f.step(); f.input.stop = true;
    assert(f.step() == S::Result::Failed && f.queries == 0); }
  { Fake f; f.step(); f.input.requested = false;
    assert(f.step() == S::Result::Failed && f.queries == 0); }
  { Fake f; f.step(); f.input.now -= ms;
    assert(f.step() == S::Result::Failed); }
  { Fake f; f.first.name = "ai"; f.step(); f.step(); f.step();
    f.input.lowstate_fresh = false;
    assert(f.step() == S::Result::Failed && f.queries == 1); }
  { Fake f; f.step(); f.after_query = [&] { f.input.stop = true; };
    assert(f.step() == S::Result::Failed && f.commits == 0); }
  { Fake f; f.step(); f.step(); f.before_commit = [&] { f.input.guard_fault = "md_wla_sender_stop"; f.commit_ok = false; };
    assert(f.step() == S::Result::Failed); }
  { Fake f; f.step(); f.after_query = [] { throw std::runtime_error("SDK fault"); };
    assert(f.step() == S::Result::Failed);
    assert(f.step() == S::Result::Failed && f.queries == 1); }
  std::cout << "stop lowstate clock and sticky lease faults remain fatal: ok\n";
}

void ReachPhase(Fake& f, S::Phase phase) {
  f.first.name = "ai";
  for (int i = 0; i < 8; ++i) {
    if (f.sequence.GetPhase() == phase) return;
    if (f.sequence.GetPhase() == S::Phase::Settle) f.input.now += S::kReleaseSettleNs;
    const auto result = f.step();
    assert(result != S::Result::Failed && result != S::Result::Started);
  }
  assert(false && "test did not reach the requested startup phase");
}

void SafetyCheckedAtEveryPhaseAndAfterEveryRpc() {
  for (const auto phase : {S::Phase::Query, S::Phase::Release, S::Phase::Settle,
                           S::Phase::Confirm, S::Phase::Authorize}) {
    for (int cause = 0; cause < 4; ++cause) {
      Fake f; ReachPhase(f, phase);
      const int queries = f.queries, releases = f.releases, commits = f.commits;
      if (cause == 0) f.input.guard_fault = "md_wla_transport_timeout";
      if (cause == 1) f.input.stop = true;
      if (cause == 2) f.input.lowstate_fresh = false;
      if (cause == 3) f.input.requested = false;
      assert(f.step() == S::Result::Failed);
      assert(f.sequence.FailedFrom() == phase);
      assert(f.queries == queries && f.releases == releases && f.commits == commits);
      f.input.guard_fault.clear(); f.input.stop = false;
      f.input.lowstate_fresh = f.input.requested = true;
      assert(f.step() == S::Result::Failed);
      assert(f.sequence.FailedFrom() == phase);
      assert(f.queries == queries && f.releases == releases && f.commits == commits);
    }
  }
  for (const auto phase : {S::Phase::Query, S::Phase::Release, S::Phase::Confirm}) {
    Fake f; ReachPhase(f, phase);
    auto fail_during_rpc = [&] { f.input.guard_fault = "md_wla_sender_stop"; };
    if (phase == S::Phase::Release) f.after_release = fail_during_rpc;
    else f.after_query = fail_during_rpc;
    assert(f.step() == S::Result::Failed);
    assert(f.sequence.Fault() == "md_wla_sender_stop" && f.sequence.FailedFrom() == phase);
    assert(f.sequence.LastRpcReturned());
  }
  std::cout << "all startup phases and post-RPC boundaries preserve safety gates: ok\n";
}

void RpcFailureDiagnosticsSurviveRowGapsAndExceptions() {
  for (const auto phase : {S::Phase::Query, S::Phase::Release, S::Phase::Confirm}) {
    Fake f; ReachPhase(f, phase);
    if (phase == S::Phase::Query) f.first.code = 3104;
    if (phase == S::Phase::Release) f.release_code = 3104;
    if (phase == S::Phase::Confirm) f.confirm.code = 3104;
    auto gap = [&] { f.input.row_current = false; };
    if (phase == S::Phase::Release) f.after_release = gap;
    else f.after_query = gap;
    assert(f.step() == S::Result::Failed);
    assert(f.sequence.FailedFrom() == phase && f.sequence.LastRpcCode() == 3104);
    assert(f.sequence.LastRpcReturned());
    assert(std::string(f.sequence.LastRpc()) == (phase == S::Phase::Release ? "ReleaseMode" : "CheckMode"));
  }
  for (const auto phase : {S::Phase::Query, S::Phase::Release, S::Phase::Confirm}) {
    Fake f; ReachPhase(f, phase);
    auto sdk_throws = [] { throw std::runtime_error("SDK threw instead of returning"); };
    if (phase == S::Phase::Release) f.after_release = sdk_throws;
    else f.after_query = sdk_throws;
    assert(f.step() == S::Result::Failed);
    assert(f.sequence.Fault() == "md_wla_startup_exception");
    assert(f.sequence.FailedFrom() == phase && !f.sequence.LastRpcReturned());
    const int total = f.queries + f.releases;
    assert(f.step() == S::Result::Failed && f.queries + f.releases == total);
  }
  std::cout << "failed RPC phase code and exception provenance remain observable: ok\n";
}

#ifdef MD_WLA_TEST_GUARD
void RealGuardGapAndTransportExpiry() {
  using md_wla::Ns;
  Ns now = 1000 * ms;
  md_wla::Guard guard("", [&] { return now; }, md_wla::SessionMode::FixedEndpoint);
  guard.SetInitialObservationWait(0); guard.Start();
  int frame = 0;
  auto feed = [&] {
    md_wla::Row row;
    row.session = std::string(32, 'a'); row.plan = "plan-" + std::to_string(frame);
    row.anchor = now; row.sent = now; row.expires = now + 3 * md_wla::kSecond;
    row.clock_until = now + 60 * md_wla::kSecond;
    row.frame = frame; row.plan_seq = frame++;
    assert(guard.Accept(row) == md_wla::Result::Accepted);
  };
  feed(); S startup;
  int queries = 0, writes = 0;
  auto snapshot = [&] {
    const bool current = bool(guard.Acquire());
    return S::Inputs{now, true, false, true, current, guard.FaultReason()};
  };
  auto query = [&] { ++queries; now += 70 * ms; return S::Mode{}; };
  auto authorize = [&] {
    auto ticket = guard.Acquire();
    // Simulate the final race between Acquire and atomic commit.
    now += 70 * ms;
    return guard.PublishIfApplicable(ticket, [&] { ++writes; });
  };
  startup.Step(snapshot, query, [] { return 0; }, authorize);
  startup.Step(snapshot, query, [] { return 0; }, authorize);
  assert(guard.GetStatus() == md_wla::Status::NoApplicableRow);
  assert(guard.FaultReason().empty());
  assert(startup.Step(snapshot, query, [] { return 0; }, authorize) == S::Result::Waiting);
  feed();
  assert(startup.Step(snapshot, query, [] { return 0; }, authorize) == S::Result::Waiting);
  assert(writes == 0 && queries == 1 && guard.FaultReason().empty());
  feed();
  auto good_commit = [&] { return guard.PublishIfApplicable(guard.Acquire(), [&] { ++writes; }); };
  assert(startup.Step(snapshot, query, [] { return 0; }, good_commit) == S::Result::Started);
  assert(writes == 1 && queries == 1);

  // A second startup waiting for a row must not revive a timed-out guard.
  S expired; now += 600 * ms;
  assert(expired.Step(snapshot, query, [] { return 0; }, good_commit) == S::Result::Failed);
  assert(expired.Fault() == "md_wla_transport_timeout" && writes == 1);
  std::cout << "real guard gaps wait while transport expiry stays sticky: ok\n";
}
#endif

int main() {
  MissingRowWaitsBeforeAndAfterQuery(); ReleaseAndConfirmRunOnce(); CommitRaceDoesNotRepeatRpcs();
  SdkErrorsRemainFatal(); PersistentSafetyGates();
  SafetyCheckedAtEveryPhaseAndAfterEveryRpc(); RpcFailureDiagnosticsSurviveRowGapsAndExceptions();
#ifdef MD_WLA_TEST_GUARD
  RealGuardGapAndTransportExpiry();
#endif
  std::cout << "ALL_STARTUP_CHECKS_PASSED\n";
}
