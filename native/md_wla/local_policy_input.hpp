#ifndef MD_WLA_LOCAL_POLICY_INPUT_HPP
#define MD_WLA_LOCAL_POLICY_INPUT_HPP

#include "../input_interface/input_interface.hpp"
#include "local_authority.hpp"
#include <fcntl.h>
#include <termios.h>
#include <cerrno>
#include <stdexcept>

namespace md_wla {
// Keyboard only. No SUB socket or external token path exists in this interface.
class LocalPolicyInput : public InputInterface {
 public:
  explicit LocalPolicyInput(std::shared_ptr<LocalAuthority> authority)
      : authority_(std::move(authority)) {
    if (!authority_ || !isatty(STDIN_FILENO) || tcgetattr(STDIN_FILENO, &previous_terminal_) != 0)
      throw std::runtime_error("local standing requires an interactive terminal");
    previous_flags_ = fcntl(STDIN_FILENO, F_GETFL);
    auto terminal = previous_terminal_;
    terminal.c_lflag &= ~(ICANON | ECHO);
    terminal.c_cc[VMIN] = 0;
    terminal.c_cc[VTIME] = 0;
    if (previous_flags_ < 0 || tcsetattr(STDIN_FILENO, TCSANOW, &terminal) != 0)
      throw std::runtime_error("local standing terminal setup failed");
    if (fcntl(STDIN_FILENO, F_SETFL, previous_flags_ | O_NONBLOCK) < 0) {
      tcsetattr(STDIN_FILENO, TCSANOW, &previous_terminal_);
      throw std::runtime_error("local standing nonblocking terminal setup failed");
    }
    type_ = InputType::KEYBOARD;
  }
  ~LocalPolicyInput() override {
    tcsetattr(STDIN_FILENO, TCSANOW, &previous_terminal_);
    fcntl(STDIN_FILENO, F_SETFL, previous_flags_);
  }
  void update() override {
    requested_ = false;
    char characters[32];
    const auto count = read(STDIN_FILENO, characters, sizeof(characters));
    if (count < 0 && errno != EAGAIN && errno != EWOULDBLOCK && errno != EINTR)
      authority_->Fault("local_policy_terminal_read_failed");
    for (ssize_t index = 0; index < count; ++index) {
      const char key = characters[index];
      if (key == ']') requested_ = true;
      else if (key == '[') RequestHandover();
      else if (key == 'o' || key == 'O' || key == '\n' || key == '\r')
        authority_->Fault("local_policy_operator_stop");
    }
  }
  void handle_input(MotionDataReader&, std::shared_ptr<const MotionSequence>&,
                    int&, OperatorState& state, bool&, DataBuffer<HeadingState>&,
                    bool, PlannerState&, DataBuffer<MovementState>&, std::mutex&, bool&) override {
    if (requested_ && authority_->FaultReason().empty()) {
      if (!state.start) std::cout << "[Local policy] operator requested local standing" << std::endl;
      state.start = true;
    }
    state.play = false; // Freeze reference, not the closed-loop policy.
  }
 protected:
  virtual void RequestHandover() {
    std::cout << "[Local policy] Thor handover disabled in this candidate" << std::endl;
  }
 private:
  std::shared_ptr<LocalAuthority> authority_;
  termios previous_terminal_{};
  int previous_flags_ = 0;
  bool requested_ = false;
};
}  // namespace md_wla
#endif
