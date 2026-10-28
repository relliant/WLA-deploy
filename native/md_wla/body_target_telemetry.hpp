#ifndef MD_WLA_BODY_TARGET_TELEMETRY_HPP
#define MD_WLA_BODY_TARGET_TELEMETRY_HPP

#include "body_observation.hpp"
#include <type_traits>

namespace md_wla {

enum class BodyTargetSource { kUnattributed, kThorToken, kLocalReference };

// Value-only metadata travels with MotorCommand through its existing buffer.
// A default-constructed startup/stop command has no policy attribution.
struct BodyTargetSample {
  std::array<float, 29> q{};
  std::int64_t source_monotonic_ns = 0;
  std::uint64_t index = 0;
  BodyTargetSource source = BodyTargetSource::kUnattributed;
  bool available = false;
};
static_assert(std::is_trivially_copyable<BodyTargetSample>::value,
              "writer telemetry must remain allocation-free value metadata");

inline BodyTargetSample MakeDecodedBodyTarget(
    const std::array<float, 29>& positions, std::int64_t inferred_ns,
    std::uint64_t inference_index, BodyTargetSource source) noexcept {
  BodyTargetSample sample;
  sample.q = positions;
  sample.source_monotonic_ns = inferred_ns;
  sample.index = inference_index;
  sample.source = source;
  sample.available = inferred_ns > 0 && source != BodyTargetSource::kUnattributed &&
      std::all_of(positions.begin(), positions.end(),
                  [](float position) { return std::isfinite(position); });
  return sample;
}

class BodyTargetTelemetry {
 public:
  // Call ONLY after DDS Write returned true. Copy the final DDS payload, not
  // the pre-blend decoder output. Never wait for the control-thread reader.
  // Commanded time/index identify DDS acceptance; decoded time/index identify
  // inference completion. These are independent streams, not paired frames.
  template<class LowCommand>
  void RecordAccepted(const LowCommand& command, const BodyTargetSample& decoded,
                      std::int64_t written_ns) noexcept {
    try {
      BodyTargetSample accepted;
      accepted.source_monotonic_ns = written_ns;
      accepted.index = accepted_index_++;
      accepted.source = decoded.source;
      accepted.available = written_ns > 0;
      for (std::size_t joint = 0; joint < accepted.q.size(); ++joint) {
        accepted.q[joint] = command.motor_cmd().at(joint).q();
        accepted.available = accepted.available && std::isfinite(accepted.q[joint]);
      }
      std::unique_lock<std::mutex> lock(command_mutex_, std::try_to_lock);
      if (!lock.owns_lock()) return;
      commanded_ = accepted;
    } catch (...) {
      // Observability must never change command publication or fault handling.
    }
  }

  // Control thread only. Source timestamps/indexes are retained when a sample
  // is repeated; publishing an observation never renews a target's age.
  nlohmann::json Sample(const BodyTargetSample& decoded, std::int64_t now_ns) {
    BodyTargetSample commanded;
    {
      std::lock_guard<std::mutex> lock(command_mutex_);
      commanded = commanded_;
    }
    return {{"schema", "md_wla.body_targets.v1"},
            {"joint_names", BodyJointNames()}, {"unit", "radian"},
            {"timestamp_semantics", "robot_monotonic_control"},
            {"decoded", Serialize(decoded, now_ns)},
            {"commanded", Serialize(commanded, now_ns)},
            {"command_acknowledgement", "dds_write_accepted_not_actuator_ack"}};
  }

 private:
  static nlohmann::json Serialize(const BodyTargetSample& sample, std::int64_t now_ns) {
    if (!sample.available || sample.source_monotonic_ns <= 0 ||
        sample.source_monotonic_ns > now_ns) return nullptr;
    nlohmann::json source = nullptr;
    if (sample.source == BodyTargetSource::kThorToken) source = "thor_token";
    if (sample.source == BodyTargetSource::kLocalReference) source = "local_reference";
    return {{"q", sample.q}, {"source_monotonic_ns", sample.source_monotonic_ns},
            {"index", sample.index}, {"source", source}};
  }

  std::mutex command_mutex_;
  BodyTargetSample commanded_;
  // Only the command writer (or Stop after joining it) accesses this counter.
  std::uint64_t accepted_index_ = 0;
};

}  // namespace md_wla
#endif
