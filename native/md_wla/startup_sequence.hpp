#ifndef MD_WLA_STARTUP_SEQUENCE_HPP
#define MD_WLA_STARTUP_SEQUENCE_HPP

#include <cstdint>
#include <string>
#include <utility>

namespace md_wla {

// Startup-thread-only state. This never owns/renews a row and never authorizes
// motor IO itself. The final callback MUST atomically validate its authority:
// a current model ticket for legacy mode, or independent local standing permission.
class StartupSequence {
 public:
  explicit StartupSequence(bool requires_model_row = true)
      : requires_model_row_(requires_model_row) {}
  using Time = std::int64_t;
  static constexpr Time kReleaseSettleNs = 5000000000LL;
  enum class Phase { AwaitRequest, Query, Release, Settle, Confirm, Authorize, Started, Failed };
  enum class Result { Waiting, Advanced, Started, Failed };
  struct Inputs {
    Time now = 0;
    bool requested = false;
    bool stop = false;
    bool lowstate_fresh = false;
    bool row_current = false;
    std::string guard_fault;
  };
  struct Mode { int code = 0; std::string form, name; };

  Phase GetPhase() const { return phase_; }
  Phase FailedFrom() const { return failed_from_; }
  const std::string& Fault() const { return fault_; }
  const char* WaitReason() const { return wait_; }
  const Mode& LastMode() const { return mode_; }
  const char* LastRpc() const { return last_rpc_; }
  int LastRpcCode() const { return last_rpc_code_; }
  bool LastRpcReturned() const { return last_rpc_returned_; }
  static const char* Name(Phase phase) {
    switch (phase) {
      case Phase::AwaitRequest: return "await_request";
      case Phase::Query: return "query";
      case Phase::Release: return "release";
      case Phase::Settle: return "settle";
      case Phase::Confirm: return "confirm";
      case Phase::Authorize: return "authorize";
      case Phase::Started: return "started";
      case Phase::Failed: return "failed";
    }
    return "invalid";
  }

  // At most one SDK call per Step, each phase consumed once. In particular an
  // inter-row gap AFTER a successful RPC does not repeat that RPC on the next
  // step. Persistent safety conditions are sampled before and after every call;
  // a missing current row is a wait, never a lease renewal or an authorization.
  template<class Snapshot, class Query, class Release, class Authorize>
  Result Step(Snapshot snapshot, Query query, Release release, Authorize authorize) {
    try { return StepImpl(snapshot, query, release, authorize); }
    catch (...) { return Fail("md_wla_startup_exception"); }
  }

 private:
  template<class Snapshot, class Query, class Release, class Authorize>
  Result StepImpl(Snapshot snapshot, Query query, Release release, Authorize authorize) {
    if (phase_ == Phase::Failed) return Result::Failed;
    if (phase_ == Phase::Started) return Result::Started;
    auto input = snapshot();
    if (!Check(input)) return Result::Failed;
    if (phase_ == Phase::AwaitRequest) {
      if (!input.requested) return Wait("operator_start");
      if (requires_model_row_ && !input.row_current) return Wait("no_current_row");
      phase_ = Phase::Query;
      return Advance();
    }
    if (phase_ == Phase::Settle) {
      if (input.now - settle_started_ < kReleaseSettleNs) return Wait("release_settle");
      phase_ = Phase::Confirm;
      return Advance();
    }
    if (requires_model_row_ && !input.row_current) return Wait("no_current_row");
    if (phase_ == Phase::Query) {
      BeginRpc("CheckMode");
      mode_ = query();
      EndRpc(mode_.code);
      input = snapshot();
      if (!Check(input)) return Result::Failed;
      if (mode_.code != 0) return Fail("md_wla_startup_check_mode_failed");
      phase_ = mode_.name.empty() ? Phase::Authorize : Phase::Release;
      return Advance();
    }
    if (phase_ == Phase::Release) {
      BeginRpc("ReleaseMode");
      const auto code = release();
      EndRpc(code);
      input = snapshot();
      if (!Check(input)) return Result::Failed;
      if (code != 0) return Fail("md_wla_startup_release_mode_failed");
      settle_started_ = input.now;
      phase_ = Phase::Settle;
      return Advance();
    }
    if (phase_ == Phase::Confirm) {
      BeginRpc("CheckMode");
      mode_ = query();
      EndRpc(mode_.code);
      input = snapshot();
      if (!Check(input)) return Result::Failed;
      if (mode_.code != 0 || !mode_.name.empty())
        return Fail("md_wla_startup_release_not_confirmed");
      phase_ = Phase::Authorize;
      return Advance();
    }
    // A false commit can mean that the ticket expired or was superseded between
    // Acquire() and PublishIfApplicable(). Re-check the persistent gates, then
    // wait for a new ticket; no RPC is run again and no old ticket is re-stamped.
    const bool committed = authorize();
    input = snapshot();
    if (!Check(input)) return Result::Failed;
    if (!committed) return Wait(requires_model_row_ ? "current_row_commit_pending" : "local_commit_pending");
    phase_ = Phase::Started;
    wait_ = "none";
    return Result::Started;
  }

  void BeginRpc(const char* name) {
    last_rpc_ = name; last_rpc_returned_ = false; last_rpc_code_ = 0;
  }
  void EndRpc(int code) { last_rpc_code_ = code; last_rpc_returned_ = true; }
  Result Wait(const char* reason) { wait_ = reason; return Result::Waiting; }
  Result Advance() { wait_ = "none"; return Result::Advanced; }
  Result Fail(std::string reason) {
    if (phase_ != Phase::Failed) failed_from_ = phase_;
    phase_ = Phase::Failed;
    if (fault_.empty()) fault_ = std::move(reason);
    wait_ = "none";
    return Result::Failed;
  }
  bool Check(const Inputs& input) {
    // Guard reports its own sticky transport/plan/clock/STOP fault first. Never
    // replace that with a generic startup error or revive a failed sequence.
    if (!input.guard_fault.empty()) { Fail(input.guard_fault); return false; }
    if (input.now < 0 || (have_time_ && input.now < previous_)) {
      Fail("md_wla_startup_clock_regression"); return false;
    }
    previous_ = input.now; have_time_ = true;
    if (input.stop) { Fail("md_wla_startup_stop_requested"); return false; }
    if (phase_ != Phase::AwaitRequest && !input.requested) {
      Fail("md_wla_startup_operator_cancelled"); return false;
    }
    if (input.requested && !input.lowstate_fresh) {
      Fail("md_wla_startup_lowstate_stale"); return false;
    }
    return true;
  }
  Phase phase_ = Phase::AwaitRequest, failed_from_ = Phase::AwaitRequest;
  const bool requires_model_row_;
  Mode mode_{};
  const char* last_rpc_ = "none";
  int last_rpc_code_ = 0;
  bool last_rpc_returned_ = false;
  std::string fault_;
  const char* wait_ = "operator_start";
  Time previous_ = 0, settle_started_ = 0;
  bool have_time_ = false;
};

}  // namespace md_wla
#endif
