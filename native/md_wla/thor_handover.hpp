#ifndef MD_WLA_THOR_HANDOVER_HPP
#define MD_WLA_THOR_HANDOVER_HPP

#include "lease_guard.hpp"
#include "local_authority.hpp"

namespace md_wla {
// One press is one attempt. Missing/stale rows or lost readiness never queue
// intent for a later packet; model fault/reset rules remain owned by Guard.
class ThorHandover {
 public:
  enum class Result { NoRequest, NotReady, NoRow, CommitRejected, Committed };
  template<class Commit>
  Result Try(std::uint64_t press, bool ready, LocalAuthority& authority, Guard& guard, Commit commit) {
    if (press <= consumed_) return Result::NoRequest;
    consumed_ = press;
    if (!ready || authority.GetMode() != LocalAuthority::Mode::Standing) return Result::NotReady;
    const auto row = guard.Acquire();
    if (!row) return Result::NoRow;
    bool committed = false;
    const bool transferred = authority.Handover([&] {
      guard.PublishIfApplicable(row, [&] { committed = commit(); });
      return committed;
    });
    return transferred ? Result::Committed : Result::CommitRejected;
  }
 private:
  std::uint64_t consumed_ = 0;
};
}  // namespace md_wla
#endif
