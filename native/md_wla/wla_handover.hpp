#ifndef MD_WLA_HANDOVER_HPP
#define MD_WLA_HANDOVER_HPP

#include <atomic>
#include <cstdint>

namespace md_wla {

// Freshness limit for the enable attestation: the same bound the legacy control-tick
// evaluator applies to a completed tick (kPicoFreshnessLimit, 150 ms). A body write
// older than this must not be attested as a fresh applied row.
constexpr std::int64_t kHandoverEnableFreshnessNs = 150 * 1000 * 1000;

// Process-local operator/control state shared between the receiving endpoint (which
// sees the operator's keys) and the control loop (which knows whether a motor
// command was actually applied). It is NOT wire state and authorizes nothing on its
// own: admission still requires a current row from the guard, and only the control
// loop decides whether that row reaches the motors.
struct OperatorHandover {
  // Frames at which the operator pressed the handover key with a current row
  // present. A counter, not a flag: the control loop consumes only presses that
  // happened after the standing ramp completed, so a key pressed during the ramp
  // cannot collapse the dwell it was meant to create.
  std::atomic<std::uint64_t> press_seq{0};
  // Local steady-clock nanoseconds of the last motor write the guard authorized.
  // Zero means no row has been applied yet, which keeps the enable attestation
  // fail-closed until one really was.
  std::atomic<std::int64_t> last_applied_ns{0};
};

}  // namespace md_wla

#endif  // MD_WLA_HANDOVER_HPP
