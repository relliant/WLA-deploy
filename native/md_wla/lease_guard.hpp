#ifndef MD_WLA_LEASE_GUARD_HPP
#define MD_WLA_LEASE_GUARD_HPP

// No DDS, motor SDK, inference runtime, or device I/O. All times are robot
// CLOCK_MONOTONIC nanoseconds. This is an opt-in software publication guard,
// not a physical emergency stop or a statement about actuator hold behavior.
#include <algorithm>
#include <array>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <functional>
#include <limits>
#include <memory>
#include <mutex>
#include <set>
#include <stdexcept>
#include <string>
#include <time.h>
#include <vector>
#include <nlohmann/json.hpp>

namespace md_wla {
using Ns = std::int64_t;
constexpr Ns kSecond = 1000000000;
constexpr Ns kTransport = 500000000;  // relaxed from 100ms for first end-to-end verification
constexpr Ns kRowSlack = 20000000;    // relaxed row-acceptance slack for emission-grid jitter
constexpr Ns kRowHoldSlack = 1000000000;  // final-row hold during inference gaps (slow-task workaround)
// Operator-confirmed continuous deployment profile (2026-10-21).
constexpr Ns kContinuousTransport = 1000000000;
constexpr Ns kContinuousRowSlack = 300000000;
constexpr Ns kContinuousFinalHold = 1000000000;
// Observation bootstrap only: no ticket, motor write or service takeover is
// possible before a first valid row. Once admitted, the transport lease is sticky.
// This is the DEFAULT deadline for the first admitted row; a deployment may fix a
// different value before Start(), and zero waits indefinitely. Waiting longer
// changes only when the bootstrap gives up, never what it permits: without a row
// there is still no ticket, no motor write and no service takeover.
constexpr Ns kInitialObservationWait = 300 * kSecond;
constexpr Ns kMaxUncertainty = 20000000;
// Dedicated prefix: legacy pose subscribers must never consume leased tokens.
inline constexpr char kTopic[] = "wla_pose";
constexpr std::size_t kTopicSize = sizeof(kTopic) - 1;
constexpr std::size_t kHeaderSize = 1280;
constexpr std::size_t kPayloadSize = 264;

inline Ns NowNs() {
  timespec ts{};
  if (::clock_gettime(CLOCK_MONOTONIC, &ts) != 0 || ts.tv_sec < 0 ||
      ts.tv_sec > (std::numeric_limits<Ns>::max() - ts.tv_nsec) / kSecond)
    throw std::runtime_error("md_wla_monotonic_clock_failed");
  return static_cast<Ns>(ts.tv_sec) * kSecond + ts.tv_nsec;
}
inline bool ValidSession(const std::string& s) {
  return s.size() == 32 && std::all_of(s.begin(), s.end(), [](char c) {
    return (c >= '0' && c <= '9') || (c >= 'a' && c <= 'f');
  });
}
// The data path's peer address is configuration, not a constant: a wired link keeps
// every port and topic and changes only the address. What must NOT become
// configurable is accepting a name: no DNS, no wildcard, no leading zeros.
inline bool ValidIpv4Literal(const std::string& value) {
  if (value.empty() || value.size() > 15) return false;
  std::size_t octets = 0, digits = 0, part_start = 0;
  int number = -1;
  for (std::size_t i = 0; i <= value.size(); ++i) {
    if (i == value.size() || value[i] == '.') {
      // An empty group, a leading zero, or too many groups is not an address.
      if (digits == 0 || (digits > 1 && value[part_start] == '0')) return false;
      if (number > 255 || ++octets > 4) return false;
      part_start = i + 1;
      digits = 0;
      number = -1;
      continue;
    }
    if (value[i] < '0' || value[i] > '9') return false;
    if (digits == 0) number = 0;
    number = number * 10 + (value[i] - '0');
    ++digits;
  }
  if (octets != 4) return false;
  return value != "0.0.0.0" && value != "255.255.255.255";
}
inline Ns Add(Ns a, Ns b) {
  if (a < 0 || b < 0 || a > std::numeric_limits<Ns>::max() - b)
    throw std::invalid_argument("timestamp_overflow");
  return a + b;
}
inline Ns Integer(const nlohmann::json& j) {
  if (!j.is_number_integer() || j.is_boolean() ||
      (j.is_number_unsigned() && j.get<std::uint64_t>() >
       static_cast<std::uint64_t>(std::numeric_limits<Ns>::max())))
    throw std::invalid_argument("integer_type_or_overflow");
  const auto n = j.get<Ns>();
  if (n < 0) throw std::invalid_argument("negative_integer");
  return n;
}
inline Ns RowOffset(Ns index) { return (index * kSecond + 29) / 30; }

struct Row {
  std::string session, plan;
  Ns frame = 0, plan_seq = 0, anchor = 0, expires = 0, sent = 0;
  Ns uncertainty = 0, clock_until = 0, index = 0;
  bool stop = false;
  std::array<float, 64> token{};
  Ns Begin() const { return Add(Add(anchor, RowOffset(index)), uncertainty); }
  Ns End(Ns row_slack = kRowSlack, Ns final_slack = kRowHoldSlack) const {
    // Hold the final row across inference gaps: keep the last body token
    // applicable instead of faulting on plan expiry for a slow task.
    const Ns slack = (index == 29) ? final_slack : row_slack;
    return Add(Add(anchor, RowOffset(index + 1)), slack) - uncertainty;
  }
  Ns TransportEnd(Ns transport = kTransport) const { return Add(sent, transport) - uncertainty; }
  bool Applicable(Ns now, Ns transport = kTransport, Ns row_slack = kRowSlack,
                  Ns final_slack = kRowHoldSlack) const {
    return now >= 0 && now >= sent - uncertainty && now < TransportEnd(transport) &&
        now < expires && now < clock_until && now >= Begin() && now < End(row_slack, final_slack);
  }
};
// Tickets can only be minted by Guard after admission. Wire parser rows are
// intentionally a different type and cannot authorize a controller write.
class AcceptedRow final : public Row {
  friend class Guard;
  AcceptedRow(const AcceptedRow&) = delete;
  AcceptedRow& operator=(const AcceptedRow&) = delete;
  const void* owner_;
  AcceptedRow(const Row& row, const void* owner) : Row(row), owner_(owner) {}
};
using Ticket = std::shared_ptr<const AcceptedRow>;

inline void ValidateRow(const Row& r) {
  // STOP can be sent after clock-map expiry. Admission still checks increasing
  // frames (and the pinned session in Bound mode); it only revokes publication.
  if (!ValidSession(r.session) || r.plan.empty() || r.plan.size() > 256 ||
      r.frame < 0 || r.plan_seq < 0 || r.anchor < 0 || r.expires < 0 ||
      r.sent < 0 || r.uncertainty < 0 || r.uncertainty > kMaxUncertainty ||
      r.clock_until < 0 || r.index < 0 || r.index > 29 ||
      (!r.stop && r.sent > r.clock_until) ||
      r.expires != Add(r.anchor, 3 * kSecond) - r.uncertainty ||
      !std::all_of(r.token.begin(), r.token.end(), [](float v) {return std::isfinite(v);}))
    throw std::invalid_argument("invalid_row_contract");
  (void)r.Begin(); (void)r.End(); (void)r.TransportEnd();
}

// Reject duplicate JSON keys rather than accepting last-key-wins ambiguity.
inline nlohmann::json StrictJson(const char* begin, const char* end) {
  std::vector<std::set<std::string>> keys;
  auto callback = [&keys](int, nlohmann::json::parse_event_t event, nlohmann::json& j) {
    using Event = nlohmann::json::parse_event_t;
    if (event == Event::object_start) keys.emplace_back();
    if (event == Event::key && !keys.back().insert(j.get<std::string>()).second)
      throw std::invalid_argument("duplicate_json_key");
    if (event == Event::object_end) keys.pop_back();
    return true;
  };
  return nlohmann::json::parse(begin, end, callback);
}
inline std::uint64_t LittleUnsigned(const unsigned char* data, int size) {
  std::uint64_t n = 0;
  for (int i = 0; i < size; ++i) n |= std::uint64_t(data[i]) << (8 * i);
  return n;
}
inline Row ParsePacket(const void* data, std::size_t size) {
  static_assert(sizeof(float) == 4 && std::numeric_limits<float>::is_iec559,
                "wire needs IEEE754 binary32");
  constexpr std::size_t prefix = kTopicSize;
  if (!data || size != prefix + kHeaderSize + kPayloadSize)
    throw std::invalid_argument("packet_length");
  const auto* bytes = static_cast<const unsigned char*>(data);
  if (std::memcmp(bytes, kTopic, prefix)) throw std::invalid_argument("topic");
  const auto* header = reinterpret_cast<const char*>(bytes + prefix);
  const auto* nul = static_cast<const char*>(std::memchr(header, 0, kHeaderSize));
  if (!nul || !std::all_of(nul, header + kHeaderSize, [](char c) { return c == 0; }))
    throw std::invalid_argument("header_nul_padding");
  const auto j = StrictJson(header, nul);
  if (!j.is_object() || j.size() != 5 || Integer(j.at("v")) != 4 ||
      j.at("endian") != "le" || Integer(j.at("count")) != 1)
    throw std::invalid_argument("header_contract");
  const auto& fields = j.at("fields");
  if (!fields.is_array() || fields.size() != 2)
    throw std::invalid_argument("fields_count");
  const std::array<std::string, 2> names{{"token_state", "frame_index"}};
  const std::array<std::string, 2> dtypes{{"f32", "i64"}};
  for (std::size_t i = 0; i < 2; ++i) {
    const auto& f = fields.at(i);
    if (!f.is_object() || f.size() != 3 || f.at("name") != names[i] ||
        f.at("dtype") != dtypes[i] || !f.at("shape").is_array() ||
        f.at("shape").size() != (i == 0 ? 2 : 1) ||
        Integer(f.at("shape").at(0)) != 1 ||
        (i == 0 && Integer(f.at("shape").at(1)) != 64))
      throw std::invalid_argument("field_contract");
  }
  const auto& w = j.at("wla");
  if (!w.is_object() || w.size() != 11 || w.at("schema") != "md_wla.lease.v1" ||
      !w.at("stop").is_boolean()) throw std::invalid_argument("wla_contract");
  Row r;
  r.session = w.at("session").get<std::string>();
  r.plan = w.at("plan").get<std::string>();
  r.plan_seq = Integer(w.at("plan_seq"));
  r.anchor = Integer(w.at("anchor_ns"));
  r.expires = Integer(w.at("expires_ns"));
  r.sent = Integer(w.at("sent_ns"));
  r.uncertainty = Integer(w.at("uncertainty_ns"));
  r.clock_until = Integer(w.at("clock_valid_until_ns"));
  r.index = Integer(w.at("index"));
  r.stop = w.at("stop").get<bool>();
  const auto* payload = bytes + prefix + kHeaderSize;
  for (std::size_t i = 0; i < r.token.size(); ++i) {
    const auto bits = static_cast<std::uint32_t>(LittleUnsigned(payload + i * 4, 4));
    std::memcpy(&r.token[i], &bits, 4);
  }
  const auto sequence = LittleUnsigned(payload + 256, 8);
  if (sequence > static_cast<std::uint64_t>(std::numeric_limits<Ns>::max()))
    throw std::invalid_argument("frame_index_negative_or_overflow");
  r.frame = static_cast<Ns>(sequence);
  ValidateRow(r);
  return r;
}

enum class Result { Accepted, Rejected, Fault };
enum class Status { Waiting, Applicable, NoApplicableRow, Fault };
enum class SessionMode { Bound, FixedEndpoint };

// Process-local trace identity only; never exchanged as an authorization key.
inline std::string LocalTraceId(Ns now, std::uint64_t pid) {
  if (now <= 0 || pid == 0) throw std::invalid_argument("invalid_local_trace_identity");
  const std::array<std::uint64_t, 2> values{{static_cast<std::uint64_t>(now), pid}};
  std::string result(32, '0');
  for (std::size_t word = 0; word < 2; ++word)
    for (std::size_t digit = 0; digit < 16; ++digit)
      result[word * 16 + digit] = "0123456789abcdef"[(values[word] >> ((15 - digit) * 4)) & 15];
  return result;
}

class Guard {
 public:
  using Clock = std::function<Ns()>;
  explicit Guard(std::string session, Clock clock = NowNs, SessionMode mode = SessionMode::Bound)
      : session_(std::move(session)), session_mode_(mode), clock_(std::move(clock)) {
    if (RequiresSession() ? !ValidSession(session_) : !session_.empty())
      throw std::invalid_argument("invalid_configured_session");
  }
  bool RequiresSession() const { return session_mode_ == SessionMode::Bound; }
  // Fix the observation-bootstrap deadline before Start(). Zero waits forever:
  // an operator may still be bringing the sender up, and no row ever authorizes
  // a write, so this only bounds how long a silent bootstrap may last. The value
  // is immutable once the receiver is armed; it is never a rearm or a lease renew.
  void SetInitialObservationWait(Ns wait_ns) {
    std::lock_guard<std::mutex> lock(mutex_);
    if (started_) throw std::logic_error("initial_observation_wait_after_start");
    if (wait_ns < 0) throw std::invalid_argument("initial_observation_wait_negative");
    initial_observation_wait_ = wait_ns;
  }
  Ns InitialObservationWait() const {
    std::lock_guard<std::mutex> lock(mutex_); return initial_observation_wait_;
  }
  // Formal controller profile. Missing/expired rows revoke model authority but
  // do not latch a motion fault. STOP, malformed input and clock rollback still do.
  void EnableContinuous() {
    std::lock_guard<std::mutex> lock(mutex_);
    if (started_) throw std::logic_error("continuous_profile_after_start");
    continuous_ = true;
  }
  // Arm at receiver startup, not while loading models. Never rearms/resets.
  void Start() {
    std::lock_guard<std::mutex> lock(mutex_);
    if (!started_) { start_ = TimeLocked(); started_ = true; }
  }
  void Fault(const std::string& reason) {
    std::lock_guard<std::mutex> lock(mutex_); FaultLocked(reason);
  }
  std::string FaultReason() {
    std::lock_guard<std::mutex> lock(mutex_); PollLocked(TimeLocked()); return fault_;
  }
  bool SenderStopRequested() const {
    std::lock_guard<std::mutex> lock(mutex_); return sender_stop_;
  }
  // No model ticket is created or renewed. This only serializes independent
  // local publication against explicit sender STOP; lease faults stay sticky.
  template<class Publish> bool PublishLocalUnlessStopped(Publish publish) {
    std::lock_guard<std::mutex> lock(mutex_);
    if (sender_stop_) return false;
    publish();
    return true;
  }
  Result Accept(const Row& row) {
    // Copy before the commit lock: published tickets never refer to caller memory.
    Ticket candidate;
    try { ValidateRow(row); candidate = Ticket(new AcceptedRow(row, this)); }
    catch (...) { Fault("md_wla_invalid_row"); return Result::Fault; }
    std::lock_guard<std::mutex> lock(mutex_);
    const bool new_session = continuous_ && !RequiresSession() && latest_ &&
                             row.session != latest_->session;
    if ((RequiresSession() && row.session != session_) || (!new_session && row.frame <= last_frame_) ||
        (new_session && (row.anchor <= latest_->anchor || row.sent <= latest_->sent)))
      return RejectLocked("session_or_replay");
    // A structurally valid stop bypasses every plan/row/current-time test.
    // Preserve the first model fault while still revoking independent local authority.
    if (row.stop) { sender_stop_ = true; last_frame_ = row.frame; FaultLocked("md_wla_sender_stop"); return Result::Fault; }
    if (!fault_.empty()) return Result::Fault;
    const Ns now = TimeLocked();
    PollLocked(now); // expired session cannot be revived by a newly arrived plan
    if (!fault_.empty()) return Result::Fault;
    if (!started_) return RejectLocked("receiver_not_started");
    // Fixed endpoints have no shared session key. Reject buffered plans from
    // before this receiver started; both lower time bounds must be current.
    // This never extends a row/plan and never resets active anti-replay state.
    if (!RequiresSession() && (row.anchor - row.uncertainty < start_ ||
                               row.sent - row.uncertainty < start_))
      return RejectLocked("plan_precedes_receiver_start");
    if (latest_ && !new_session) {
      if (row.plan == latest_->plan) {
        if (row.plan_seq != latest_->plan_seq || row.anchor != latest_->anchor ||
            row.expires != latest_->expires || row.uncertainty != latest_->uncertainty ||
            row.clock_until != latest_->clock_until || row.index < latest_->index)
          return RejectLocked("plan_mutation_or_row_regression");
      } else if (row.plan_seq <= latest_->plan_seq || row.anchor <= latest_->anchor ||
                 seen_plans_.count(row.plan)) return RejectLocked("plan_replay");
    }
    if (!ApplicableLocked(row, now)) return RejectLocked("no_applicable_row");
    // Keep the anti-replay set bounded by closing, never evicting old plan IDs.
    if (!continuous_ && !seen_plans_.count(row.plan) && seen_plans_.size() >= 65536) {
      FaultLocked("md_wla_plan_capacity"); return Result::Fault;
    }
    // Continuous mode uses strictly increasing anchors/sequences, not an
    // ever-growing identity set. A new sender must also advance the global anchor.
    if (!continuous_) seen_plans_.insert(row.plan);
    last_frame_ = row.frame;
    last_accepted_ = now;
    latest_ = std::move(candidate);
    rejection_.clear();
    return Result::Accepted;
  }
  Ticket Acquire() {
    std::lock_guard<std::mutex> lock(mutex_);
    const Ns now = TimeLocked(); PollLocked(now);
    return AllowedLocked(latest_, now) ? latest_ : Ticket{};
  }
  Status GetStatus() {
    std::lock_guard<std::mutex> lock(mutex_);
    const Ns now = TimeLocked(); PollLocked(now);
    if (!fault_.empty()) return Status::Fault;
    if (!latest_) return Status::Waiting;
    return AllowedLocked(latest_, now) ? Status::Applicable : Status::NoApplicableRow;
  }
  Ns LastAcceptedNs() const {
    std::lock_guard<std::mutex> lock(mutex_); return last_accepted_;
  }
  std::string LastRejection() const {
    std::lock_guard<std::mutex> lock(mutex_); return rejection_;
  }
  // Production writer uses this operation with the actual DDS Write inside
  // the mutex. The receive/stop commit cannot interleave between check/write.
  // No external callback may reenter this Guard. Clock is sampled under lock.
  template<class Publish> bool PublishIfApplicable(const Ticket& ticket, Publish publish) {
    std::lock_guard<std::mutex> lock(mutex_);
    const Ns now = TimeLocked(); PollLocked(now);
    if (!AllowedLocked(ticket, now)) return false;
    try { publish(); }
    catch (...) { FaultLocked("md_wla_publish_exception"); return false; }
    return true;
  }
 private:
  Ns TimeLocked() {
    try {
      const Ns now = clock_();
      if (now < 0 || now < observed_) { FaultLocked("md_wla_clock_regression"); return observed_; }
      observed_ = now; return now;
    } catch (...) { FaultLocked("md_wla_clock_exception"); return observed_; }
  }
  void FaultLocked(const std::string& reason) {
    if (fault_.empty()) fault_ = reason.empty() ? "md_wla_unspecified_fault" : reason;
  }
  Result RejectLocked(const char* reason) { rejection_ = reason; return Result::Rejected; }
  void PollLocked(Ns now) {
    if (!fault_.empty() || !started_) return;
    if (continuous_) return; // Applicability still checks all immutable deadlines.
    if (!latest_) {
      // Zero means "wait indefinitely": the bootstrap deadline is a deployment
      // choice, not an authorization. A missing row never permits any write.
      if (initial_observation_wait_ > 0 && now - start_ >= initial_observation_wait_)
        FaultLocked("md_wla_initial_observation_wait_timeout");
    } else if (now >= latest_->clock_until) FaultLocked("md_wla_clock_mapping_expired");
    else if (now >= latest_->expires) FaultLocked("md_wla_plan_expired");
    else if (now >= latest_->TransportEnd() || now - last_accepted_ >= kTransport)
      FaultLocked("md_wla_transport_timeout");
  }
  bool AllowedLocked(const Ticket& t, Ns now) const {
    return fault_.empty() && started_ && t && t->owner_ == this && latest_ &&
        (!RequiresSession() || t->session == session_) &&
        t->session == latest_->session && t->plan == latest_->plan && t->plan_seq == latest_->plan_seq &&
        ApplicableLocked(*t, now);
  }
  bool ApplicableLocked(const Row& row, Ns now) const {
    return continuous_ ? row.Applicable(now, kContinuousTransport, kContinuousRowSlack,
                                       kContinuousFinalHold)
                       : row.Applicable(now);
  }
  const std::string session_;
  const SessionMode session_mode_;
  Clock clock_;
  mutable std::mutex mutex_;
  bool started_ = false;
  bool continuous_ = false;
  bool sender_stop_ = false;
  Ns start_ = 0, observed_ = 0, last_frame_ = -1, last_accepted_ = -1;
  Ns initial_observation_wait_ = kInitialObservationWait;
  Ticket latest_;
  std::set<std::string> seen_plans_;
  std::string fault_, rejection_;
};
}  // namespace md_wla
#endif
