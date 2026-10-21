#ifndef MD_WLA_LOCAL_AUTHORITY_HPP
#define MD_WLA_LOCAL_AUTHORITY_HPP

#include <mutex>
#include <string>

namespace md_wla {

// Independent of the model lease: only operator-authorized, freshly generated
// local standing targets use Standing. Model targets never enter that path.
// Callbacks must not reenter this object. Lock order is authority -> model guard.
class LocalAuthority {
 public:
  enum class Mode { Idle, Standing, Model, Fault };

  Mode GetMode() const {
    std::lock_guard<std::mutex> lock(mutex_);
    return mode_;
  }
  std::string FaultReason() const {
    std::lock_guard<std::mutex> lock(mutex_);
    return fault_;
  }
  void Fault(const std::string& reason) {
    std::lock_guard<std::mutex> lock(mutex_);
    FailLocked(reason);
  }

  // Commit rechecks operator permission, signal and LowState at the boundary.
  template<class Commit> bool AuthorizeStanding(Commit commit) {
    std::lock_guard<std::mutex> lock(mutex_);
    if (mode_ != Mode::Idle || !commit()) return false;
    mode_ = Mode::Standing;
    return true;
  }

  // Commit must validate a current model ticket and measured standing readiness.
  // Once handed over there is no automatic fallback to Standing or fault reset.
  template<class Commit> bool Handover(Commit commit) {
    std::lock_guard<std::mutex> lock(mutex_);
    if (mode_ != Mode::Standing || !commit()) return false;
    mode_ = Mode::Model;
    return true;
  }

  // Only the running model source can return to local control. Fault is never reset.
  template<class Commit> bool ReturnToStanding(Commit commit) {
    std::lock_guard<std::mutex> lock(mutex_);
    if (mode_ != Mode::Model || !commit()) return false;
    mode_ = Mode::Standing;
    return true;
  }

  template<class Validate, class Publish>
  bool PublishIfAuthorized(Mode expected, Validate validate, Publish publish) {
    std::lock_guard<std::mutex> lock(mutex_);
    if ((expected != Mode::Standing && expected != Mode::Model) || mode_ != expected)
      return false;
    const std::string failure = validate();
    if (!failure.empty()) { FailLocked(failure); return false; }
    publish();
    return true;
  }

 private:
  void FailLocked(const std::string& reason) {
    if (fault_.empty()) fault_ = reason.empty() ? "md_wla_local_unspecified_fault" : reason;
    mode_ = Mode::Fault;
  }
  mutable std::mutex mutex_;
  Mode mode_ = Mode::Idle;
  std::string fault_;
};
}  // namespace md_wla
#endif
