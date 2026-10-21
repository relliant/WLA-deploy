#ifndef MD_WLA_CONTINUOUS_POLICY_HPP
#define MD_WLA_CONTINUOUS_POLICY_HPP
#include <array>
#include <cmath>
#include <optional>
#include <stdexcept>
namespace md_wla {
// Set once by the native argument parser, before any controller/thread exists.
inline bool enable_hands = false;

// Control-thread-only adapter. A source transition creates a new instance of
// SONIC's intentionally one-shot interpolator. Authority/STOP checks stay in
// LocalAuthority; replacing a blend never resets a motion fault.
template<class OneShotBlend>
class RepeatableSourceBlend {
 public:
  template<std::size_t N>
  bool Begin(const std::array<float, N>& origin, double duration) {
    if (!std::isfinite(duration) || duration <= 0)
      throw std::invalid_argument("invalid source blend duration");
    for (const auto value : origin)
      if (!std::isfinite(value)) throw std::invalid_argument("invalid source blend origin");
    blend_.emplace();
    return blend_->Begin(origin, duration);
  }
  template<std::size_t N>
  std::array<float, N> Apply(const std::array<float, N>& target, double dt) {
    return blend_ ? blend_->Apply(target, dt) : target;
  }
  bool Active() const { return blend_ && blend_->Active(); }
  void Cancel() { blend_.reset(); }
 private:
  std::optional<OneShotBlend> blend_;
};
}
#endif
