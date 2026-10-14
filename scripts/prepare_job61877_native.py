#!/usr/bin/env python3
"""Generate an isolated, hash-pinned native candidate. Never build/run/deploy it."""
from __future__ import annotations
import argparse
import hashlib
import json
from pathlib import Path
import shutil

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "experiments/job61877-preaction-stop-20261012-r1/robot-inspect_remote/sources/sonic-controller/src/g1/g1_deploy_onnx_ref"
HASHES = {
    "include/input_interface/zmq_packed_message_subscriber.hpp": "35d5142bfce39c0632e96dbb6f17316a0d200f044c62f1f7e9edabfa351452c4",
    "include/input_interface/zmq_endpoint_interface.hpp": "5c1c7f61168452e6a7007c3def21112f30ad6ec7a7403b163cd5298d55fe9f79",
    "src/g1_deploy_onnx_ref.cpp": "e952c768495317f60eafb6c123f5ff21b31848a108d9a00ede4d30dbd4cb5268",
    "include/output_interface/zmq_output_handler.hpp": "40ceb1975c33c773149f65e69d59f2189250cb421a57f0a475b0198f4a4bf577",
    "include/robot_parameters.hpp": "073f8d04f292473851b6f0b923e6af7b2dc0686658eba19a8deab08c839e4fb1",
}


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def candidate_texts() -> dict[str, str]:
    texts = {}
    for name, expected in HASHES.items():
        raw = (BASE / name).read_bytes()
        if digest(raw) != expected:
            raise ValueError(f"read-only baseline hash mismatch: {name}")
        texts[name] = raw.decode()

    def replace(name: str, old: str, new: str, count: int = 1) -> None:
        actual = texts[name].count(old)
        if actual != count:
            raise ValueError(f"exact replacement mismatch: {name}: expected {count}, found {actual}: {old!r}")
        texts[name] = texts[name].replace(old, new)

    sub = "include/input_interface/zmq_packed_message_subscriber.hpp"
    replace(sub, "#include <zmq.hpp>", '#include "../job61877/lease_guard.hpp"\n#include <zmq.hpp>')
    replace(sub, "      int version = 0;", "      std::shared_ptr<const job61877::Row> wla_row;  // set only by strict production wire parser\n      int version = 0;")
    replace(sub, "    /// Create the ZMQ SUB socket", '''    // Must be configured before Start; legacy decoding remains unchanged.
    void EnableJob61877(std::function<void(const std::string&)> on_error) {
      if (running_ || topic_ != job61877::kTopic || conflate_)
        throw std::invalid_argument("Job61877 requires wla_pose, no conflate, pre-start configuration");
      wla_error_ = std::move(on_error);
    }

    /// Create the ZMQ SUB socket''')
    replace(sub, "        socket_.reset();\n        return false;", "        socket_.reset();\n        if (wla_error_) wla_error_(\"job61877_connect_error\");\n        return false;")
    replace(sub, "        size_t packed_size = packed_frame.size();", '''        if (wla_error_) {
          try {
            if (packed_frame.more()) throw std::invalid_argument("multipart_not_allowed");
            auto row = std::make_shared<const job61877::Row>(
                job61877::ParsePacket(packed_frame.data(), packed_frame.size()));
            DecodedHeader header;
            header.version = 4; header.endian = "le"; header.count = 1;
            header.wla_row = std::move(row);
            // The endpoint consumes this coherent immutable parsed row; never
            // pass a strict-mode packet to the permissive legacy decoder.
            on_decoded_(topic_, header, {});
            return true;
          } catch (const std::exception& e) {
            wla_error_(std::string("job61877_wire_error:") + e.what());
            return false;
          } catch (...) {
            wla_error_("job61877_receive_exception");
            return false;
          }
        }
        size_t packed_size = packed_frame.size();''')
    replace(sub, "        Reconnect();", '''        if (wla_error_) {
          wla_error_("job61877_zmq_receive_error");
          return false;
        }
        Reconnect();''')
    replace(sub, "    std::string host_;", "    std::function<void(const std::string&)> wla_error_;\n    std::string host_;")

    ep = "include/input_interface/zmq_endpoint_interface.hpp"
    replace(ep, "std::shared_ptr<sonic::pico_session::Consumer> pico_consumer = {}", "std::shared_ptr<sonic::pico_session::Consumer> pico_consumer = {},\n        std::shared_ptr<job61877::Guard> wla_guard = {},\n        bool configure_terminal = true")
    replace(ep, "pico_consumer_(std::move(pico_consumer)), is_localhost_(host == LOCALHOST)", "pico_consumer_(std::move(pico_consumer)), wla_guard_(std::move(wla_guard)),\n        configure_terminal_(configure_terminal), is_localhost_(host == LOCALHOST)")
    replace(ep, "        // Set terminal to non-blocking mode (same as SimpleKeyboard)", '''        if (wla_guard_ && (pico_consumer_ || topic != job61877::kTopic || use_conflate))
            throw std::invalid_argument("incompatible Job61877 endpoint configuration");
        // No-device tests explicitly disable terminal configuration.
        if (configure_terminal_) {
        // Set terminal to non-blocking mode (same as SimpleKeyboard)''')
    replace(ep, "        fcntl(STDIN_FILENO, F_SETFL, O_NONBLOCK);", "        fcntl(STDIN_FILENO, F_SETFL, O_NONBLOCK);\n        }")
    replace(ep, "        // Start background receiving thread", '''        if (wla_guard_) {
            subscriber_->EnableJob61877([guard=wla_guard_](const std::string& fault) {
                guard->Fault(fault);
            });
        }
        // Start background receiving thread''')
    replace(ep, "        tcsetattr(STDIN_FILENO, TCSANOW, &old_termios_);", "        if (configure_terminal_) tcsetattr(STDIN_FILENO, TCSANOW, &old_termios_);")
    replace(ep, "    // Flag to trigger safety reset in handle_input", '''    job61877::Ticket AcquireJob61877Row() { return wla_guard_ ? wla_guard_->Acquire() : nullptr; }

    // Flag to trigger safety reset in handle_input''')
    replace(ep, "        // Handle safety reset from interface manager", '''        if (wla_guard_) {
            // Fixed source for the entire process. No reference-motion/encoder
            // fallback, stream toggle, heading edits, or fault reset.
            if (stop_control || trigger_safety_reset || toggle_zmq_mode ||
                motion_prev || motion_next || motion_restart || delta_left ||
                delta_right || reinitialize) wla_guard_->Fault("job61877_operator_stop_or_source_change");
            if (wla_guard_->GetStatus() == job61877::Status::Fault) return;
            const auto row = wla_guard_->Acquire();
            if (row && start_control) {
                std::lock_guard<std::mutex> lock(current_motion_mutex);
                operator_state.start = true;
                operator_state.play = true;
            }
            if (this->report_temperature) report_temperature = true;
            return;
        }
        // Handle safety reset from interface manager''')
    replace(ep, "        std::lock_guard<std::mutex> lock(data_mutex_);\n        const auto metadata=", '''        if (wla_guard_) {
            if (!hdr.wla_row) { wla_guard_->Fault("job61877_legacy_packet_in_strict_mode"); return; }
            if (wla_guard_->Accept(*hdr.wla_row) == job61877::Result::Accepted) {
                last_accepted_timestamp_.StoreNow();
                last_receive_timestamp_.StoreNow();
            }
            return;
        }
        std::lock_guard<std::mutex> lock(data_mutex_);
        const auto metadata=''')
    replace(ep, "    std::string buffered_pico_metadata_;", "    std::string buffered_pico_metadata_;\n    std::shared_ptr<job61877::Guard> wla_guard_;\n    bool configure_terminal_ = true;")
    # Do not reset accepted timestamps after the receiver thread starts.
    replace(ep, "        subscriber_->Start();\n        \n        // Initialize streamed motion buffer (reserve large capacity for streaming)\n        ResetStreamedMotion();", "        if (wla_guard_) {\n            ResetStreamedMotion(); // initialize before receiving any strict packet\n            wla_guard_->Start(); // arm only after potentially expensive allocation\n            subscriber_->Start();\n        } else {\n            subscriber_->Start();\n            ResetStreamedMotion(); // preserve legacy initialization order\n        }")

    params = "include/robot_parameters.hpp"
    replace(params, "#include <array>", '#include <array>\n#include "job61877/lease_guard.hpp"')
    replace(params, "struct MotorCommand {", "struct MotorCommand {\n    job61877::Ticket wla_row;  // same immutable row used for policy inference\n")

    out = "include/output_interface/zmq_output_handler.hpp"
    replace(out, "    bool publish_body_control_status(", '''    // WLA-only measured body stream. Uses the existing socket/control thread,
    // but never fabricates logger state, targets, hand state or ROS time.
    bool publish_wla_observation(const nlohmann::json& observation) {
        const auto bytes = nlohmann::json::to_msgpack(observation);
        zmq::message_t message(topic_.size() + bytes.size());
        std::memcpy(message.data(), topic_.data(), topic_.size());
        std::memcpy(static_cast<char*>(message.data()) + topic_.size(), bytes.data(), bytes.size());
        return static_cast<bool>(realtime_debug_socket_->send(message, zmq::send_flags::dontwait));
    }

    bool publish_body_control_status(''')

    main = "src/g1_deploy_onnx_ref.cpp"
    replace(main, '#include "../include/robot_parameters.hpp"',
            '#include "../include/robot_parameters.hpp"\n#include "../include/job61877/body_observation.hpp"')
    replace(main, "    void Control() {", '''    void PublishWlaBodyObservation() {
      if (!wla_guard_) return;
      const auto sample = low_state_buffer_.GetDataWithTime();
      if (!sample.data) return;
      const auto received_ns = std::chrono::duration_cast<std::chrono::nanoseconds>(
          sample.timestamp.time_since_epoch()).count();
      const auto now_ns = std::chrono::duration_cast<std::chrono::nanoseconds>(
          std::chrono::steady_clock::now().time_since_epoch()).count();
      auto packet = wla_body_observation_.Sample(*sample.data, received_ns, now_ns,
          body_control_run_id_, body_controller_boot_id_);
      if (packet.is_null()) return;
      packet["action_session_matching"] = wla_guard_->RequiresSession();
      for (auto& output : output_interfaces_)
        if (auto zmq = dynamic_cast<ZMQOutputHandler*>(output.get()))
          zmq->publish_wla_observation(packet);
    }

    void Control() {''')
    replace(main, "      if(!motor_startup_.Started()) {", '''      // Publish in INIT/WAIT/CONTROL before any action dependency. This does
      // not fill decoder history, release MotionSwitcher or authorize motors.
      PublishWlaBodyObservation();
      if(!motor_startup_.Started()) {''')
    replace(main, "          // Publish output data (state logger data, robot config, command/motion data) to all output interfaces\n", '''          // WLA already emitted the measured-only packet above, with one
          // sequence/time contract across INIT/WAIT/CONTROL. Legacy unchanged.
          if (!wla_guard_) {
          // Publish output data (state logger data, robot config, command/motion data) to all output interfaces
''')
    replace(main, "          // Handle recording of streamed motion (if enabled)", '''          }
          // Handle recording of streamed motion (if enabled)''')
    # Exact, argument-exclusive inspection branch before any controller/device
    # construction. Deployment may execute ONLY this branch, never --help.
    replace(main, "int main(int argc, char const* argv[]) {", '''int main(int argc, char const* argv[]) {
  if (argc == 2 && std::string(argv[1]) == "--job61877-build-info") {
    std::cout << R"({"schema":"job61877.native_build_info.v1","wire_schema":"job61877.lease.v1","topic":"wla_pose","body_token_dimensions":64,"planner_required":false,"encoder_required":false,"hand_backend_required":"none","fixed_endpoint_supported":true,"controller_constructed":false,"hardware_io":false,"physical_control_ready":false})" << std::endl;
    return 0;
  }
''')
    # WLA reuses the existing atomic StartupAuthorization and the joined startup
    # thread slot; the mutually exclusive Pico paths remain unchanged.
    replace(main, "motor_startup_(pico_session_await_follow || pico_session_init_on_arm)",
            "motor_startup_(pico_session_await_follow || pico_session_init_on_arm || !wla_session.empty() || wla_fixed_endpoint)")
    replace(main, "      msc_->SetTimeout(5.0f);", "      msc_->SetTimeout(wla_guard_ ? 0.25f : 5.0f); // bound each WLA startup RPC")
    replace(main, "      if(!pico_session_await_follow_ && !pico_session_init_on_arm_\n",
            "      if(!wla_guard_ && !pico_session_await_follow_ && !pico_session_init_on_arm_\n")
    replace(main, "      if(pico_session_await_follow_) {\n        // MotionSwitcher", '''      if(wla_guard_) {
        // Models/config/input/output are ready and watchdog/control are already
        // running. Never put service RPCs on Input or Control or under their lock.
        pico_startup_thread_ptr_=CreateRecurrentThreadEx("wla_start",UT_CPU_ID_NONE,
            control_dt_*1e6,&G1Deploy::StartWlaMotion,this);
        if(CancelStartupForSignal("after WLA startup thread"))return;
      } else if(pico_session_await_follow_) {
        // MotionSwitcher''')
    replace(main, "    bool ReleaseMotionServiceForStartup(bool scoped_follow) {", '''    bool WlaLowStateFresh() {
      const auto state = low_state_buffer_.GetDataWithTime();
      const auto now = std::chrono::steady_clock::now();
      return state.data && state.timestamp <= now &&
          now - state.timestamp <= LOW_STATE_ABSENT_THRESHOLD;
    }

    bool WlaStartupPermitted(bool require_row = true) {
      // Read operator flags under the same lock used by Input and Control.
      // This scope ends before every MotionSwitcher RPC and every sleep.
      std::lock_guard<std::mutex> lock(wla_control_mutex_);
      return wla_guard_ && sonic::signal_stop::NormalWorkAllowed(operator_state.stop) &&
          operator_state.start && WlaLowStateFresh() &&
          (require_row ? bool(wla_guard_->Acquire()) : wla_guard_->FaultReason().empty());
    }

    bool ReleaseWlaMotionServiceForStartup() {
      // At most CheckMode + ReleaseMode + CheckMode, each with a 250ms SDK
      // timeout. Retain the existing five-second service settle interval, with
      // permission checks every 10ms. No retry, lease renewal, or rearm here.
      if (!WlaStartupPermitted()) return false;
      std::string form, name;
      const auto query_result = msc_->CheckMode(form, name);
      if (!WlaStartupPermitted()) return false;
      if (query_result != 0) {
        wla_guard_->Fault("job61877_startup_check_mode_failed");
        return false; // an empty name on query failure is NOT released
      }
      if (name.empty()) return true;
      if (!WlaStartupPermitted()) return false;
      const auto release_result = msc_->ReleaseMode();
      if (!WlaStartupPermitted()) return false;
      if (release_result != 0) {
        wla_guard_->Fault("job61877_startup_release_mode_failed");
        return false;
      }
      for (int i = 0; i < 500; ++i) {
        // A between-row applicability gap is not a dead transport lease.
        // This wait issues no RPC or motor write; each call below still requires
        // a current row. Poll sticky lease faults without extending any time.
        if (!WlaStartupPermitted(false)) return false;
        std::this_thread::sleep_for(std::chrono::milliseconds(10));
      }
      if (!WlaStartupPermitted()) return false;
      form.clear(); name.clear();
      const auto confirm_result = msc_->CheckMode(form, name);
      if (!WlaStartupPermitted()) return false;
      if (confirm_result != 0 || !name.empty()) {
        wla_guard_->Fault("job61877_startup_release_not_confirmed");
        return false;
      }
      return true;
    }

    void StartWlaMotion() {
      if (!wla_guard_ || motor_startup_.Started()) return;
      try {
        if (!WlaStartupPermitted()) return;
        if (!ReleaseMotionServiceForStartup(false)) {
          wla_guard_->Fault("job61877_startup_permission_or_release_failed");
          return;
        }
        // RPCs have finished. Reacquire a CURRENT row, not the ticket from
        // before a blocking call. The atomic authorization commit is short and
        // serialized against receiver STOP/fault, Input, and Control.
        std::lock_guard<std::mutex> lock(wla_control_mutex_);
        const auto row = wla_guard_->Acquire();
        bool authorized = false;
        wla_guard_->PublishIfApplicable(row, [&] {
          if (sonic::signal_stop::NormalWorkAllowed(operator_state.stop) &&
              operator_state.start && WlaLowStateFresh())
            authorized = motor_startup_.Authorize(true);
        });
        if (!authorized) wla_guard_->Fault("job61877_startup_authorization_lost");
        // Keep the explicit start latched through the existing 3s INIT ramp
        // into WAIT_FOR_CONTROL/CONTROL; never substitute a stationary token.
      } catch (...) { wla_guard_->Fault("job61877_startup_exception"); }
    }

    bool ReleaseMotionServiceForStartup(bool scoped_follow) {
      if (wla_guard_) return ReleaseWlaMotionServiceForStartup();''')
    replace(main, "    std::string body_control_run_id_;", '''    std::mutex wla_control_mutex_; // serialize WLA Input/Control operator flags
    job61877::BodyObservation wla_body_observation_; // control-thread-only measured snapshots
    std::shared_ptr<job61877::Guard> wla_guard_;
    job61877::Ticket wla_tick_row_; // control-thread-only, copied into MotorCommand
    std::atomic<bool> wla_wrote_command_{false};
    std::string body_control_run_id_;''')
    replace(main, "    void StopForBodyControlFault(const std::string& fault) {", '''    void StopForBodyControlFault(const std::string& requested_fault) {
      std::string fault = requested_fault;
      // Revoke writer eligibility before status publication or thread shutdown.
      if (wla_guard_) { wla_guard_->Fault(fault); fault = wla_guard_->FaultReason(); }''')
    replace(main, "      int pico_manager_lease_port = 0)", "      int pico_manager_lease_port = 0,\n      std::string wla_session = \"\",\n      bool wla_fixed_endpoint = false)")
    replace(main, "      // Supplying a run id explicitly selects the new physical dual-hand path.", '''      if (!wla_session.empty() || wla_fixed_endpoint) {
        if ((wla_fixed_endpoint && (!wla_session.empty() ||
             zmq_host != "192.168.103.188" || zmq_port != 5556 || zmq_out_port != 5557)) ||
            (!wla_fixed_endpoint && (!job61877::ValidSession(wla_session) || body_control_run_id != wla_session)) ||
            !job61877::ValidSession(body_control_run_id) ||
            input_type != "zmq" || output_type != "zmq" || hand_backend_ != "none" ||
            zmq_topic != job61877::kTopic || zmq_conflate || pico_session_await_follow_ ||
            pico_session_init_on_arm_ || pico_manager_lease_port != 0 ||
            !encoder_file_path.empty() || !planner_file_path.empty() ||
            !playback_input_file_path.empty())
          throw std::invalid_argument("Job61877 requires fixed-endpoint OR bound-session, zmq input/output, wla_pose, hand-backend none, no conflate/encoder/planner/playback/Pico");
        wla_guard_ = std::make_shared<job61877::Guard>(wla_session, job61877::NowNs,
            wla_fixed_endpoint ? job61877::SessionMode::FixedEndpoint : job61877::SessionMode::Bound);
        std::cout << "[WLA] action_session_matching=" << wla_guard_->RequiresSession() << std::endl;
      }
      // Supplying a run id explicitly selects the new physical dual-hand path.''')
    replace(main, "body_control_run_id, input_type, output_type, hand_backend_);", 'body_control_run_id, wla_guard_ ? "zmq_manager" : input_type, output_type, hand_backend_);')
    # Validation above explicitly restricts WLA source; using existing validator
    # here does not grant Pico/physical-hand eligibility at runtime.
    replace(main, '''        input_interface_ = std::make_unique<ZMQEndpointInterface>(
          zmq_host, zmq_port, zmq_topic, zmq_conflate, zmq_verbose
        );''', '''        if (wla_guard_ && (initial_encoder_mode_ != -1 || token_state_data_.size() != 64))
          throw std::invalid_argument("Job61877 requires external-token-only decoder with token64");
        input_interface_ = std::make_unique<ZMQEndpointInterface>(
          zmq_host, zmq_port, zmq_topic, zmq_conflate, zmq_verbose,
          std::shared_ptr<sonic::pico_session::Consumer>{}, wla_guard_
        );''')
    replace(main, "    void LowCommandWriter() {", '''    void LowCommandWriter() {
      if (!wla_guard_) { LowCommandWriterImpl(); return; }
      try { LowCommandWriterImpl(); }
      catch (...) { wla_guard_->Fault("job61877_writer_exception"); }
    }
    void LowCommandWriterImpl() {''')
    replace(main, "        lowcmd_publisher_->Write(dds_low_command);", '''        if (wla_guard_ && !allow_during_signal_stop) {
          wla_guard_->PublishIfApplicable(mc->wla_row, [&] {
            // Signal handler only latches; recheck at the actual write boundary.
            if (sonic::signal_stop::IsStopRequested()) return;
            lowcmd_publisher_->Write(dds_low_command);
            wla_wrote_command_.store(true);
          });
        } else {
          if (wla_guard_ && !wla_wrote_command_.load()) return;
          lowcmd_publisher_->Write(dds_low_command);
        }''')
    replace(main, "    void Stop() {\n      operator_state.stop = true;\n      policy_handover_.Cancel();\n      pose_policy_handover_.Cancel();", '''    void Stop() {
      if (wla_guard_) wla_guard_->Fault(sonic::signal_stop::IsStopRequested()
          ? "job61877_process_signal" : "job61877_controller_stop");
      if (!wla_guard_) {
        operator_state.stop = true;
        policy_handover_.Cancel();
        pose_policy_handover_.Cancel();
      } // WLA cancellation occurs via StopForBodyControlFault after joins.''')
    replace(main, "      CreateDampingCommand();\n      if (lowcmd_publisher_)", '''      // All producer threads have joined. Publish sticky fault from the
      // normal shutdown thread, not from the async signal handler or SUB.
      if (wla_guard_) StopForBodyControlFault(wla_guard_->FaultReason());
      CreateDampingCommand();
      if (lowcmd_publisher_)''')
    replace(main, "    bool InitControl() {", '''    bool InitControl() {
      const auto startup_row = wla_guard_ ? wla_guard_->Acquire() : job61877::Ticket{};
      if (wla_guard_ && (!motor_startup_.Started() || !operator_state.start ||
          !sonic::signal_stop::NormalWorkAllowed(operator_state.stop) || !startup_row)) return false;''')
    replace(main, '''      if (!ls) {
        return false;
      }
      MotorCommand motor_command_tmp;''', '''      if (wla_guard_) {
        const auto now = std::chrono::steady_clock::now();
        if (!ls || low_state_data.timestamp > now ||
            now - low_state_data.timestamp > LOW_STATE_ABSENT_THRESHOLD) {
          wla_guard_->Fault("job61877_init_lowstate_stale");
          return false;
        }
      }
      if (!ls) {
        return false;
      }
      MotorCommand motor_command_tmp;''')
    replace(main, "            if (initial_encoder_mode_ == -1 && !first_token_received_) {",
            "            if (!wla_guard_ && initial_encoder_mode_ == -1 && !first_token_received_) {")
    replace(main, "      time_ += control_dt_;", "      motor_command_tmp.wla_row = startup_row;\n      time_ += control_dt_;")
    replace(main, "    bool GatherInputInterfaceData() {", '''    bool GatherInputInterfaceData() {
      if (wla_guard_) {
        wla_tick_row_ = static_cast<ZMQEndpointInterface*>(input_interface_.get())->AcquireJob61877Row();
        if (!wla_tick_row_) return false; // no row: no inference, no freshness renewal
        std::copy(wla_tick_row_->token.begin(), wla_tick_row_->token.end(), token_state_data_.begin());
        is_using_encoder_ = false;
        first_token_received_ = true;
        return true;
      }''')
    replace(main, "      motor_command_tmp.q_target=pose_resume_handover_.Apply(motor_command_tmp.q_target,control_dt_);", '''      motor_command_tmp.q_target=pose_resume_handover_.Apply(motor_command_tmp.q_target,control_dt_);
      motor_command_tmp.wla_row = wla_tick_row_;
      if (wla_guard_) {
        // Inference latency may have exhausted this row. This is a skipped
        // command, not a fabricated successful application or a row extension.
        return wla_guard_->PublishIfApplicable(wla_tick_row_, [&] {
          motor_command_buffer_.SetData(motor_command_tmp);
        }) || wla_guard_->GetStatus() != job61877::Status::Fault;
      }''')
    replace(main, "    void Input() {", '''    void Input() {
      if (!wla_guard_) { InputImpl(); return; }
      std::lock_guard<std::mutex> lock(wla_control_mutex_);
      try { InputImpl(); }
      catch (...) { wla_guard_->Fault("job61877_input_exception"); }
    }
    void InputImpl() {''')
    replace(main, "    void Control() {", '''    void Control() {
      if (!wla_guard_) { ControlImpl(); return; }
      std::lock_guard<std::mutex> lock(wla_control_mutex_);
      try {
        if (sonic::signal_stop::IsStopRequested()) wla_guard_->Fault("job61877_process_signal");
        const auto fault = wla_guard_->FaultReason();
        if (!fault.empty()) { StopForBodyControlFault(fault); return; }
        ControlImpl();
      } catch (...) { StopForBodyControlFault("job61877_control_exception"); }
    }
    void ControlImpl() {''')
    replace(main, "          if (operator_state.start && (!pico_session_init_on_arm_ || arm_policy_prepared)) {", '''          if (wla_guard_ && !wla_guard_->Acquire()) return;
          if (operator_state.start && (!pico_session_init_on_arm_ || arm_policy_prepared)) {''')
    replace(main, "          if (operator_state.stop) {\n            PublishBodyControlStatus(", '''          if (wla_guard_) {
            // Existing heartbeat is specifically a Pico physical-hand lease.
            // WLA never claims that permission. Fault status still uses it.
            PublishBodyControlStatus(sonic::body_control::State::kArmed, false, "");
          } else if (operator_state.stop) {
            PublishBodyControlStatus(''')
    replace(main, "    G1Deploy(", '''    bool StopRequested() {
      return wla_guard_ ? !wla_guard_->FaultReason().empty() : operator_state.stop;
    }
    void RequestProcessStop() {
      if (wla_guard_) wla_guard_->Fault("job61877_process_signal");
      else operator_state.stop = true;
    }

    G1Deploy(''')
    replace(main, "!custom.operator_state.stop", "!custom.StopRequested()", count=3)
    replace(main, "    custom.operator_state.stop = true;", "    custom.RequestProcessStop();")
    replace(main, "    void Planner() {", "    void Planner() {\n      if (wla_guard_) return; // WLA startup rejects planners")
    replace(main, "          if (!InitControl()) {", "          if (!InitControl()) {\n            if (wla_guard_) return; // never sleep across the transport watchdog")
    replace(main, '  std::string body_control_run_id = "";', '  std::string body_control_run_id = "";\n  std::string wla_session;\n  bool wla_fixed_endpoint = false;')
    replace(main, '    std::cout << "  --planner-file <path>: specify planner file (optional)" << std::endl;', '''    std::cout << "  --wla-fixed-endpoint: Job61877 on 192.168.103.188:5556/wla_pose, output 5557; no shared session; "
                 "keeps deadlines, replay protection and manual start" << std::endl;
    std::cout << "  --wla-session <32-lowercase-hex>: Job61877 leased token64, topic=wla_pose, schema=job61877.lease.v1; "
                 "requires identical body-control-run-id, zmq input/output, hand-backend none, no encoder/planner/conflate/playback/Pico" << std::endl;
    std::cout << "  --planner-file <path>: specify planner file (optional)" << std::endl;''')
    replace(main, '    } else if (std::string(argv[i]) == "--body-control-run-id") {', '''    } else if (std::string(argv[i]) == "--wla-fixed-endpoint") {
      wla_fixed_endpoint = true;
    } else if (std::string(argv[i]) == "--wla-session") {
      if (i + 1 >= argc || !job61877::ValidSession(argv[i + 1])) {
        std::cerr << "Error: --wla-session requires 32 lowercase hex characters" << std::endl;
        return 1;
      }
      wla_session = argv[++i];
    } else if (std::string(argv[i]) == "--body-control-run-id") {''')
    replace(main, '  // Do not initialize DDS or robot resources if a stop signal arrived while', '''  if (wla_fixed_endpoint) {
    if (!wla_session.empty() || !body_control_run_id.empty() ||
        inputType != "zmq" || outputType != "zmq" || handBackend != "none" ||
        zmq_host != "192.168.103.188" || zmq_port != 5556 || zmq_out_port != 5557 ||
        zmq_topic != job61877::kTopic || zmq_conflate ||
        pico_session_await_follow || pico_session_init_on_arm || pico_manager_lease_port != 0 ||
        !encoderFile.empty() || !plannerFile.empty() || !playbackInputFile.empty()) {
      std::cerr << "Error: --wla-fixed-endpoint requires fixed WLA endpoints and no session/run-id, "
                   "Pico, encoder, planner or playback flags" << std::endl;
      return 1;
    }
    // Used only in observations/logs. It is not compared with sender sessions.
    body_control_run_id = job61877::LocalTraceId(job61877::NowNs(), getpid());
  } else if (zmq_topic == job61877::kTopic && wla_session.empty()) {
    std::cerr << "Error: wla_pose requires explicit --wla-fixed-endpoint or --wla-session; "
                 "refusing legacy fallback" << std::endl;
    return 1;
  }

  // Do not initialize DDS or robot resources if a stop signal arrived while''')
    replace(main, "    pico_manager_lease_port\n  );", "    pico_manager_lease_port,\n    wla_session,\n    wla_fixed_endpoint\n  );")
    # Explicitly drain DDS readers while all callback targets are still alive.
    replace(main, '#include <unitree/robot/channel/channel_subscriber.hpp>',
            '#include <unitree/robot/channel/channel_subscriber.hpp>\n'
            '#include "../include/job61877/owned_dds_subscriber.hpp"')
    replace(main, '    ChannelSubscriberPtr<LowState_> lowstate_subscriber_;',
            '    std::unique_ptr<job61877::OwnedDdsSubscriber<LowState_>> lowstate_subscriber_;')
    replace(main, '    ChannelSubscriberPtr<IMUState_> imutorso_subscriber_;',
            '    std::unique_ptr<job61877::OwnedDdsSubscriber<IMUState_>> imutorso_subscriber_;')
    replace(main, 'new ChannelSubscriber<LowState_>(HG_STATE_TOPIC)',
            'new job61877::OwnedDdsSubscriber<LowState_>(HG_STATE_TOPIC)')
    replace(main, 'new ChannelSubscriber<IMUState_>(HG_IMU_TORSO)',
            'new job61877::OwnedDdsSubscriber<IMUState_>(HG_IMU_TORSO)')
    replace(main, '    std::string body_control_run_id_;',
            '    bool stop_completed_ = false; // owner-thread-only, no repeated shutdown writes\n'
            '    std::string body_control_run_id_;')
    replace(main, '        planner_path(planner_file_path) {', '''        planner_path(planner_file_path) {
      // Body-local guard runs BEFORE member unwinding if construction throws.
      const job61877::CleanupOnException construction_cleanup([this] {
        QuiesceForDestruction();
      });''')
    replace(main, '''    ~G1Deploy()
    {
      // CUDA resources are now cleaned up by the PolicyEngine and planner classes automatically
    }''', '''    ~G1Deploy()
    {
      QuiesceForDestruction(); // no service RPC or additional motor write
    }

    void CloseBodyDdsSubscribers() {
      // Owner-thread only: drain native and queued callbacks while targets live.
      if (lowstate_subscriber_) {
        lowstate_subscriber_->CloseChannel();
        lowstate_subscriber_.reset();
      }
      if (imutorso_subscriber_) {
        imutorso_subscriber_->CloseChannel();
        imutorso_subscriber_.reset();
      }
    }

    void CloseBodyDdsChannels() {
      CloseBodyDdsSubscribers();
      if (lowcmd_publisher_) {
        lowcmd_publisher_->CloseChannel();
        lowcmd_publisher_.reset();
      }
    }

    void QuiesceForDestruction() {
      if (stop_completed_) return;
      if (wla_guard_) wla_guard_->Fault("job61877_controller_stop");
      else operator_state.stop = true;
      for (auto* thread : {&pico_startup_thread_ptr_, &input_thread_ptr_,
                           &control_thread_ptr_, &command_writer_ptr_,
                           &planner_thread_ptr_}) {
        if (*thread) {
          (*thread)->Wait();
          thread->reset();
        }
      }
      CloseBodyDdsChannels();
      stop_completed_ = true;
    }''')
    replace(main, '    void Stop() {', '    void Stop() {\n      if (stop_completed_) return;')
    replace(main, '      // All producer threads have joined. Publish sticky fault from the',
            '      CloseBodyDdsSubscribers();\n'
            '      // All producer threads have joined. Publish sticky fault from the')
    replace(main, '      std::cout << "Stop" << std::endl;', '''      if (wla_guard_) std::cout << "[WLA shutdown] motor_startup=" << motor_startup_.Started()
          << " normal_command_written=" << wla_wrote_command_.load() << std::endl;
      CloseBodyDdsChannels();
      stop_completed_ = true;
      std::cout << "Stop" << std::endl;''')
    return texts


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    output = args.output.resolve()
    # Only a NEW direct experiments child; cannot target snapshots or releases.
    if output.parent != (ROOT / "experiments").resolve() or not output.name.startswith("job61877-native-"):
        parser.error("output must be a new experiments/job61877-native-* directory")
    if output.exists():
        parser.error("output already exists; preserve evidence and use a fresh directory")
    texts = candidate_texts()  # all hashes/replacements validated before any write
    for p in BASE.rglob("*"):
        if p.is_symlink():
            raise ValueError(f"baseline symlink requires explicit review: {p}")
    output.mkdir()
    dest = output / "g1_deploy_onnx_ref"
    shutil.copytree(BASE, dest)
    for name, text in texts.items():
        (dest / name).write_text(text)
    include = dest / "include/job61877"
    shutil.copytree(ROOT / "native/job61877", include, ignore=shutil.ignore_patterns("*.md"))
    manifest = {
        "schema": "job61877.native_candidate.v1", "baseline": str(BASE.relative_to(ROOT)),
        "baseline_patched_files_sha256": HASHES,
        "candidate_patched_files_sha256": {n: digest((dest / n).read_bytes()) for n in texts},
        "lease_guard_sha256": digest((include / "lease_guard.hpp").read_bytes()),
        "helper_files_sha256": {str(p.relative_to(dest)): digest(p.read_bytes())
                                for p in include.glob("*.hpp")},
        "generator_sha256": digest(Path(__file__).read_bytes()),
        "wla_fixed_endpoint": {
            "supported": True, "flag": "--wla-fixed-endpoint",
            "host": "192.168.103.188", "command_port": 5556, "output_port": 5557,
            "topic": "wla_pose", "shared_session_matching": False,
            "local_trace_id_only": True, "reject_plan_before_receiver_start": True,
            "wire_session_retained_as_metadata": True,
        },
        "wla_startup": {
            "deferred_until_operator_start_and_current_row": True,
            "callback": "StartWlaMotion", "lowstate_max_age_ms": 500,
            "motion_rpc_timeout_seconds": 0.25, "motion_rpc_calls_max": 3,
            "release_settle_ms": 5000, "settle_poll_ms": 10,
            "init_ramp_seconds": 3.0, "automatic_retry_or_rearm": False,
            "initial_observation_wait_seconds": 300, "active_transport_lease_ms": 100,
            "body_observation_schema": "job61877.body_observation.v1",
            "body_observation_timestamp": "robot_monotonic_dds_receive",
            "sensor_capture_time_verified": False,
        },
        "controller_built": False, "controller_started": False, "physical_stop_verified": False,
    }
    (output / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    print(json.dumps({"candidate": str(dest), "patched_files": len(texts), "controller_started": False}))


if __name__ == "__main__":
    main()
