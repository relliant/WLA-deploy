#!/usr/bin/env python3
"""Generate an isolated native candidate. Never build/run/deploy it."""
from __future__ import annotations
import argparse
import json
from pathlib import Path
import shutil

ROOT = Path(__file__).resolve().parents[2]
BASE = ROOT / "assets/agx-sonic-source-20261012-r1/sonic-controller/src/g1/g1_deploy_onnx_ref"
PATCHED = [
    "include/input_interface/zmq_packed_message_subscriber.hpp",
    "include/input_interface/zmq_endpoint_interface.hpp",
    "src/g1_deploy_onnx_ref.cpp",
    "include/output_interface/zmq_output_handler.hpp",
    "include/robot_parameters.hpp",
]


def base_texts() -> dict[str, str]:
    """The pristine vendor tree, before any md_wla patch is applied.

    Profiles that must not carry the lease-guard layer start here instead of
    from candidate_texts(); this keeps their patch set explicit and leaves the
    historical candidates bit-for-bit reproducible.
    """
    return {name: (BASE / name).read_text() for name in PATCHED}


def candidate_texts() -> dict[str, str]:
    texts = base_texts()

    def replace(name: str, old: str, new: str, count: int = 1) -> None:
        actual = texts[name].count(old)
        if actual != count:
            raise ValueError(f"exact replacement mismatch: {name}: expected {count}, found {actual}: {old!r}")
        texts[name] = texts[name].replace(old, new)

    sub = "include/input_interface/zmq_packed_message_subscriber.hpp"
    replace(sub, "#include <zmq.hpp>", '#include "../md_wla/lease_guard.hpp"\n#include <zmq.hpp>')
    replace(sub, "      int version = 0;", "      std::shared_ptr<const md_wla::Row> wla_row;  // set only by strict production wire parser\n      int version = 0;")
    replace(sub, "    /// Create the ZMQ SUB socket", '''    // Must be configured before Start; legacy decoding remains unchanged.
    void Enablemd_wla(std::function<void(const std::string&)> on_error) {
      if (running_ || topic_ != md_wla::kTopic || conflate_)
        throw std::invalid_argument("md_wla requires wla_pose, no conflate, pre-start configuration");
      wla_error_ = std::move(on_error);
    }

    /// Create the ZMQ SUB socket''')
    replace(sub, "        socket_.reset();\n        return false;", "        socket_.reset();\n        if (wla_error_) wla_error_(\"md_wla_connect_error\");\n        return false;")
    replace(sub, "        size_t packed_size = packed_frame.size();", '''        if (wla_error_) {
          try {
            if (packed_frame.more()) throw std::invalid_argument("multipart_not_allowed");
            auto row = std::make_shared<const md_wla::Row>(
                md_wla::ParsePacket(packed_frame.data(), packed_frame.size()));
            DecodedHeader header;
            header.version = 4; header.endian = "le"; header.count = 1;
            header.wla_row = std::move(row);
            // The endpoint consumes this coherent immutable parsed row; never
            // pass a strict-mode packet to the permissive legacy decoder.
            on_decoded_(topic_, header, {});
            return true;
          } catch (const std::exception& e) {
            wla_error_(std::string("md_wla_wire_error:") + e.what());
            return false;
          } catch (...) {
            wla_error_("md_wla_receive_exception");
            return false;
          }
        }
        size_t packed_size = packed_frame.size();''')
    replace(sub, "        Reconnect();", '''        if (wla_error_) {
          wla_error_("md_wla_zmq_receive_error");
          return false;
        }
        Reconnect();''')
    replace(sub, "    std::string host_;", "    std::function<void(const std::string&)> wla_error_;\n    std::string host_;")

    ep = "include/input_interface/zmq_endpoint_interface.hpp"
    replace(ep, '#include "input_interface.hpp"',
            '#include "input_interface.hpp"\n#include "../md_wla/wla_handover.hpp"\n#include "../md_wla/local_authority.hpp"')
    replace(ep, "    bool start_control = false;    ///< Start control system.",
            "    bool start_control = false;    ///< Start control system.\n"
            "    bool handover_control = false; ///< WLA: hand the body to the streamed tokens.")
    replace(ep, "        start_control = false;", "        start_control = false;\n        handover_control = false;")
    replace(ep, "                case ']': start_control = true; break;",
            "                case ']': start_control = true; break;\n"
            "                case '[': handover_control = true; break; // WLA: hand over to the streamed tokens")

    replace(ep, "std::shared_ptr<sonic::pico_session::Consumer> pico_consumer = {}", "std::shared_ptr<sonic::pico_session::Consumer> pico_consumer = {},\n        std::shared_ptr<md_wla::Guard> wla_guard = {},\n        std::shared_ptr<md_wla::OperatorHandover> wla_handover = {},\n        bool configure_terminal = true,\n        std::shared_ptr<md_wla::LocalAuthority> wla_local = {}")
    replace(ep, "pico_consumer_(std::move(pico_consumer)), is_localhost_(host == LOCALHOST)", "pico_consumer_(std::move(pico_consumer)), wla_guard_(std::move(wla_guard)),\n        wla_handover_(std::move(wla_handover)),\n        configure_terminal_(configure_terminal), wla_local_(std::move(wla_local)), is_localhost_(host == LOCALHOST)")
    replace(ep, "        // Set terminal to non-blocking mode (same as SimpleKeyboard)", '''        if (wla_guard_ && (pico_consumer_ || topic != md_wla::kTopic || use_conflate))
            throw std::invalid_argument("incompatible md_wla endpoint configuration");
        // No-device tests explicitly disable terminal configuration.
        if (configure_terminal_) {
        // Set terminal to non-blocking mode (same as SimpleKeyboard)''')
    replace(ep, "        fcntl(STDIN_FILENO, F_SETFL, O_NONBLOCK);", "        fcntl(STDIN_FILENO, F_SETFL, O_NONBLOCK);\n        }")
    replace(ep, "        // Start background receiving thread", '''        if (wla_guard_) {
            subscriber_->Enablemd_wla([guard=wla_guard_](const std::string& fault) {
                guard->Fault(fault);
            });
        }
        // Start background receiving thread''')
    replace(ep, "        tcsetattr(STDIN_FILENO, TCSANOW, &old_termios_);", "        if (configure_terminal_) tcsetattr(STDIN_FILENO, TCSANOW, &old_termios_);")
    replace(ep, "    // Flag to trigger safety reset in handle_input", '''    md_wla::Ticket Acquiremd_wlaRow() { return wla_guard_ ? wla_guard_->Acquire() : nullptr; }

    // Flag to trigger safety reset in handle_input''')
    replace(ep, "        // Handle safety reset from interface manager", '''        if (wla_guard_) {
            // Fixed source for the entire process. No reference-motion/encoder
            // fallback, stream toggle, heading edits, or fault reset.
            if (stop_control || trigger_safety_reset || toggle_zmq_mode ||
                motion_prev || motion_next || motion_restart || delta_left ||
                delta_right || reinitialize) {
                // Previously silent: an operator key faulted the session without
                // any console line, which made a pending run look like a timeout.
                std::cout << "[WLA] operator input stops the fixed source:"
                          << " stop=" << stop_control
                          << " safety_reset=" << trigger_safety_reset
                          << " toggle_zmq_mode=" << toggle_zmq_mode
                          << " motion_prev=" << motion_prev
                          << " motion_next=" << motion_next
                          << " motion_restart=" << motion_restart
                          << " delta_left=" << delta_left
                          << " delta_right=" << delta_right
                          << " reinitialize=" << reinitialize << std::endl;
                wla_guard_->Fault("md_wla_operator_stop_or_source_change");
                if (wla_local_) wla_local_->Fault("md_wla_operator_stop_or_source_change");
            }
            if (wla_local_ && !wla_local_->FaultReason().empty()) return;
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
            if (!hdr.wla_row) { wla_guard_->Fault("md_wla_legacy_packet_in_strict_mode"); return; }
            if (wla_guard_->Accept(*hdr.wla_row) == md_wla::Result::Accepted) {
                last_accepted_timestamp_.StoreNow();
                last_receive_timestamp_.StoreNow();
            }
            return;
        }
        std::lock_guard<std::mutex> lock(data_mutex_);
        const auto metadata=''')
    replace(ep, "    std::string buffered_pico_metadata_;", "    std::string buffered_pico_metadata_;\n    std::shared_ptr<md_wla::Guard> wla_guard_;\n    std::shared_ptr<md_wla::OperatorHandover> wla_handover_;\n    bool configure_terminal_ = true;\n    std::shared_ptr<md_wla::LocalAuthority> wla_local_;")
    # Do not reset accepted timestamps after the receiver thread starts.
    replace(ep, "        subscriber_->Start();\n        \n        // Initialize streamed motion buffer (reserve large capacity for streaming)\n        ResetStreamedMotion();", "        if (wla_guard_) {\n            ResetStreamedMotion(); // initialize before receiving any strict packet\n            wla_guard_->Start(); // arm only after potentially expensive allocation\n            subscriber_->Start();\n        } else {\n            subscriber_->Start();\n            ResetStreamedMotion(); // preserve legacy initialization order\n        }")

    params = "include/robot_parameters.hpp"
    replace(params, "#include <array>", '#include <array>\n#include "md_wla/lease_guard.hpp"')
    replace(params, "struct MotorCommand {", "struct MotorCommand {\n    md_wla::Ticket wla_row;  // same immutable row used for policy inference\n")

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
            '#include "../include/robot_parameters.hpp"\n#include "../include/md_wla/body_observation.hpp"')
    replace(main, "    void Control() {", '''    void ReportWlaObservationGap(const char* reason, long long lowstate_age_ms) {
      // This stream is the far side's alignment source: while it is quiet the
      // camera frames cannot be paired and their plan runs out. A silent gap is
      // therefore not a missing log line, it is the failure itself.
      const auto now = std::chrono::steady_clock::now();
      if (!wla_obs_gap_open_) {
        wla_obs_gap_open_ = true;
        wla_obs_gap_start_ = now;
        wla_obs_gap_report_ = now;
        std::cout << "[WLA obs] body observation gap starts: " << reason
                  << " lowstate_age_ms=" << lowstate_age_ms << std::endl;
        return;
      }
      if (now - wla_obs_gap_report_ >= std::chrono::seconds(5)) {
        wla_obs_gap_report_ = now;
        std::cout << "[WLA obs] body observation gap continues: " << reason
                  << " lowstate_age_ms=" << lowstate_age_ms << " gap_ms="
                  << std::chrono::duration_cast<std::chrono::milliseconds>(now - wla_obs_gap_start_).count()
                  << std::endl;
      }
    }

    void ReportWlaObservationPublished() {
      if (!wla_obs_gap_open_) return;
      wla_obs_gap_open_ = false;
      std::cout << "[WLA obs] body observation gap ended after "
                << std::chrono::duration_cast<std::chrono::milliseconds>(
                       std::chrono::steady_clock::now() - wla_obs_gap_start_).count()
                << " ms" << std::endl;
    }

    void PublishWlaBodyObservation() {
      if (!wla_guard_) return;
      const auto sample = low_state_buffer_.GetDataWithTime();
      const auto now = std::chrono::steady_clock::now();
      if (!sample.data) { ReportWlaObservationGap("no_lowstate_sample", -1); return; }
      const auto received_ns = std::chrono::duration_cast<std::chrono::nanoseconds>(
          sample.timestamp.time_since_epoch()).count();
      const auto now_ns = std::chrono::duration_cast<std::chrono::nanoseconds>(
          now.time_since_epoch()).count();
      auto packet = wla_body_observation_.Sample(*sample.data, received_ns, now_ns,
          body_control_run_id_, body_controller_boot_id_);
      if (packet.is_null()) {
        ReportWlaObservationGap("sample_rejected",
            std::chrono::duration_cast<std::chrono::milliseconds>(now - sample.timestamp).count());
        return;
      }
      ReportWlaObservationPublished();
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
  if (argc == 2 && std::string(argv[1]) == "--md_wla-build-info") {
    std::cout << R"({"schema":"md_wla.native_build_info.v1","wire_schema":"md_wla.lease.v1","topic":"wla_pose","body_token_dimensions":64,"planner_required":false,"encoder_required":false,"hand_backend_required":"none","fixed_endpoint_supported":true,"zmq_host_configurable":true,"initial_observation_wait_supported":true,"initial_observation_wait_default_seconds":0,"initial_observation_wait_status_logged":true,"controller_constructed":false,"hardware_io":false,"physical_control_ready":false})" << std::endl;
    return 0;
  }
''')
    # WLA reuses the existing atomic StartupAuthorization and the joined startup
    # thread slot; the mutually exclusive Pico paths remain unchanged.
    replace(main, "motor_startup_(pico_session_await_follow || pico_session_init_on_arm)",
            "motor_startup_(pico_session_await_follow || pico_session_init_on_arm || !wla_session.empty() || wla_fixed_endpoint)")
    # The MotionSwitcher RPCs keep the codebase's own 5 s timeout. Shortening them
    # to 250 ms made ReleaseMode answer 3104 (client api timeout). The staged
    # sequence still samples the existing guard and safety conditions before and
    # after each call, but a transient row gap no longer repeats/faults the RPC.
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

    md_wla::StartupSequence::Inputs WlaStartupInputs() {
      std::lock_guard<std::mutex> lock(wla_control_mutex_);
      md_wla::StartupSequence::Inputs input;
      input.now = md_wla::NowNs();
      input.requested = operator_state.start;
      input.stop = !sonic::signal_stop::NormalWorkAllowed(operator_state.stop);
      input.lowstate_fresh = WlaLowStateFresh();
      // Local standing startup has no dependency on a model row or clock map.
      input.guard_fault = wla_local_->FaultReason();
      if (wla_guard_->SenderStopRequested()) input.guard_fault = "md_wla_sender_stop";
      return input;
    }

    md_wla::StartupSequence::Mode QueryWlaStartupMode() {
      md_wla::StartupSequence::Mode result;
      result.code = msc_->CheckMode(result.form, result.name);
      // Log before post-RPC permission checks, so a row gap cannot hide an SDK
      // error the way the old bool-return path did.
      std::cout << "[WLA startup] rpc=CheckMode phase="
                << md_wla::StartupSequence::Name(wla_startup_sequence_.GetPhase())
                << " code=" << result.code << " form='" << result.form
                << "' name='" << result.name << "'" << std::endl;
      return result;
    }

    int ReleaseWlaStartupMode() {
      const auto& mode = wla_startup_sequence_.LastMode();
      std::cout << "[WLA] releasing motion mode: form='" << mode.form
                << "' name='" << mode.name << "'" << std::endl;
      const auto code = msc_->ReleaseMode();
      std::cout << "[WLA startup] rpc=ReleaseMode code=" << code << std::endl;
      return code;
    }

    bool AuthorizeWlaStartup() {
      // Independent local permission, committed under the same authority lock
      // used by the DDS writer and operator revocation. No synthetic row ticket.
      std::lock_guard<std::mutex> lock(wla_control_mutex_);
      return wla_local_->AuthorizeStanding([&] {
        bool authorized = false;
        wla_guard_->PublishLocalUnlessStopped([&] {
          if (sonic::signal_stop::NormalWorkAllowed(operator_state.stop) &&
              operator_state.start && WlaLowStateFresh())
            authorized = motor_startup_.Authorize(true);
        });
        return authorized;
      });
    }

    void ReportWlaWait() {
      // Waiting is now a deployment choice, so waiting must be legible. This runs
      // on the recurrent WLA startup thread and prints at most every five seconds:
      // guard state, the guard's own last rejection reason and the operator flags.
      // It never acquires a row, renews a lease or writes anything.
      if (!wla_guard_ || motor_startup_.Started()) return;
      const auto now = std::chrono::steady_clock::now();
      if (wla_wait_reported_ && now - wla_wait_report_ < std::chrono::seconds(5)) return;
      wla_wait_report_ = now;
      wla_wait_reported_ = true;
      const auto status = wla_guard_->GetStatus();
      if (status == md_wla::Status::Applicable && wla_guard_->Acquire()) return; // feeding normally
      const auto rejection = wla_guard_->LastRejection();
      bool operator_start = false;
      {
        std::lock_guard<std::mutex> lock(wla_control_mutex_);
        operator_start = operator_state.start;
      }
      std::cout << "[WLA wait] no applicable row: guard_status=" << static_cast<int>(status)
                << " last_rejection=" << (rejection.empty() ? "none" : rejection)
                << " operator_start=" << operator_start
                << " lowstate_fresh=" << WlaLowStateFresh()
                << " startup_phase=" << md_wla::StartupSequence::Name(wla_startup_sequence_.GetPhase())
                << " startup_wait=" << wla_startup_sequence_.WaitReason()
                << " initial_observation_wait_s=" << (wla_guard_->InitialObservationWait() / md_wla::kSecond)
                << std::endl;
    }

    void StartWlaMotion() {
      if (!wla_guard_ || motor_startup_.Started()) return;
      ReportWlaWait();
      try {
        const auto before = wla_startup_sequence_.GetPhase();
        const auto result = wla_startup_sequence_.Step(
            [this] { return WlaStartupInputs(); },
            [this] { return QueryWlaStartupMode(); },
            [this] { return ReleaseWlaStartupMode(); },
            [this] { return AuthorizeWlaStartup(); });
        if (before != wla_startup_sequence_.GetPhase())
          std::cout << "[WLA startup] phase="
                    << md_wla::StartupSequence::Name(wla_startup_sequence_.GetPhase())
                    << " wait=" << wla_startup_sequence_.WaitReason() << std::endl;
        if (result == md_wla::StartupSequence::Result::Failed) {
          // Guard::Fault preserves any original stop/expiry reason.
          wla_local_->Fault(wla_startup_sequence_.Fault());
          std::cerr << "[WLA startup] failed_from="
                    << md_wla::StartupSequence::Name(wla_startup_sequence_.FailedFrom())
                    << " last_rpc=" << wla_startup_sequence_.LastRpc()
                    << " rpc_returned=" << wla_startup_sequence_.LastRpcReturned()
                    << " rpc_code=" << wla_startup_sequence_.LastRpcCode()
                    << " fault=" << wla_guard_->FaultReason() << std::endl;
        }
      } catch (...) { wla_local_->Fault("md_wla_startup_exception"); }
    }

    bool ReleaseMotionServiceForStartup(bool scoped_follow) {
      if (wla_guard_) {
        wla_guard_->Fault("md_wla_legacy_startup_path");
        return false; // WLA exclusively uses the phased sequence above
      }''')
    replace(main, "    std::string body_control_run_id_;", '''    std::mutex wla_control_mutex_; // serialize WLA Input/Control operator flags
    md_wla::BodyObservation wla_body_observation_; // control-thread-only measured snapshots
    std::shared_ptr<md_wla::Guard> wla_guard_;
    md_wla::StartupSequence wla_startup_sequence_{false}; // local startup, no model-row gate
    std::shared_ptr<md_wla::LocalAuthority> wla_local_ = std::make_shared<md_wla::LocalAuthority>();
    std::atomic<bool> wla_exit_requested_{false};
    bool wla_motion_fault_reported_ = false; // control-thread-only
    bool wla_model_fault_reported_ = false; // control-thread-only
    md_wla::Ticket wla_tick_row_; // control-thread-only, copied into MotorCommand
    std::atomic<bool> wla_wrote_command_{false};
    std::chrono::steady_clock::time_point wla_obs_gap_start_{}; // control-thread-only
    std::chrono::steady_clock::time_point wla_obs_gap_report_{};
    bool wla_obs_gap_open_ = false;
    std::chrono::steady_clock::time_point wla_wait_report_{}; // startup-thread-only
    bool wla_wait_reported_ = false; // startup-thread-only, names a silent bootstrap
    std::string body_control_run_id_;''')
    replace(main, "    void StopForBodyControlFault(const std::string& fault) {", '''    void StopForBodyControlFault(const std::string& requested_fault) {
      std::string fault = requested_fault;
      if (wla_guard_) {
        wla_local_->Fault(fault);
        wla_guard_->Fault(fault); // model authority remains sticky too
        return; // Control publishes the motion fault and one damping command
      }
      // Revoke writer eligibility before status publication or thread shutdown.
      if (wla_guard_) { wla_guard_->Fault(fault); fault = wla_guard_->FaultReason(); }''')
    replace(main, "      int pico_manager_lease_port = 0)", "      int pico_manager_lease_port = 0,\n      std::string wla_session = \"\",\n      bool wla_fixed_endpoint = false,\n      md_wla::Ns wla_initial_observation_wait_ns = 0)")
    replace(main, "      // Supplying a run id explicitly selects the new physical dual-hand path.", '''      if (!wla_session.empty() || wla_fixed_endpoint) {
        if ((wla_fixed_endpoint && (!wla_session.empty() ||
             !md_wla::ValidIpv4Literal(zmq_host) || zmq_port != 5556 || zmq_out_port != 5557)) ||
            (!wla_fixed_endpoint && (!md_wla::ValidSession(wla_session) || body_control_run_id != wla_session)) ||
            !md_wla::ValidSession(body_control_run_id) ||
            input_type != "zmq" || output_type != "zmq" || hand_backend_ != "none" ||
            zmq_topic != md_wla::kTopic || zmq_conflate || pico_session_await_follow_ ||
            pico_session_init_on_arm_ || pico_manager_lease_port != 0 ||
            !encoder_file_path.empty() || !planner_file_path.empty() ||
            !playback_input_file_path.empty())
          throw std::invalid_argument("md_wla requires fixed-endpoint OR bound-session, zmq input/output, wla_pose, hand-backend none, no conflate/encoder/planner/playback/Pico");
        wla_guard_ = std::make_shared<md_wla::Guard>(wla_session, md_wla::NowNs,
            wla_fixed_endpoint ? md_wla::SessionMode::FixedEndpoint : md_wla::SessionMode::Bound);
        // Fix the bootstrap deadline before the receiver arms. Zero (the default
        // from the entry) waits indefinitely: the operator may still be bringing
        // the sender up, and a missing row never authorizes a write. Never rearm.
        wla_guard_->SetInitialObservationWait(wla_initial_observation_wait_ns);
        std::cout << "[WLA] action_session_matching=" << wla_guard_->RequiresSession()
                  << " initial_observation_wait_s="
                  << (wla_guard_->InitialObservationWait() / md_wla::kSecond)
                  << (wla_guard_->InitialObservationWait() == 0 ? " (wait indefinitely)" : "")
                  << std::endl;
      }
      // Supplying a run id explicitly selects the new physical dual-hand path.''')
    replace(main, "body_control_run_id, input_type, output_type, hand_backend_);", 'body_control_run_id, wla_guard_ ? "zmq_manager" : input_type, output_type, hand_backend_);')
    # Validation above explicitly restricts WLA source; using existing validator
    # here does not grant Pico/physical-hand eligibility at runtime.
    replace(main, '''        input_interface_ = std::make_unique<ZMQEndpointInterface>(
          zmq_host, zmq_port, zmq_topic, zmq_conflate, zmq_verbose
        );''', '''        if (wla_guard_ && (initial_encoder_mode_ != -1 || token_state_data_.size() != 64))
          throw std::invalid_argument("md_wla requires external-token-only decoder with token64");
        input_interface_ = std::make_unique<ZMQEndpointInterface>(
          zmq_host, zmq_port, zmq_topic, zmq_conflate, zmq_verbose,
          std::shared_ptr<sonic::pico_session::Consumer>{}, wla_guard_
        );''')
    replace(main, "    void LowCommandWriter() {", '''    void LowCommandWriter() {
      if (!wla_guard_) { LowCommandWriterImpl(); return; }
      try { LowCommandWriterImpl(); }
      catch (...) { wla_local_->Fault("md_wla_writer_exception"); }
    }
    void LowCommandWriterImpl() {''')
    replace(main, "        lowcmd_publisher_->Write(dds_low_command);", '''        if (wla_guard_ && !allow_during_signal_stop) {
          bool write_failed = false;
          std::string boundary_failure;
          const auto expected = mc->wla_precontrol ? md_wla::LocalAuthority::Mode::Standing
                                                  : md_wla::LocalAuthority::Mode::Model;
          const auto validate = [&]() -> std::string {
            if (sonic::signal_stop::IsStopRequested()) return "md_wla_process_signal";
            if (!WlaLowStateFresh()) return "md_wla_writer_lowstate_stale";
            const auto now_ns = md_wla::NowNs();
            if (mc->wla_created_ns <= 0 || now_ns < mc->wla_created_ns ||
                now_ns - mc->wla_created_ns >= md_wla::kStandWriteFreshNs)
              return "md_wla_command_buffer_stale";
            if (mc->wla_precontrol && mc->wla_row) return "md_wla_local_target_has_model_ticket";
            return {};
          };
          wla_local_->PublishIfAuthorized(expected, validate, [&] {
          const auto publish = [&] {
            // The guard mutex may have delayed us after the first validation.
            // Recheck immediately before DDS IO, without recursively faulting either lock.
            boundary_failure = validate();
            if (!boundary_failure.empty()) return;
            wla_dds_attempts_.fetch_add(1);
            if (!lowcmd_publisher_->Write(dds_low_command)) {
              wla_dds_rejected_.fetch_add(1);
              write_failed = true;
              return;
            }
            wla_wrote_command_.store(true);
          };
          if (mc->wla_precontrol) wla_guard_->PublishLocalUnlessStopped(publish);
          else if (!wla_guard_->PublishIfApplicable(mc->wla_row, publish))
            wla_dds_guard_skipped_.fetch_add(1);
          });
          // The callback runs under the guard lock; fault only after it returns.
          if (!boundary_failure.empty()) wla_local_->Fault(boundary_failure);
          if (write_failed) {
            wla_local_->Fault("md_wla_dds_write_failed");
            std::cerr << "[WLA write] SDK rejected normal command: attempts="
                      << wla_dds_attempts_.load() << " accepted=" << wla_dds_accepted_.load()
                      << " rejected=" << wla_dds_rejected_.load() << std::endl;
          }
        } else {
          if (wla_guard_ && !wla_wrote_command_.load()) return;
          lowcmd_publisher_->Write(dds_low_command);
        }''')
    replace(main, "    void Stop() {\n      operator_state.stop = true;\n      policy_handover_.Cancel();\n      pose_policy_handover_.Cancel();", '''    void Stop() {
      if (wla_guard_) wla_guard_->Fault(sonic::signal_stop::IsStopRequested()
          ? "md_wla_process_signal" : "md_wla_controller_stop");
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
      if (wla_guard_ && (!motor_startup_.Started() || !operator_state.start ||
          !sonic::signal_stop::NormalWorkAllowed(operator_state.stop) ||
          wla_local_->GetMode() != md_wla::LocalAuthority::Mode::Standing)) return false;''')
    replace(main, '''      if (!ls) {
        return false;
      }
      MotorCommand motor_command_tmp;''', '''      if (wla_guard_) {
        const auto now = std::chrono::steady_clock::now();
        if (!ls || low_state_data.timestamp > now ||
            now - low_state_data.timestamp > LOW_STATE_ABSENT_THRESHOLD) {
          wla_local_->Fault("md_wla_init_lowstate_stale");
          return false;
        }
      }
      if (!ls) {
        return false;
      }
      MotorCommand motor_command_tmp;''')
    replace(main, "            if (initial_encoder_mode_ == -1 && !first_token_received_) {",
            "            if (!wla_guard_ && initial_encoder_mode_ == -1 && !first_token_received_) {")
    replace(main, "      time_ += control_dt_;", "      motor_command_tmp.wla_created_ns = md_wla::NowNs();\n      time_ += control_dt_;")
    replace(main, "    bool GatherInputInterfaceData() {", '''    bool GatherInputInterfaceData() {
      if (wla_guard_) {
        wla_tick_row_ = static_cast<ZMQEndpointInterface*>(input_interface_.get())->Acquiremd_wlaRow();
        if (!wla_tick_row_) return false; // no row: no inference, no freshness renewal
        std::copy(wla_tick_row_->token.begin(), wla_tick_row_->token.end(), token_state_data_.begin());
        is_using_encoder_ = false;
        first_token_received_ = true;
        return true;
      }''')
    replace(main, "      motor_command_tmp.q_target=pose_resume_handover_.Apply(motor_command_tmp.q_target,control_dt_);", '''      motor_command_tmp.q_target=pose_resume_handover_.Apply(motor_command_tmp.q_target,control_dt_);
      motor_command_tmp.wla_row = wla_tick_row_;
      motor_command_tmp.wla_created_ns = md_wla::NowNs();
      if (wla_guard_) {
        // Inference latency may have exhausted this row. This is a skipped
        // command, not a fabricated successful application or a row extension.
        return wla_guard_->PublishIfApplicable(wla_tick_row_, [&] {
          motor_command_buffer_.SetData(motor_command_tmp);
        }) || wla_guard_->GetStatus() != md_wla::Status::Fault;
      }''')
    replace(main, "    void Input() {", '''    void Input() {
      if (!wla_guard_) { InputImpl(); return; }
      std::lock_guard<std::mutex> lock(wla_control_mutex_);
      try { InputImpl(); }
      catch (...) { wla_local_->Fault("md_wla_input_exception"); }
    }
    void InputImpl() {''')
    replace(main, "    void Control() {", '''    void Control() {
      if (!wla_guard_) { ControlImpl(); return; }
      std::lock_guard<std::mutex> lock(wla_control_mutex_);
      try {
        // The measured stream and agent owner stay alive after a motion fault.
        PublishWlaBodyObservation();
        if (sonic::signal_stop::IsStopRequested()) wla_local_->Fault("md_wla_process_signal");
        const auto model_fault = wla_guard_->FaultReason();
        if (!model_fault.empty() && !wla_model_fault_reported_) {
          wla_model_fault_reported_ = true;
          std::cout << "[WLA model unavailable] fault=" << model_fault
                    << "; model session remains faulted; local standing authority is separate" << std::endl;
        }
        if (wla_guard_->SenderStopRequested()) wla_local_->Fault("md_wla_sender_stop");
        if (model_fault == "md_wla_sender_stop" ||
            (wla_local_->GetMode() == md_wla::LocalAuthority::Mode::Model && !model_fault.empty()))
          wla_local_->Fault(model_fault);
        const auto local_fault = wla_local_->FaultReason();
        if (!local_fault.empty()) {
          if (!wla_motion_fault_reported_) {
            wla_motion_fault_reported_ = true;
            body_control_estop_latched_ = true;
            body_control_fault_latched_ = local_fault;
            CreateDampingCommand();
            WriteLowCommandOnce(true); // one damping command, never a model hold
            std::cout << "[WLA motion stopped] fault=" << local_fault
                      << "; observations remain active; no automatic rearm; Ctrl+C exits" << std::endl;
          }
          PublishBodyControlStatus(sonic::body_control::State::kFault, true, local_fault);
          return;
        }
        ControlImpl();
      } catch (...) { StopForBodyControlFault("md_wla_control_exception"); }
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
      return wla_guard_ ? wla_exit_requested_.load() : operator_state.stop;
    }
    void RequestProcessStop() {
      if (wla_guard_) {
        wla_exit_requested_.store(true);
        wla_local_->Fault("md_wla_process_signal");
        wla_guard_->Fault("md_wla_process_signal");
      }
      else operator_state.stop = true;
    }

    G1Deploy(''')
    replace(main, "!custom.operator_state.stop", "!custom.StopRequested()", count=3)
    replace(main, "    custom.operator_state.stop = true;", "    custom.RequestProcessStop();")
    replace(main, "    void Planner() {", "    void Planner() {\n      if (wla_guard_) return; // WLA startup rejects planners")
    replace(main, "          if (!InitControl()) {", "          if (!InitControl()) {\n            if (wla_guard_) return; // never sleep across the transport watchdog")
    replace(main, '  std::string body_control_run_id = "";', '  std::string body_control_run_id = "";\n  std::string wla_session;\n  bool wla_fixed_endpoint = false;\n  md_wla::Ns wla_initial_observation_wait_ns = 0;')
    replace(main, '    std::cout << "  --planner-file <path>: specify planner file (optional)" << std::endl;', '''    std::cout << "  --wla-fixed-endpoint: md_wla on <--zmq-host ipv4>:5556/wla_pose, output 5557; no shared session; "
                 "keeps deadlines, replay protection and manual start" << std::endl;
    std::cout << "  --wla-session <32-lowercase-hex>: md_wla leased token64, topic=wla_pose, schema=md_wla.lease.v1; "
                 "requires identical body-control-run-id, zmq input/output, hand-backend none, no encoder/planner/conflate/playback/Pico" << std::endl;
    std::cout << "  --wla-initial-observation-wait-s <seconds>: md_wla only; how long the receiver may stay armed "
                 "without one admitted row. Default 0 = wait indefinitely (a missing row still authorizes nothing); "
                 "a positive value fails closed as md_wla_initial_observation_wait_timeout" << std::endl;
    std::cout << "  --planner-file <path>: specify planner file (optional)" << std::endl;''')
    replace(main, '    } else if (std::string(argv[i]) == "--body-control-run-id") {', '''    } else if (std::string(argv[i]) == "--wla-fixed-endpoint") {
      wla_fixed_endpoint = true;
    } else if (std::string(argv[i]) == "--wla-session") {
      if (i + 1 >= argc || !md_wla::ValidSession(argv[i + 1])) {
        std::cerr << "Error: --wla-session requires 32 lowercase hex characters" << std::endl;
        return 1;
      }
      wla_session = argv[++i];
    } else if (std::string(argv[i]) == "--wla-initial-observation-wait-s") {
      // How long the receiver may sit armed without one admitted row. 0 waits
      // indefinitely, which is the default: bring-up order is the operator's, and
      // the bootstrap never authorizes anything. An explicit bound is available
      // for runs that must fail closed instead of waiting for a late sender.
      if (i + 1 >= argc) {
        std::cerr << "Error: --wla-initial-observation-wait-s requires 0 or a decimal number of seconds" << std::endl;
        return 1;
      }
      const std::string wait_seconds = argv[++i];
      if (wait_seconds.empty() || wait_seconds.size() > 8 ||
          !std::all_of(wait_seconds.begin(), wait_seconds.end(),
                       [](char c) { return c >= '0' && c <= '9'; })) {
        std::cerr << "Error: --wla-initial-observation-wait-s accepts digits only (0 = wait indefinitely)" << std::endl;
        return 1;
      }
      wla_initial_observation_wait_ns = std::stoll(wait_seconds) * md_wla::kSecond;
    } else if (std::string(argv[i]) == "--body-control-run-id") {''')
    replace(main, '  // Do not initialize DDS or robot resources if a stop signal arrived while', '''  if (!wla_fixed_endpoint && wla_session.empty() && wla_initial_observation_wait_ns != 0) {
    std::cerr << "Error: --wla-initial-observation-wait-s requires --wla-fixed-endpoint "
                 "or --wla-session; a legacy run has no md_wla guard to bound" << std::endl;
    return 1;
  }
  if (wla_fixed_endpoint) {
    if (!wla_session.empty() ||
        inputType != "zmq" || outputType != "zmq" || handBackend != "none" ||
        !md_wla::ValidIpv4Literal(zmq_host) || zmq_port != 5556 || zmq_out_port != 5557 ||
        zmq_topic != md_wla::kTopic || zmq_conflate ||
        pico_session_await_follow || pico_session_init_on_arm || pico_manager_lease_port != 0 ||
        !encoderFile.empty() || !plannerFile.empty() || !playbackInputFile.empty()) {
      std::cerr << "Error: --wla-fixed-endpoint requires fixed WLA endpoints and no session, "
                   "Pico, encoder, planner or playback flags" << std::endl;
      return 1;
    }
    // The body-control run id is compared against every receiver's own run id, so
    // an operator may pin it explicitly (as --body-control-run-id, 32 lowercase
    // hex) instead of accepting a per-process value that changes on restart.
    if (body_control_run_id.empty()) {
      body_control_run_id = md_wla::LocalTraceId(md_wla::NowNs(), getpid());
    } else if (!md_wla::ValidSession(body_control_run_id)) {
      std::cerr << "Error: --body-control-run-id requires 32 lowercase hex characters" << std::endl;
      return 1;
    }
    std::cout << "[WLA] body_control_run_id=" << body_control_run_id
              << " (share it with the hand agent --run-id; it is also in the status heartbeat)"
              << std::endl;
  } else if (zmq_topic == md_wla::kTopic && wla_session.empty()) {
    std::cerr << "Error: wla_pose requires explicit --wla-fixed-endpoint or --wla-session; "
                 "refusing legacy fallback" << std::endl;
    return 1;
  }

  // Do not initialize DDS or robot resources if a stop signal arrived while''')
    replace(main, "    pico_manager_lease_port\n  );", "    pico_manager_lease_port,\n    wla_session,\n    wla_fixed_endpoint,\n    wla_initial_observation_wait_ns\n  );")
    # Explicitly drain DDS readers while all callback targets are still alive.
    replace(main, '#include <unitree/robot/channel/channel_subscriber.hpp>',
            '#include <unitree/robot/channel/channel_subscriber.hpp>\n'
            '#include "../include/md_wla/owned_dds_subscriber.hpp"')
    replace(main, '    ChannelSubscriberPtr<LowState_> lowstate_subscriber_;',
            '    std::unique_ptr<md_wla::OwnedDdsSubscriber<LowState_>> lowstate_subscriber_;')
    replace(main, '    ChannelSubscriberPtr<IMUState_> imutorso_subscriber_;',
            '    std::unique_ptr<md_wla::OwnedDdsSubscriber<IMUState_>> imutorso_subscriber_;')
    replace(main, 'new ChannelSubscriber<LowState_>(HG_STATE_TOPIC)',
            'new md_wla::OwnedDdsSubscriber<LowState_>(HG_STATE_TOPIC)')
    replace(main, 'new ChannelSubscriber<IMUState_>(HG_IMU_TORSO)',
            'new md_wla::OwnedDdsSubscriber<IMUState_>(HG_IMU_TORSO)')
    replace(main, '    std::string body_control_run_id_;',
            '    bool stop_completed_ = false; // owner-thread-only, no repeated shutdown writes\n'
            '    std::string body_control_run_id_;')
    replace(main, '        planner_path(planner_file_path) {', '''        planner_path(planner_file_path) {
      // Body-local guard runs BEFORE member unwinding if construction throws.
      const md_wla::CleanupOnException construction_cleanup([this] {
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
      if (wla_guard_) wla_guard_->Fault("md_wla_controller_stop");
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
          << " normal_command_written=" << wla_wrote_command_.load()
          << " guard_status=" << static_cast<int>(wla_guard_->GetStatus())
          << " guard_fault=" << (wla_guard_->FaultReason().empty() ? "none" : wla_guard_->FaultReason())
          << std::endl;
      CloseBodyDdsChannels();
      stop_completed_ = true;
      std::cout << "Stop" << std::endl;''')
    # --- md_wla r10: stand dwell + explicit handover, and the enable it gates ---
    replace(main, "    md_wla::Ticket wla_tick_row_; // control-thread-only, copied into MotorCommand",
            "    md_wla::Ticket wla_tick_row_; // control-thread-only, copied into MotorCommand\n"
            "    std::shared_ptr<md_wla::OperatorHandover> wla_handover_; // operator key <-> control loop\n"
            "    std::uint64_t wla_stand_entered_seq_ = 0; // presses before the ramp do not count\n"
            "    bool wla_stand_reported_ = false;\n"
            "    bool wla_handover_done_ = false;\n"
            "    std::chrono::steady_clock::time_point wla_stand_reached_{};")
    replace(main, "        wla_guard_->SetInitialObservationWait(wla_initial_observation_wait_ns);",
            "        wla_guard_->SetInitialObservationWait(wla_initial_observation_wait_ns);\n"
            "        wla_handover_ = std::make_shared<md_wla::OperatorHandover>();")
    replace(main, "          std::shared_ptr<sonic::pico_session::Consumer>{}, wla_guard_\n        );",
            "          std::shared_ptr<sonic::pico_session::Consumer>{}, wla_guard_, wla_handover_, true, wla_local_\n        );")
    replace(main, "            wla_wrote_command_.store(true);",
            "            wla_wrote_command_.store(true);\n"
            "            if (wla_handover_)\n"
            "              wla_handover_->last_applied_ns.store(std::chrono::duration_cast<std::chrono::nanoseconds>(\n"
            "                  std::chrono::steady_clock::now().time_since_epoch()).count());")
    replace(main, '''          if (wla_guard_ && !wla_guard_->Acquire()) return;
          if (operator_state.start && (!pico_session_init_on_arm_ || arm_policy_prepared)) {''', '''          if (wla_guard_ && !wla_guard_->Acquire()) return;
          // Standing dwell: the startup ramp has reached the default standing pose and
          // nothing of the stream is applied until the operator hands the body over.
          // Only a press seen after this point counts, so a key pressed during the ramp
          // cannot collapse the dwell it was meant to create. The rest of this case
          // still runs, so the heartbeat keeps flowing while we stand.
          bool wla_handover_ready = true;
          if (wla_guard_) {
            if (!wla_stand_reported_) {
              wla_stand_reported_ = true;
              wla_stand_reached_ = std::chrono::steady_clock::now();
              wla_stand_entered_seq_ = wla_handover_ ? wla_handover_->press_seq.load() : 0;
              std::cout << "[WLA stand] default standing pose reached; press [ to hand over to Thor tokens"
                        << std::endl;
            }
            wla_handover_ready = wla_handover_ &&
                wla_handover_->press_seq.load() > wla_stand_entered_seq_;
          }
          if (wla_handover_ready && operator_state.start && (!pico_session_init_on_arm_ || arm_policy_prepared)) {
            if (wla_guard_) {
              wla_handover_done_ = true;
              std::cout << "[WLA stand] handover: applying Thor tokens after "
                        << std::chrono::duration_cast<std::chrono::milliseconds>(
                               std::chrono::steady_clock::now() - wla_stand_reached_).count()
                        << " ms of standing" << std::endl;
            }''')
    replace(main, '''          if (wla_guard_) {
            // Existing heartbeat is specifically a Pico physical-hand lease.
            // WLA never claims that permission. Fault status still uses it.
            PublishBodyControlStatus(sonic::body_control::State::kArmed, false, "");
          } else if (operator_state.stop) {''', '''          if (wla_guard_) {
            // Before the handover this heartbeat must NOT read as enabled: the hand
            // agent force-disarms on any other state, which is exactly the gate that
            // keeps the hands still while the body stands. After it, enabled attests
            // the same fact the legacy evaluator attests: a completed control tick
            // whose applied row reached the motors inside its freshness limit.
            const auto applied_ns = wla_handover_ ? wla_handover_->last_applied_ns.load() : 0;
            const auto steady_ns = std::chrono::duration_cast<std::chrono::nanoseconds>(
                std::chrono::steady_clock::now().time_since_epoch()).count();
            const bool applied_fresh = applied_ns > 0 && steady_ns > applied_ns &&
                steady_ns - applied_ns <= md_wla::kHandoverEnableFreshnessNs;
            PublishBodyControlStatus(
                (wla_handover_done_ && applied_fresh)
                    ? sonic::body_control::State::kEnabled
                    : sonic::body_control::State::kArmed,
                false, "");
          } else if (operator_state.stop) {''')
    replace(main, "          << \" guard_status=\" << static_cast<int>(wla_guard_->GetStatus())",
            "          << \" stand_reached=\" << wla_stand_reported_\n"
            "          << \" handover=\" << (wla_handover_done_ ? \"yes\" : \"no\")\n"
            "          << \" guard_status=\" << static_cast<int>(wla_guard_->GetStatus())")
    replace(main, '''    std::cout << "  --wla-initial-observation-wait-s <seconds>: md_wla only; how long the receiver may stay armed "''',
            '''    std::cout << "  WLA operator keys: ] requests takeover and ramps to the default standing pose, "'''
            '''                 "[ hands the body to the streamed tokens once that pose is held, o stops" << std::endl;'''
            '''    std::cout << "  --wla-initial-observation-wait-s <seconds>: md_wla only; how long the receiver may stay armed "''')

    replace(ep, "    md_wla::Ticket Acquiremd_wlaRow() { return wla_guard_ ? wla_guard_->Acquire() : nullptr; }",
            "    md_wla::Ticket Acquiremd_wlaRow() { return wla_guard_ ? wla_guard_->Acquire() : nullptr; }\n\n"
            "    // The control loop consumes only presses seen after the standing ramp.\n"
            "    const md_wla::OperatorHandover* WlaHandover() const { return wla_handover_.get(); }")
    replace(ep, '''            if (row && start_control) {
                std::lock_guard<std::mutex> lock(current_motion_mutex);
                operator_state.start = true;
                operator_state.play = true;
            }''', '''            // Both operator keys are LATCHED, never sampled at a 20 ms row window.
            // Over a jittery link a keypress regularly landed in the gap between two
            // rows and vanished with no console line (operator_start stayed 0). The
            // keys record intent only: a motor is still authorized exclusively
            // against a CURRENT row inside WlaStartupPermitted(), and the handover is
            // still decided by the control loop after the standing ramp.
            if (start_control) {
                std::lock_guard<std::mutex> lock(current_motion_mutex);
                if (!operator_state.start)
                    std::cout << "[WLA key] takeover requested (row_current=" << (row ? 1 : 0)
                              << "): motors still need a current row" << std::endl;
                operator_state.start = true;
                operator_state.play = true;
            }
            if (handover_control) {
                if (wla_handover_) {
                    const auto press = wla_handover_->press_seq.fetch_add(1) + 1;
                    std::cout << "[WLA key] handover requested (press " << press
                              << ", row_current=" << (row ? 1 : 0) << ")" << std::endl;
                }
            }''')

    replace(main, '#include "../include/md_wla/body_observation.hpp"',
            '#include "../include/md_wla/body_observation.hpp"\n#include "../include/md_wla/wla_handover.hpp"')
    # r13: a buffered ramp target is not proof of standing. Renew only local
    # precontrol targets with a CURRENT guard ticket, require measured convergence
    # plus successful DDS writes, and blend the handover in joint space.
    replace(main, '#include "../include/md_wla/wla_handover.hpp"',
            '#include "../include/md_wla/wla_handover.hpp"\n'
            '#include "../include/md_wla/local_authority.hpp"\n'
            '#include "../include/md_wla/standing_transition.hpp"\n'
            '#include "../include/md_wla/startup_sequence.hpp"')
    replace(params, '    md_wla::Ticket wla_row;  // same immutable row used for policy inference',
            '    md_wla::Ticket wla_row;  // same immutable row used for policy inference\n'
            '    bool wla_precontrol = false; // local standing ramp/hold, never a model target\n'
            '    md_wla::Ns wla_created_ns = 0; // local buffer freshness, not model validity\n'
            '    bool wla_model_ready = false; // joint-space handover has completed')
    replace(main, '    bool wla_handover_done_ = false;',
            '    bool wla_handover_done_ = false;\n'
            '    md_wla::StandingTransition<G1_NUM_MOTOR> wla_standing_;\n'
            '    std::atomic<md_wla::Ns> wla_stand_written_ns_{0};\n'
            '    std::atomic<md_wla::Ns> wla_model_written_ns_{0};\n'
            '    std::atomic<std::uint64_t> wla_dds_attempts_{0}, wla_dds_accepted_{0}, wla_dds_rejected_{0};\n'
            '    std::atomic<std::uint64_t> wla_dds_guard_skipped_{0};\n'
            '    std::atomic<md_wla::Ns> wla_last_dds_accepted_ns_{0}, wla_max_dds_gap_ns_{0};\n'
            '    std::uint64_t wla_stand_buffered_ = 0; // control-thread-only\n'
            '    md_wla::Ns wla_stand_report_ns_ = 0; // control-thread-only')
    # Record only successful writes, never buffer construction or attempted sends.
    replace(main, '            wla_wrote_command_.store(true);', '''            wla_wrote_command_.store(true);
            const auto written_ns = md_wla::NowNs();
            wla_dds_accepted_.fetch_add(1);
            const auto previous_write_ns = wla_last_dds_accepted_ns_.exchange(written_ns);
            // One recurrent writer owns these updates; shutdown reads after join.
            if (previous_write_ns > 0 && written_ns >= previous_write_ns)
              wla_max_dds_gap_ns_.store(std::max(wla_max_dds_gap_ns_.load(), written_ns - previous_write_ns));
            if (mc->wla_precontrol) wla_stand_written_ns_.store(written_ns);
            if (mc->wla_model_ready) wla_model_written_ns_.store(written_ns);''')
    replace(main, '    bool InitControl() {', '''    void ReportWlaStandProgress(const LowState_& state, bool force) {
      const auto now_ns = md_wla::NowNs();
      if (!force && wla_stand_report_ns_ > 0 && now_ns - wla_stand_report_ns_ < md_wla::kSecond) return;
      wla_stand_report_ns_ = now_ns;
      const auto progress = wla_standing_.Inspect(now_ns);
      std::size_t error_joint = 0, velocity_joint = 0;
      double maximum_error = 0.0, maximum_velocity = 0.0;
      for (std::size_t joint = 0; joint < G1_NUM_MOTOR; ++joint) {
        const auto error = std::abs(default_angles[joint] - state.motor_state()[joint].q());
        const auto velocity = std::abs(static_cast<double>(state.motor_state()[joint].dq()));
        if (error > maximum_error) { maximum_error = error; error_joint = joint; }
        if (velocity > maximum_velocity) { maximum_velocity = velocity; velocity_joint = joint; }
      }
      const auto written_ns = wla_stand_written_ns_.load();
      const auto write_age_ms = written_ns > 0 && written_ns <= now_ns ? (now_ns - written_ns) / 1000000 : -1;
      const auto sample = low_state_buffer_.GetDataWithTime();
      const auto lowstate_age_ms = std::chrono::duration_cast<std::chrono::milliseconds>(
          std::chrono::steady_clock::now() - sample.timestamp).count();
      std::cout << "[WLA stand progress] final=" << force
                << " wall_ms=" << progress.wall_elapsed_ns / 1000000
                << " ramp_ms=" << progress.ramp_elapsed_ns / 1000000 << "/3000"
                << " stable_ms=" << progress.stable_elapsed_ns / 1000000 << "/500"
                << " stand_buffered=" << wla_stand_buffered_
                << " sdk_attempts=" << wla_dds_attempts_.load()
                << " sdk_accepted=" << wla_dds_accepted_.load()
                << " sdk_rejected=" << wla_dds_rejected_.load()
                << " guard_skipped=" << wla_dds_guard_skipped_.load()
                << " stand_write_age_ms=" << write_age_ms
                << " max_dds_gap_ms=" << wla_max_dds_gap_ns_.load() / 1000000
                << " lowstate_age_ms=" << lowstate_age_ms
                << " mode_machine=" << static_cast<int>(mode_machine_)
                << " mode_pr=" << static_cast<int>(mode_pr_)
                << " max_error_rad=" << maximum_error
                << " error_joint=" << error_joint << ":" << md_wla::BodyJointNames()[error_joint]
                << " measured_q=" << state.motor_state()[error_joint].q()
                << " goal_q=" << default_angles[error_joint]
                << " last_prepared_q=" << progress.last_prepared_target[error_joint]
                << " kp=" << kps[error_joint] << " kd=" << kds[error_joint]
                << " max_velocity_rad_s=" << maximum_velocity
                << " velocity_joint=" << velocity_joint << ":" << md_wla::BodyJointNames()[velocity_joint]
                << " sdk_success_is_not_actuator_ack=1" << std::endl;
    }

    bool InitControl() {''')
    replace(main, '      time_ += control_dt_;', '''      if (wla_guard_) {
        try {
          md_wla::StandingTransition<G1_NUM_MOTOR>::Pose measured{}, velocity{}, goal{};
          for (int i = 0; i < G1_NUM_MOTOR; ++i) {
            measured[i] = ls->motor_state()[i].q();
            velocity[i] = ls->motor_state()[i].dq();
            goal[i] = static_cast<float>(default_angles[i]);
          }
          const auto step = wla_standing_.Prepare(md_wla::NowNs(), measured, velocity, goal,
                                                 wla_stand_written_ns_.load());
          motor_command_tmp.q_target = step.target;
          motor_command_tmp.wla_precontrol = true;
          ReportWlaStandProgress(*ls, false);
          // Publish under the acquired ticket; never re-stamp an old policy
          // output. DDS writer revalidates the same ticket at its write boundary.
          if (!wla_local_->PublishIfAuthorized(md_wla::LocalAuthority::Mode::Standing,
              [&]() -> std::string {
                if (sonic::signal_stop::IsStopRequested()) return "md_wla_process_signal";
                if (!WlaLowStateFresh()) return "md_wla_init_lowstate_stale";
                return {};
              }, [&] {
                motor_command_buffer_.SetData(motor_command_tmp);
                ++wla_stand_buffered_;
              })) return false;
          if (step.ready && program_state_ == ProgramState::INIT) {
            program_state_ = ProgramState::WAIT_FOR_CONTROL;
            std::cout << "[WLA stand] measured joints converged: max_error_rad="
                      << step.position_error << " max_velocity_rad_s=" << step.velocity
                      << "; precontrol SDK writes accepted (not actuator acknowledgments)" << std::endl;
          }
          // INIT continues publishing its disarmed heartbeat while ramping;
          // WAIT uses the result as the measured handover gate.
          return program_state_ == ProgramState::INIT || step.ready;
        } catch (const std::exception& e) {
          ReportWlaStandProgress(*ls, true);
          std::cerr << "[WLA stand] convergence failed: " << e.what() << std::endl;
          wla_local_->Fault("md_wla_stand_convergence_failed");
          return false;
        }
      }
      time_ += control_dt_;''')
    # Unlike r11, WAIT actively regenerates the default-angle local command every
    # control tick, rather than retaining an INIT ticket that soon expires.
    replace(main, '''          // Standing dwell: the startup ramp has reached the default standing pose and''',
            '''          if (wla_guard_ && !InitControl()) {
            // A press during lost convergence must not wait for later recovery.
            if (wla_handover_) wla_stand_entered_seq_ = wla_handover_->press_seq.load();
            PublishBodyControlStatus(sonic::body_control::State::kArmed, false, "");
            return; // keep holding, but do not accept [ before measured convergence
          }
          // Standing dwell: the startup ramp has reached the default standing pose and''')
    replace(main, '[WLA stand] default standing pose reached; press [ to hand over to Thor tokens',
            '[WLA stand] joint targets verified and held; press [ for blended Thor handover')
    replace(main, '''            if (wla_guard_) {
              wla_handover_done_ = true;''', '''            if (wla_guard_) {
              // Control/Input share a mutex, so this consumes exactly the observed press.
              const auto handover_press = wla_handover_->press_seq.load();
              wla_stand_entered_seq_ = handover_press;
              const auto held = motor_command_buffer_.GetDataWithTime().data;
              const auto now_ns = md_wla::NowNs();
              const auto written_ns = wla_stand_written_ns_.load();
              if (!held || !held->wla_precontrol || written_ns <= 0 || written_ns > now_ns ||
                  now_ns - written_ns >= md_wla::kStandWriteFreshNs) return;
              const auto row = wla_guard_->Acquire();
              if (!row) {
                // Consume this intent. Communication returning must not trigger a delayed handover.
                std::cout << "[WLA handover refused] no current model row; staying local; press [ again" << std::endl;
                return;
              }
              if (!wla_local_->Handover([&] {
                    return wla_guard_->PublishIfApplicable(row, [&] {
                      wla_standing_.BeginHandover(now_ns, held->q_target);
                    });
                  })) return;
              wla_handover_done_ = true;''')
    replace(main, '      motor_command_tmp.wla_row = wla_tick_row_;', '''      if (wla_guard_) {
        motor_command_tmp.q_target = wla_standing_.Blend(md_wla::NowNs(), motor_command_tmp.q_target);
        // Position transition has its own bounded rate. Do not retain an
        // unrelated decoder feed-forward joint velocity during the blend.
        motor_command_tmp.dq_target.fill(0.0F);
        motor_command_tmp.wla_model_ready = wla_standing_.BlendComplete();
      }
      motor_command_tmp.wla_row = wla_tick_row_;''')
    replace(main, '            const auto applied_ns = wla_handover_ ? wla_handover_->last_applied_ns.load() : 0;',
            '            const auto applied_ns = wla_model_written_ns_.load();')
    replace(main, '          << " normal_command_written=" << wla_wrote_command_.load()',
            '          << " normal_command_written=" << wla_wrote_command_.load()\n'
            '          << " sdk_attempts=" << wla_dds_attempts_.load()\n'
            '          << " sdk_accepted=" << wla_dds_accepted_.load()\n'
            '          << " sdk_rejected=" << wla_dds_rejected_.load()\n'
            '          << " guard_skipped=" << wla_dds_guard_skipped_.load()\n'
            '          << " max_dds_gap_ms=" << wla_max_dds_gap_ns_.load() / 1000000\n'
            '          << " stand_buffered=" << wla_stand_buffered_\n'
            '          << " verified_stand=" << wla_stand_reported_\n'
            '          << " blended_model_written=" << (wla_model_written_ns_.load() > 0)')
    replace(main, '"initial_observation_wait_status_logged":true,"controller_constructed":false',
            '"initial_observation_wait_status_logged":true,"startup_sequence_revision":14,'
            '"startup_row_gap_wait_supported":true,"startup_rpc_phase_once":true,"standing_transition_revision":13,'
            '"write_diagnostics_revision":15,"dds_write_result_checked":true,"standing_progress_logged":true,'
            '"standing_requires_measured_convergence":true,"model_handover_blended":true,'
            '"controller_constructed":false')
    # r16: model leases never authorize or interrupt fresh local standing targets.
    replace(main, '          if (wla_guard_ && !wla_guard_->Acquire()) return;\n', '')
    replace(main, '      if (wla_guard_) wla_guard_->Fault(sonic::signal_stop::IsStopRequested()',
            '      if (wla_guard_) wla_local_->Fault(sonic::signal_stop::IsStopRequested()')
    replace(main, '      if (wla_guard_) wla_guard_->Fault("md_wla_controller_stop");',
            '      if (wla_guard_) { wla_local_->Fault("md_wla_controller_stop"); wla_guard_->Fault("md_wla_controller_stop"); }')
    replace(main, '      PublishWlaBodyObservation();\n      if(!motor_startup_.Started())',
            '      if(!motor_startup_.Started())')
    replace(main, '                    << " fault=" << wla_guard_->FaultReason() << std::endl;',
            '                    << " fault=" << wla_local_->FaultReason() << std::endl;')
    replace(main, '"startup_sequence_revision":14,',
            '"startup_sequence_revision":16,"local_standing_independent_of_model":true,'
            '"local_write_boundary_revision":1,"handover_intent_one_shot":true,'
            '"observations_survive_motion_fault":true,"model_rearm_supported":false,')
    replace(ep, '): motors still need a current row',
            '): local standing requested; no model row required')
    return texts


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    source_mode = parser.add_mutually_exclusive_group()
    source_mode.add_argument("--controller", action="store_true",
                             help="formal continuous SONIC/Thor controller with optional hands")
    source_mode.add_argument("--local-policy-only", action="store_true",
                             help="local v1.0 encoder+decoder standing candidate; no Thor input or handover")
    source_mode.add_argument("--thor-handover", action="store_true",
                             help="standing policy first, then explicit body-only Thor token handover")
    source_mode.add_argument("--native-v4", action="store_true",
                             help="continuous controller on the vendor ZMQ protocol-v4 intake; "
                                  "no lease, session, clock mapping or remote STOP")
    args = parser.parse_args()
    output = args.output.resolve()
    # A NEW md_wla-native-* directory anywhere the operator chooses. One-off
    # candidates belong outside the repository (for example /tmp): this workspace
    # deliberately keeps no experiments/ tree.
    if not output.name.startswith("md_wla-native-"):
        parser.error("output must be a new md_wla-native-* directory")
    if output.exists():
        parser.error("output already exists; preserve evidence and use a fresh directory")
    if args.native_v4:
        from prepare_native_v4 import specialize as specialize_native_v4
        # Pristine vendor tree: this profile deliberately has no lease-guard layer.
        texts = specialize_native_v4(base_texts())
    else:
        texts = candidate_texts()  # all replacements validated before any write
    if args.local_policy_only or args.thor_handover or args.controller:
        from prepare_local_policy import specialize
        texts = specialize(texts)
    if args.thor_handover or args.controller:
        from prepare_thor_policy import specialize as specialize_thor
        texts = specialize_thor(texts)
    if args.controller:
        from prepare_controller import specialize as specialize_controller
        texts = specialize_controller(texts)
    for p in BASE.rglob("*"):
        if p.is_symlink():
            raise ValueError(f"baseline symlink requires explicit review: {p}")
    output.mkdir()
    dest = output / "g1_deploy_onnx_ref"
    shutil.copytree(BASE, dest)
    for name, text in texts.items():
        (dest / name).write_text(text)
    include = dest / "include/md_wla"
    shutil.copytree(ROOT / "native/md_wla", include, ignore=shutil.ignore_patterns("*.md"))
    manifest = {
        "schema": "md_wla.native_candidate.v1", "baseline": str(BASE.relative_to(ROOT)),
        "local_policy_only": args.local_policy_only,
        "thor_handover": args.thor_handover,
        "native_v4": args.native_v4,
        "controller_profile": "continuous" if args.controller else "qualification",
        "patched_files": sorted(texts),
        "wla_write_diagnostics": {
            "revision": 15, "sdk_write_result_checked": True,
            "sdk_rejection_fault": "md_wla_dds_write_failed",
            "success_semantics": "sdk_accepted_not_actuator_acknowledged",
            "stand_progress_period_ms": 1000, "stand_timeout_snapshot": True,
            "counters": ["sdk_attempts", "sdk_accepted", "sdk_rejected", "guard_skipped", "stand_buffered"],
            "maximum_accepted_write_gap_logged": True,
            "standing_limits_changed": False,
        },
        "wla_fixed_endpoint": {
            "supported": True, "flag": "--wla-fixed-endpoint",
            "host": "explicit --zmq-host IPv4 literal (default 192.168.103.188; no name, no wildcard)",
            "command_port": 5556, "output_port": 5557,
            "topic": "wla_pose", "shared_session_matching": False,
            "local_trace_id_only": True, "reject_plan_before_receiver_start": True,
            "wire_session_retained_as_metadata": True,
            # The run id stays local to the body wire, but a receiver may pin it:
            # an explicit --body-control-run-id replaces the per-process value so
            # a hand agent's --run-id survives a controller restart.
            "explicit_body_control_run_id": True,
            "stop_cause_logged": "operator_input_flags,guard_fault,process_signal",
            "motion_mode_logged": "before_release_and_on_rejection_with_sdk_code",
            # Two-key takeover: ] ramps to the default standing pose and holds it,
            # [ hands the body to the streamed tokens; only after that can the body
            # status attest "enabled", which is what lets the hand agent arm.
            "stand_dwell": "independent_fresh_local_target_after_measured_joint_convergence",
            "stand_position_tolerance_rad": 0.12, "stand_velocity_tolerance_rad_s": 0.30,
            "stand_settle_ms": 500, "stand_timeout_ms": 15000,
            "stand_ramp_requires_successful_writes": True,
            "handover_key": "[", "handover_requires_current_row": True,
            "handover_blend_ms": 2000, "handover_joint_slew_rad_s": 0.5,
            "physical_balance_verified": False,
            "hand_enable_gate": "enabled_only_after_a_written_completed_joint_space_blend",
        },
        "wla_startup": {
            "deferred_until_operator_start_and_fresh_lowstate": True,
            "callback": "StartWlaMotion", "lowstate_max_age_ms": 500,
            "motion_rpc_timeout_seconds": 5.0, "motion_rpc_calls_max": 3,
            "release_settle_ms": 5000, "settle_poll_ms": 20,
            "startup_sequence_revision": 16,
            "startup_phases": ["await_request", "query", "release", "settle", "confirm", "authorize", "started", "failed"],
            "row_gap_action": "no_effect_on_local_standing_model_guard_unchanged",
            "final_authorization": "operator_lowstate_local_authority_and_sender_stop_atomic_check",
            "startup_diagnostics": "phase_wait_reason_rpc_stage_code_form_name_and_fault",
            "init_ramp_seconds": 3.0, "automatic_retry_or_rearm": False,
            # Model observation bootstrap is separate from operator-authorized
            # local startup. It grants no model ticket before a valid row.
            "startup_gate": "operator_start_and_fresh_lowstate", "startup_timeout_seconds": None,
            "initial_observation_wait": {
                "flag": "--wla-initial-observation-wait-s", "default_seconds": 0,
                "zero_means": "wait_indefinitely", "status_logged_seconds": 5,
                "fault_name": "md_wla_initial_observation_wait_timeout",
                "authorizes_nothing": True,
            },
            "active_transport_lease_ms": 500,
            "body_observation_schema": "md_wla.body_observation.v1",
            "body_observation_timestamp": "robot_monotonic_dds_receive",
            "sensor_capture_time_verified": False,
        },
        "wla_local_authority": {
            "revision": 16, "requires_operator_start": True,
            "write_boundary_revision": 1, "handover_intent_one_shot": True,
            "standing_requires_model_row": False,
            "local_command_max_age_ms": 150,
            "model_output_lease_changed": False,
            "explicit_sender_stop_revokes_local": True,
            "observations_survive_motion_fault": True,
            "motion_fault_behavior": "damping_once_then_observation_only_no_rearm",
            "process_exit": "operator_signal_not_model_lease_fault",
            "handover_requires_current_model_ticket": True,
            "automatic_fallback_or_rearm": False,
        },
        "controller_built": False, "controller_started": False, "physical_stop_verified": False,
    }
    if args.local_policy_only or args.thor_handover:
        manifest["local_policy"] = {
            "revision": 17, "encoder_required": True, "planner_required": False,
            "thor_input_enabled": args.thor_handover, "hand_actuation_enabled": False,
            "reference": "default_angles_policy_order_zero_velocity_upright_orientation",
            "reference_is_measurement": False, "encoder_mode": 0,
            "ramp_seconds": 3, "policy_blend_seconds": 3, "validation_duration_seconds": 60,
            "init_transition": "written_ramp_complete_and_measured_history_ready_not_balance_proof",
        }
        manifest["wla_fixed_endpoint"]["handover_key"] = "[" if args.thor_handover else "disabled"
        manifest["wla_fixed_endpoint"]["stand_dwell"] = "local_encoder_decoder_feedback_policy"
        manifest["wla_fixed_endpoint"]["hand_enable_gate"] = "disabled_body_only_qualification"
        if args.thor_handover:
            manifest["thor_handover_contract"] = {
                "revision": 18, "local_baseline": "r17d", "explicit_press_required": True,
                "requires_completed_local_policy_blend": True, "blend_seconds": 3,
                "same_ticket_through_inference_and_dds": True,
                "row_plan_clock_transport_limits_changed": False,
                "automatic_retry_or_fallback": False,
                "physical_handover_verified": False,
            }
    if args.controller:
        manifest['continuous_control'] = {
            'standing_baseline': 'r17d', 'total_duration_seconds': None,
            'row_slack_ms': 300, 'transport_timeout_ms': 1000,
            'last_row_extension_ms': 1000, 'maximum_plan_execution_age_ms': 2000,
            'initial_handover': 'operator_key',
            'ordinary_loss': 'sonic', 'fresh_action_recovery': 'automatic',
            'thor_token_path': 'native_v4_direct', 'thor_joint_target_blend_ms': 0,
            'action_history_after_thor': 'decoder_raw',
            'startup_history': 'frozen_r17d_written_target',
            'source_blends': 'sonic_startup_only', 'sonic_fallback_blend_ms': 0,
            'fallback_path': 'direct_encoder_decoder',
            'new_valid_plan_during_decode': 'discard_old_result_keep_thor',
            'motion_stop_history': 'last_1000_states_written_only_after_motion_stop',
            'explicit_stop': 'sticky_motion_fault', 'hands': 'opt_in_after_current_model_write',
        }
        manifest['wla_fixed_endpoint']['automatic_fallback_or_rearm'] = 'fallback_and_resume_only_no_fault_reset'
        manifest['wla_fixed_endpoint']['stand_dwell'] = 'local_encoder_decoder_feedback_policy'
        manifest['wla_fixed_endpoint']['handover_blend_ms'] = 0
        manifest['wla_fixed_endpoint']['handover_joint_slew_rad_s'] = None
        manifest['wla_fixed_endpoint']['hand_enable_gate'] = 'explicit_flag_and_fresh_written_current_model_row'
    if args.native_v4:
        manifest["native_v4_profile"] = {
            "body_wire": "sonic.zmq.packed.v4",
            "topic": "wla_pose",
            "intake": "vendor ZMQEndpointInterface (no strict parser, no lease guard)",
            "handover_key": "[",
            "token_timeout_supported": False,
            "token_retention": "hold_last_until_operator_pause",
            "resume_requires_token_after_operator_key": True,
            "legacy_token_max_age_argument": "parsed_positive_integer_warned_and_ignored",
            "local_standing": "stationary default-angle reference, encoder+decoder, live feedback",
            "source_switch_blend_seconds": 3,
            "source_switch_blend_scope": "arms_3s_base_offset_0_5s_local_to_thor",
            "base_target_filter": "bounded_source_handover_offset",
            "base_source_handover_seconds": 0.5,
            "base_source_handover_joints": "0:15",
            "base_source_handover_trigger": "local_to_thor_only",
            "base_source_handover_kind": "live_minus_decaying_initial_offset_smoothstep",
            "base_source_handover_candidate_only": True,
            "base_source_handover_physical_balance_verified": False,
            "hand_enable_gate": "explicit_flag_and_fresh_successful_dds_write",
            "enabled_without_thor_token": True,
            "remote_stop_supported": False,
            "session_identity_supported": False,
            "anti_replay_supported": False,
            "clock_mapping_supported": False,
            "total_duration_limit_seconds": None,
            "physical_control_verified": False,
        }
        manifest["controller_profile"] = "native_v4"
    (output / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    print(json.dumps({"candidate": str(dest), "patched_files": len(texts), "controller_started": False}))


if __name__ == "__main__":
    main()
