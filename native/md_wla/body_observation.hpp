#ifndef MD_WLA_BODY_OBSERVATION_HPP
#define MD_WLA_BODY_OBSERVATION_HPP
#include "lease_guard.hpp"

namespace md_wla {
// Hardware order, absolute radians. No policy-order permutation/default offset,
// command targets, hand placeholders, or decoder-history updates enter this path.
inline const std::array<std::string, 29>& BodyJointNames() {
  static const std::array<std::string, 29> names{{
    "left_hip_pitch_joint", "left_hip_roll_joint", "left_hip_yaw_joint",
    "left_knee_joint", "left_ankle_pitch_joint", "left_ankle_roll_joint",
    "right_hip_pitch_joint", "right_hip_roll_joint", "right_hip_yaw_joint",
    "right_knee_joint", "right_ankle_pitch_joint", "right_ankle_roll_joint",
    "waist_yaw_joint", "waist_roll_joint", "waist_pitch_joint",
    "left_shoulder_pitch_joint", "left_shoulder_roll_joint", "left_shoulder_yaw_joint",
    "left_elbow_joint", "left_wrist_roll_joint", "left_wrist_pitch_joint", "left_wrist_yaw_joint",
    "right_shoulder_pitch_joint", "right_shoulder_roll_joint", "right_shoulder_yaw_joint",
    "right_elbow_joint", "right_wrist_roll_joint", "right_wrist_pitch_joint", "right_wrist_yaw_joint"
  }};
  return names;
}

class BodyObservation {
 public:
  // The timestamp is the robot-side DDS receipt, NOT a claimed sensor capture
  // time or ROS timestamp. Mapping to Thor must account for this limitation.
  template<class LowState>
  nlohmann::json Sample(const LowState& state, Ns received_ns, Ns now_ns,
                        const std::string& session, const std::string& controller_boot_id) {
    if (received_ns <= 0 || received_ns <= last_received_ns_ || now_ns < received_ns ||
        now_ns - received_ns >= kTransport) return nullptr;
    std::array<double, 29> q{}, dq{};
    std::array<double, 4> base_quat{};
    for (std::size_t i = 0; i < base_quat.size(); ++i)
      base_quat[i] = state.imu_state().quaternion().at(i);
    const double norm = std::sqrt(base_quat[0] * base_quat[0] + base_quat[1] * base_quat[1] +
                                  base_quat[2] * base_quat[2] + base_quat[3] * base_quat[3]);
    const double w = base_quat[0] / norm, x = base_quat[1] / norm;
    const double y = base_quat[2] / norm, z = base_quat[3] / norm;
    // Exact scalar-first equivalent of SONIC compute_projected_gravity:
    // inverse(base_quat) rotates world gravity [0, 0, -1] into body frame.
    const std::array<double, 3> projected_gravity{{
        2.0 * (w * y - x * z), -2.0 * (w * x + y * z),
        2.0 * (x * x + y * y) - 1.0}};
    for (std::size_t i = 0; i < q.size(); ++i) {
      q[i] = state.motor_state().at(i).q();
      dq[i] = state.motor_state().at(i).dq();
      if (!std::isfinite(q[i]) || !std::isfinite(dq[i])) return nullptr;
    }
    if (!ValidSession(session) || controller_boot_id.empty())
      throw std::invalid_argument("body_observation_identity");
    last_received_ns_ = received_ns;
    return {{"schema", "md_wla.body_observation.v1"}, {"index", index_++},
            {"session_id", session}, {"controller_boot_id", controller_boot_id},
            {"body_q", q}, {"body_dq", dq}, {"base_quat", base_quat},
            {"projected_gravity", projected_gravity},
            {"body_joint_names", BodyJointNames()},
            {"body_q_unit", "radian"}, {"body_dq_unit", "radian_per_second"},
            {"source_monotonic_ns", received_ns}, {"published_monotonic_ns", now_ns},
            {"timestamp_semantics", "robot_monotonic_dds_receive"},
            {"sensor_capture_time_verified", false}, {"ros_timestamp", 0.0}};
  }
 private:
  Ns last_received_ns_ = 0;
  std::uint64_t index_ = 0;
};
}  // namespace md_wla
#endif
