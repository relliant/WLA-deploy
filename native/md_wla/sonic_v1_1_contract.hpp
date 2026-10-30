#pragma once

#include <algorithm>
#include <stdexcept>
#include <string>
#include <vector>

namespace md_wla {

constexpr int kSonicV11EncoderInput = 1751;
constexpr int kSonicV11DecoderInput = 994;
constexpr int kSonicV11TokenDimensions = 64;

inline const std::vector<std::string>& SonicV11StandingObservations() {
  static const std::vector<std::string> observations{
      "encoder_mode_4", "motion_joint_positions_10frame_step5",
      "motion_joint_velocities_10frame_step5",
      "motion_anchor_orientation_heading_10frame_step5"};
  return observations;
}

template <typename EncoderConfiguration>
void ValidateSonicV11StandingMode(const EncoderConfiguration& configuration) {
  const auto selected = std::find_if(configuration.encoder_modes.begin(),
      configuration.encoder_modes.end(), [](const auto& mode) { return mode.mode_id == 0; });
  const auto matching_modes = std::count_if(configuration.encoder_modes.begin(),
      configuration.encoder_modes.end(), [](const auto& mode) { return mode.mode_id == 0; });
  if (matching_modes != 1 || selected->name != "g1" ||
      selected->required_observations != SonicV11StandingObservations()) {
    throw std::runtime_error("SONIC v1.1 requires the heading-normalized g1 mode-0 contract");
  }
}

// Called by the no-device check and by the real constructor before any motion.
// Exact ordering matters: equal vector widths do not imply equal model inputs.
// v1.1 changed the encoder input from 1762 to 1751 by replacing the plain
// anchor orientation with the robot-heading-normalized variant.
template <typename ObservationList, typename EncoderConfiguration>
void ValidateSonicV11ObservationConfig(const ObservationList& observations,
                                       const EncoderConfiguration& encoder) {
  const std::vector<std::string> expected_policy{
      "token_state", "his_base_angular_velocity_10frame_step1",
      "his_body_joint_positions_10frame_step1", "his_body_joint_velocities_10frame_step1",
      "his_last_actions_10frame_step1", "his_gravity_dir_10frame_step1"};
  const std::vector<std::string> expected_encoder{
      "encoder_mode_4", "motion_joint_positions_10frame_step5",
      "motion_joint_velocities_10frame_step5", "motion_anchor_orientation_heading_10frame_step5",
      "motion_anchor_orientation_heading", "motion_joint_positions_lowerbody_10frame_step5",
      "motion_joint_velocities_lowerbody_10frame_step5", "vr_3point_local_target",
      "vr_3point_local_orn_target", "smpl_joints_10frame_step1",
      "smpl_anchor_orientation_heading_10frame_step1", "motion_joint_positions_wrists_10frame_step1"};
  const auto enabled_names = [](const auto& list) {
    std::vector<std::string> names;
    for (const auto& observation : list) {
      if (observation.enabled) names.push_back(observation.name);
    }
    return names;
  };
  if (encoder.dimension != kSonicV11TokenDimensions || encoder.use_fp16 ||
      enabled_names(observations) != expected_policy ||
      enabled_names(encoder.encoder_observations) != expected_encoder) {
    throw std::runtime_error("SONIC v1.1 observation configuration mismatch");
  }
  ValidateSonicV11StandingMode(encoder);
}

}  // namespace md_wla
