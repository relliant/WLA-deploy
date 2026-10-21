#ifndef MD_WLA_STATIONARY_REFERENCE_HPP
#define MD_WLA_STATIONARY_REFERENCE_HPP

#include <array>
#include <cmath>
#include <stdexcept>

namespace md_wla {
// Commanded reference, NOT a sensor sample or a claim that the robot is standing.
// SONIC g1 mode uses absolute policy-order joint angles and base orientation;
// root height/body positions are not inputs to that mode.
template<std::size_t Count>
std::array<double, Count> MakeStationaryJointReference(
    const std::array<double, Count>& hardware_angles,
    const std::array<int, Count>& policy_to_hardware) {
  std::array<bool, Count> visited{};
  std::array<double, Count> reference{};
  for (std::size_t joint = 0; joint < Count; ++joint) {
    const int hardware_joint = policy_to_hardware[joint];
    if (hardware_joint < 0 || static_cast<std::size_t>(hardware_joint) >= Count ||
        visited[hardware_joint] || !std::isfinite(hardware_angles[hardware_joint]))
      throw std::invalid_argument("invalid stationary reference joint mapping");
    visited[hardware_joint] = true;
    reference[joint] = hardware_angles[hardware_joint];
  }
  return reference;
}
}  // namespace md_wla
#endif
