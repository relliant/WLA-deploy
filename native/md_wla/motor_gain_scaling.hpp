#pragma once

// Per-joint Kp/Kd scaling, ported from the official SONIC v1.1 deployment.
//
// SONIC v1.1 ships with a tested hardware tuning:
//   --motor-kp-scale 4,10=1.5 --motor-kd-scale 4,10=1.5
// Motors 4 and 10 are the left and right ankle pitch. NVIDIA documents the
// stiffer gains as improving whole-body stability and observed wrist tracking,
// so a v1.1 payload running without them is not the configuration that was
// qualified upstream.
//
// This is deliberately a header in the md_wla namespace rather than a copy of
// the vendor's motor_gain_scaling.{hpp,cpp}: the vendored 2026-10-12 baseline
// predates that file, and the generated tree must stay reproducible from that
// payload plus our own patches.
//
// Semantics preserved from the vendor implementation:
//   * the flag value is <motor-list>=<factor>, for example "4,10=1.5";
//   * the motor list is comma separated and each item is a single index or an
//     inclusive range such as "4-10";
//   * the factor is a positive decimal no larger than 4.0, so a typo such as
//     15 instead of 1.5 cannot reach the motors;
//   * the scale multiplies the gains of the command that is actually written,
//     so every source (local standing, Thor token, damping stop) is covered.

#include <array>
#include <cerrno>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <optional>
#include <string>
#include <string_view>

namespace md_wla {

constexpr int kMotorGainCount = 29;
constexpr float kMaxMotorGainScale = 4.0F;

using MotorGainScales = std::array<std::optional<float>, kMotorGainCount>;

inline bool ParseMotorGainFactor(std::string_view text, float& factor, std::string& error) {
  if (text.empty()) {
    error = "empty gain factor";
    return false;
  }
  // A sign, a hexadecimal form or a unit suffix is a typo here, not a gain.
  if (text.find_first_of("+-xXpP") != std::string_view::npos) {
    error = "gain factor must be a positive decimal: '" + std::string(text) + "'";
    return false;
  }
  const std::string buffer(text);
  char* end = nullptr;
  errno = 0;
  const float parsed = std::strtof(buffer.c_str(), &end);
  if (errno == ERANGE || end != buffer.c_str() + buffer.size() || !std::isfinite(parsed)) {
    error = "invalid gain factor: '" + std::string(text) + "'";
    return false;
  }
  if (!(parsed > 0.0F) || parsed > kMaxMotorGainScale) {
    error = "gain factor out of range (0, 4]: '" + std::string(text) + "'";
    return false;
  }
  factor = parsed;
  return true;
}

inline bool ParseMotorIndex(std::string_view text, int& index, std::string& error) {
  if (text.empty()) {
    error = "empty motor index";
    return false;
  }
  for (const char character : text) {
    if (character < '0' || character > '9') {
      error = "invalid motor index '" + std::string(text) + "'";
      return false;
    }
  }
  const long parsed = std::strtol(std::string(text).c_str(), nullptr, 10);
  if (parsed < 0 || parsed >= kMotorGainCount) {
    error = "motor index out of range [0, 28]: '" + std::string(text) + "'";
    return false;
  }
  index = static_cast<int>(parsed);
  return true;
}

inline bool SelectMotorSelector(std::string_view selector, bool* selected, std::string& error) {
  const auto dash = selector.find('-');
  int first = 0;
  int last = 0;
  if (dash == std::string_view::npos) {
    if (!ParseMotorIndex(selector, first, error)) return false;
    last = first;
  } else {
    if (selector.find('-', dash + 1) != std::string_view::npos) {
      error = "invalid motor range '" + std::string(selector) + "'";
      return false;
    }
    if (!ParseMotorIndex(selector.substr(0, dash), first, error) ||
        !ParseMotorIndex(selector.substr(dash + 1), last, error)) {
      return false;
    }
    if (first > last) {
      error = "descending motor range '" + std::string(selector) + "'";
      return false;
    }
  }
  for (int index = first; index <= last; ++index) selected[index] = true;
  return true;
}

// Adds one <motor-list>=<factor> assignment to `scales`. Returns false with a
// message an operator can act on; nothing is modified in that case.
inline bool AddMotorGainScale(std::string_view specification, MotorGainScales& scales,
                              std::string& error) {
  const auto assignment = specification.find('=');
  if (assignment == std::string_view::npos ||
      specification.find('=', assignment + 1) != std::string_view::npos) {
    error = "expected <motor-list>=<factor>, got '" + std::string(specification) + "'";
    return false;
  }
  float factor = 0.0F;
  if (!ParseMotorGainFactor(specification.substr(assignment + 1), factor, error)) return false;

  const std::string_view motor_list = specification.substr(0, assignment);
  std::array<bool, kMotorGainCount> selected{};
  std::size_t offset = 0;
  while (offset <= motor_list.size()) {
    const auto comma = motor_list.find(',', offset);
    const auto selector = motor_list.substr(
        offset, comma == std::string_view::npos ? motor_list.size() - offset : comma - offset);
    if (!SelectMotorSelector(selector, selected.data(), error)) return false;
    if (comma == std::string_view::npos) break;
    offset = comma + 1;
  }
  for (int index = 0; index < kMotorGainCount; ++index) {
    if (selected[index]) scales[static_cast<std::size_t>(index)] = factor;
  }
  return true;
}

inline std::string FormatMotorGainScales(const MotorGainScales& scales) {
  std::string formatted;
  for (int index = 0; index < kMotorGainCount; ++index) {
    const auto& scale = scales[static_cast<std::size_t>(index)];
    if (!scale) continue;
    if (!formatted.empty()) formatted += ',';
    char buffer[32];
    std::snprintf(buffer, sizeof(buffer), "%g", static_cast<double>(*scale));
    formatted += std::to_string(index) + '=' + buffer;
  }
  return formatted;
}

// One gain of the command that is actually written to the robot. A joint with
// no configured factor keeps its built-in value untouched.
inline float ScaledMotorGain(float gain, const MotorGainScales& scales, std::size_t index) {
  if (index >= scales.size() || !scales[index]) return gain;
  return gain * *scales[index];
}

// Whole-array form, kept so a caller that builds all gains at once matches the
// vendor implementation exactly.
inline void ApplyMotorGainScales(const MotorGainScales& kp_scales,
                                 const MotorGainScales& kd_scales, float* kp, float* kd) {
  for (int index = 0; index < kMotorGainCount; ++index) {
    const auto position = static_cast<std::size_t>(index);
    if (kp_scales[position]) kp[index] *= *kp_scales[position];
    if (kd_scales[position]) kd[index] *= *kd_scales[position];
  }
}

}  // namespace md_wla
