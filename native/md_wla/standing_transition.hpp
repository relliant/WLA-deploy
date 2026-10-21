#ifndef MD_WLA_STANDING_TRANSITION_HPP
#define MD_WLA_STANDING_TRANSITION_HPP

#include <algorithm>
#include <array>
#include <cmath>
#include <cstdint>
#include <stdexcept>

namespace md_wla {

// Joint-space bring-up limits, not a balance policy or a physical-standing proof.
// These bounds need on-site qualification with the robot supported.
constexpr std::int64_t kStandRampNs = 3000000000LL;
constexpr std::int64_t kStandSettleNs = 500000000LL;
constexpr std::int64_t kStandTimeoutNs = 15000000000LL;
constexpr std::int64_t kStandWriteFreshNs = 150000000LL;
constexpr float kStandPositionTolerance = 0.12F;
constexpr float kStandVelocityTolerance = 0.30F;
constexpr std::int64_t kModelBlendNs = 2000000000LL;
constexpr float kModelTransitionMaxVelocity = 0.5F;  // rad/s, per joint

template<std::size_t N> class StandingTransition {
 public:
  using Pose = std::array<float, N>;
  struct Step { Pose target; bool ready; float position_error; float velocity; };
  struct Progress {
    bool begun;
    std::int64_t wall_elapsed_ns;
    std::int64_t ramp_elapsed_ns;
    std::int64_t stable_elapsed_ns;
    Pose last_prepared_target;
  };

  // Inspection never advances the ramp or grants readiness, including on timeout.
  Progress Inspect(std::int64_t now) const {
    return {begun_, begun_ && now >= start_ ? now - start_ : 0, elapsed_,
            stable_since_ >= 0 && now >= stable_since_ ? now - stable_since_ : 0,
            last_prepared_target_};
  }

  Step Prepare(std::int64_t now, const Pose& measured, const Pose& velocity,
               const Pose& goal, std::int64_t last_written_ns) {
    Validate(measured); Validate(velocity); Validate(goal);
    if (!begun_) {
      if (now < 0) throw std::invalid_argument("negative stand clock");
      begun_ = true; start_ = previous_ = now; origin_ = measured;
    }
    if (now < previous_) throw std::invalid_argument("stand clock regressed");
    if (now - start_ >= kStandTimeoutNs && !ever_ready_)
      throw std::runtime_error("stand convergence timeout");
    const auto dt = std::min<std::int64_t>(now - previous_, 50000000LL);
    const bool fresh = last_written_ns > 0 && last_written_ns <= now &&
                       now - last_written_ns < kStandWriteFreshNs;
    // A timer alone must never claim a ramp was executed. Advance only after
    // observing a new successful precontrol DDS write, with no catch-up jump.
    if (fresh && last_written_ns > consumed_write_) {
      elapsed_ = std::min(kStandRampNs, elapsed_ + dt);
      consumed_write_ = last_written_ns;
    }
    previous_ = now;
    const float t = static_cast<float>(elapsed_) / kStandRampNs;
    const float a = t * t * (3.0F - 2.0F * t);
    Step result{};
    for (std::size_t i = 0; i < N; ++i) {
      result.target[i] = origin_[i] + (goal[i] - origin_[i]) * a;
      result.position_error = std::max(result.position_error, std::abs(goal[i] - measured[i]));
      result.velocity = std::max(result.velocity, std::abs(velocity[i]));
    }
    const bool converged = fresh && elapsed_ == kStandRampNs &&
        result.position_error <= kStandPositionTolerance && result.velocity <= kStandVelocityTolerance;
    if (!converged) stable_since_ = -1;
    else if (stable_since_ < 0) stable_since_ = now;
    result.ready = converged && now - stable_since_ >= kStandSettleNs;
    ever_ready_ = ever_ready_ || result.ready;
    last_prepared_target_ = result.target;
    return result;
  }

  void BeginHandover(std::int64_t now, const Pose& last_written_target) {
    Validate(last_written_target);
    if (!ever_ready_ || blending_) throw std::logic_error("handover before measured stand readiness");
    blending_ = true; blend_start_ = blend_previous_ = now;
    blend_origin_ = last_output_ = last_written_target;
  }

  Pose Blend(std::int64_t now, const Pose& desired) {
    Validate(desired);
    if (!blending_) throw std::logic_error("handover not started");
    if (now < blend_previous_) throw std::invalid_argument("blend clock regressed");
    const float dt = static_cast<float>(std::min<std::int64_t>(now - blend_previous_, 50000000LL)) / 1e9F;
    const float t = std::min(1.0F, static_cast<float>(now - blend_start_) / kModelBlendNs);
    const float a = t * t * (3.0F - 2.0F * t);
    bool limited = false;
    Pose out{};
    for (std::size_t i = 0; i < N; ++i) {
      const float target = blend_origin_[i] + a * (desired[i] - blend_origin_[i]);
      const float delta = target - last_output_[i];
      const float bound = kModelTransitionMaxVelocity * dt;
      limited = limited || std::abs(delta) > bound;
      out[i] = last_output_[i] + std::clamp(delta, -bound, bound);
    }
    blend_previous_ = now; last_output_ = out;
    blend_complete_ = t == 1.0F && !limited;
    return out;
  }

  bool BlendComplete() const { return blend_complete_; }

 private:
  static void Validate(const Pose& pose) {
    for (float value : pose)
      if (!std::isfinite(value)) throw std::invalid_argument("non-finite joint state/target");
  }
  bool begun_ = false, ever_ready_ = false, blending_ = false, blend_complete_ = false;
  std::int64_t start_ = 0, previous_ = 0, elapsed_ = 0, consumed_write_ = 0, stable_since_ = -1;
  std::int64_t blend_start_ = 0, blend_previous_ = 0;
  Pose origin_{}, blend_origin_{}, last_output_{}, last_prepared_target_{};
};

}  // namespace md_wla
#endif
