#pragma once

#include <exception>
#include <memory>
#include <utility>

namespace job61877 {

// Owner-thread only, after producer threads have joined. Keep the native
// reader's strong reference while close() disables and drains Cyclone callbacks.
// Merely resetting the Unitree channel can make a callback release the final
// native reference and trigger CycloneDDS 0.10.2 prevent_callbacks() assertion.
// Once close() returns, resetting the channel destroys DdsReaderListener and
// joins its separate Unitree queued-callback thread before this function returns.
// The caller must keep ALL callback targets alive until this returns.
template <typename Channel>
void CloseReceiveChannel(std::shared_ptr<Channel>& channel) {
  if (!channel) return;
  {
    const auto reader = channel->GetReader();
    if (reader) {
      auto native_reader = reader->GetNative();
      native_reader.close();
    }
  }
  channel.reset();
}

// Local constructor-body guard: constructed after every member, before any
// channel/thread is started. Calls cleanup before member unwinding on exception;
// normal returns (including cancelled startup) leave cleanup to Stop/destructor.
// Cleanup must not actuate or call service RPCs and must run on the owner thread.
template <typename Cleanup>
class CleanupOnException {
 public:
  explicit CleanupOnException(Cleanup cleanup)
      : cleanup_(std::move(cleanup)), exceptions_(std::uncaught_exceptions()) {}
  CleanupOnException(const CleanupOnException&) = delete;
  CleanupOnException& operator=(const CleanupOnException&) = delete;
  ~CleanupOnException() noexcept {
    if (std::uncaught_exceptions() > exceptions_) cleanup_();
  }
 private:
  Cleanup cleanup_;
  int exceptions_;
};

}  // namespace job61877
