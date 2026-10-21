#ifndef MD_WLA_CONTROL_HISTORY_HPP
#define MD_WLA_CONTROL_HISTORY_HPP
#include <chrono>
#include <filesystem>
#include <fstream>
#include <stdexcept>
#include <nlohmann/json.hpp>

namespace md_wla {
// Called only after motion authority has been revoked and damping attempted,
// or after producer threads have joined. No per-tick filesystem I/O is added.
// Entries are copied from SONIC's existing bounded in-memory state logger.
template<class Entries>
void WriteControlHistory(const std::string& directory, const std::string& reason,
                         const Entries& entries) {
  nlohmann::json records = nlohmann::json::array();
  for (const auto& e : entries) {
    const auto ns = std::chrono::duration_cast<std::chrono::nanoseconds>(
        e.timestamp_monotonic.time_since_epoch()).count();
    records.push_back({{"index", e.index}, {"monotonic_ns", ns},
        {"base_quat_wxyz", e.base_quat}, {"base_ang_vel", e.base_ang_vel},
        {"torso_quat_wxyz", e.body_torso_quat}, {"torso_ang_vel", e.body_torso_ang_vel},
        {"joint_position_offsets_policy_order", e.body_q}, {"joint_velocity_policy_order", e.body_dq},
        {"previous_action_policy_order", e.last_action},
        {"token", e.token_state}, {"post_state_complete", e.has_post_state_data},
        {"source", e.motion_name}, {"encoder_mode", e.encoder_mode}});
  }
  nlohmann::json report{{"schema", "md_wla.motion_stop_history.v1"}, {"reason", reason},
      {"maximum_records", 1000}, {"records", records},
      {"action_semantics", "previous inference action after first Thor; not SDK acceptance"},
      {"timestamp_semantics", "state logger monotonic time; not calibrated sensor capture"}};
  std::filesystem::create_directories(directory);
  const auto path = std::filesystem::path(directory) / "motion-stop-history.json";
  const auto temporary = path.string() + ".tmp";
  std::ofstream file(temporary);
  file << report.dump() << '\n';
  file.close();
  if (!file) throw std::runtime_error("motion history write failed");
  std::filesystem::rename(temporary, path);
}
} // namespace md_wla
#endif
