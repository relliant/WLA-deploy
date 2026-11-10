#pragma once

#include <algorithm>
#include <array>
#include <cmath>
#include <cstddef>

namespace md_wla {

// Control-thread-only local-to-Thor offset handover. It changes only the first
// BaseJoints targets; all other joints and steady-state commands pass through.
template <std::size_t N, std::size_t BaseJoints = 15>
class SourceHandover {
 public:
  using Pose = std::array<float, N>;
  static_assert(BaseJoints <= N, "source handover range exceeds pose width");

  bool Begin(const Pose& origin, const Pose& first_live, double duration_seconds) {
    if (!std::isfinite(duration_seconds) || duration_seconds <= 0.0 ||
        !Finite(origin) || !Finite(first_live)) {
      Cancel();
      return false;
    }
    first_origin_ = origin;
    for (std::size_t joint = 0; joint < BaseJoints; ++joint) {
      delta0_[joint] = static_cast<double>(first_live[joint]) - origin[joint];
      if (!std::isfinite(delta0_[joint])) {
        Cancel();
        return false;
      }
    }
    duration_seconds_ = duration_seconds;
    elapsed_seconds_ = 0.0;
    active_ = true;
    return true;
  }

  Pose Apply(const Pose& live, double dt_seconds) {
    if (!active_) return live;
    if (!Finite(live) || !std::isfinite(dt_seconds) || dt_seconds < 0.0) {
      Cancel();
      return live;
    }
    const double phase = std::clamp(elapsed_seconds_ / duration_seconds_, 0.0, 1.0);
    const double alpha = phase * phase * (3.0 - 2.0 * phase);
    Pose output = live;
    for (std::size_t joint = 0; joint < BaseJoints; ++joint)
      output[joint] = phase <= 0.0
          ? first_origin_[joint]
          : static_cast<float>(live[joint] - (1.0 - alpha) * delta0_[joint]);
    if (phase >= 1.0) {
      active_ = false;
      return live;  // exact terminal endpoint
    }
    elapsed_seconds_ = std::min(duration_seconds_, elapsed_seconds_ + dt_seconds);
    return output;
  }

  void Cancel() {
    active_ = false;
    duration_seconds_ = 0.0;
    elapsed_seconds_ = 0.0;
    delta0_.fill(0.0);
    first_origin_.fill(0.0F);
  }

  bool Active() const { return active_; }

 private:
  static bool Finite(const Pose& pose) {
    return std::all_of(pose.begin(), pose.end(),
                       [](float value) { return std::isfinite(value); });
  }

  std::array<double, N> delta0_{};
  Pose first_origin_{};
  double duration_seconds_ = 0.0;
  double elapsed_seconds_ = 0.0;
  bool active_ = false;
};

}  // namespace md_wla
