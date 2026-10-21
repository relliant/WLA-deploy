#ifndef MD_WLA_THOR_POLICY_INPUT_HPP
#define MD_WLA_THOR_POLICY_INPUT_HPP

#include "local_policy_input.hpp"
#include "wla_handover.hpp"
#include "../input_interface/zmq_packed_message_subscriber.hpp"

namespace md_wla {
// Reuse local keyboard/stop semantics; reception alone never transfers control.
class ThorPolicyInput final : public LocalPolicyInput {
 public:
  ThorPolicyInput(std::shared_ptr<LocalAuthority> authority, std::shared_ptr<Guard> guard,
                  std::shared_ptr<OperatorHandover> handover, const std::string& host)
      : LocalPolicyInput(std::move(authority)), guard_(std::move(guard)), handover_(std::move(handover)) {
    if (!guard_ || !handover_ || !ValidIpv4Literal(host))
      throw std::invalid_argument("invalid Thor policy input configuration");
    subscriber_ = std::make_unique<ZMQPackedMessageSubscriber>(host, 5556, kTopic, 100, false, false, 3);
    subscriber_->Enablemd_wla([guard = guard_](const std::string& reason) { guard->Fault(reason); });
    subscriber_->SetOnDecodedMessage([this](const std::string&,
        const ZMQPackedMessageSubscriber::DecodedHeader& header,
        const std::vector<ZMQPackedMessageSubscriber::BufferView>&) {
      if (!header.wla_row) { guard_->Fault("md_wla_missing_strict_row"); return; }
      received_.fetch_add(1);
      const auto result = guard_->Accept(*header.wla_row);
      if (result == Result::Accepted) accepted_.fetch_add(1);
      else rejected_.fetch_add(1);
    });
    guard_->Start();
    subscriber_->Start();
    std::cout << "[Thor receiver] subscribed to " << host
              << ":5556/wla_pose; local standing remains selected until [" << std::endl;
  }
  ~ThorPolicyInput() override { if (subscriber_) subscriber_->Stop(); }
  std::uint64_t Received() const { return received_.load(); }
  std::uint64_t Accepted() const { return accepted_.load(); }
  std::uint64_t Rejected() const { return rejected_.load(); }
 protected:
  void RequestHandover() override { handover_->press_seq.fetch_add(1); }
 private:
  std::shared_ptr<Guard> guard_;
  std::shared_ptr<OperatorHandover> handover_;
  std::unique_ptr<ZMQPackedMessageSubscriber> subscriber_;
  std::atomic<std::uint64_t> received_{0}, accepted_{0}, rejected_{0};
};
}  // namespace md_wla
#endif
