#pragma once

#include <array>
#include <cmath>
#include <optional>

namespace md_wla {

// G1 motor order: 0..14 legs/waist, 15..28 left/right arms including wrists.
// Only arm positions are held; the standing policy still controls the base.
class ArmPause {
 public:
  using Pose = std::array<float, 29>;
  bool Capture(const Pose& measured) {
    for (const auto value : measured)
      if (!std::isfinite(value)) return false;
    if (!pose_) pose_ = measured;
    return true;
  }
  bool Active() const { return pose_.has_value(); }
  const Pose& Measured() const { return pose_.value(); }
  void Reset() { pose_.reset(); }
  Pose Apply(Pose target) const {
    if (pose_)
      for (int joint = 15; joint < 29; ++joint) target[joint] = (*pose_)[joint];
    return target;
  }

 private:
  std::optional<Pose> pose_;
};

}  // namespace md_wla
