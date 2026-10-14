#pragma once

#include "dds_lifecycle.hpp"
#include <unitree/robot/channel/channel_factory.hpp>
#include <functional>
#include <stdexcept>
#include <string>

namespace job61877 {

// Isolated ownership adapter for the two controller body subscriptions. The
// stock ChannelSubscriber keeps its ChannelPtr private and CloseChannel() only
// resets it, so it cannot perform the explicit native close required here.
// Topic, factory, callback, queue length and delivery behavior are unchanged.
template <typename Message>
class OwnedDdsSubscriber {
 public:
  explicit OwnedDdsSubscriber(const std::string& topic) : topic_(topic) {}
  OwnedDdsSubscriber(const OwnedDdsSubscriber&) = delete;
  OwnedDdsSubscriber& operator=(const OwnedDdsSubscriber&) = delete;
  ~OwnedDdsSubscriber() noexcept { CloseChannel(); }

  void InitChannel(const std::function<void(const void*)>& handler,
                   int32_t queue_length = 0) {
    if (channel_ || !handler)
      throw std::logic_error("invalid OwnedDdsSubscriber initialization");
    channel_ = unitree::robot::ChannelFactory::Instance()->CreateRecvChannel<Message>(
        topic_, handler, queue_length);
  }

  // Not callable from a callback. Owner thread must close this while callback
  // targets still exist; the destructor is only a resource fallback.
  void CloseChannel() { CloseReceiveChannel(channel_); }

 private:
  std::string topic_;
  unitree::robot::ChannelPtr<Message> channel_;
};

}  // namespace job61877
