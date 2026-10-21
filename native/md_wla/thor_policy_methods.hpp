// Inserted inside G1Deploy only for the opt-in body-only Thor handover build.
    md_wla::ThorHandover thor_handover_;
    sonic::pico_session::PolicyHandover<G1_NUM_MOTOR> thor_policy_blend_;
    bool thor_policy_active_ = false; // control-thread-only, irreversible in this process
    md_wla::Ns thor_report_ns_ = 0;
    std::uint64_t thor_inferences_ = 0;

    void CheckThorHandoverRequest() {
      const bool ready = motor_startup_.Started() && local_policy_active_ &&
                         !local_policy_blend_.Active() && local_policy_inferences_ > 0;
      const auto result = thor_handover_.Try(wla_handover_->press_seq.load(), ready,
          *wla_local_, *wla_guard_, [&] {
            // Recheck after acquiring authority and guard locks. The command is
            // the last SDK-accepted local target, not a newly buffered prediction.
            if (sonic::signal_stop::IsStopRequested() || !LocalPolicySensorFailure().empty()) return false;
            const auto held = local_policy_written_command_.GetDataWithTime().data;
            const auto now_ns = md_wla::NowNs();
            if (!held || !held->wla_precontrol || held->wla_row || held->wla_created_ns <= 0 ||
                now_ns < held->wla_created_ns || now_ns - held->wla_created_ns >= md_wla::kStandWriteFreshNs)
              return false;
            return thor_policy_blend_.Begin(held->q_target, 3.0);
          });
      if (result == md_wla::ThorHandover::Result::Committed) {
        thor_policy_active_ = true;
        std::cout << "[Thor handover] accepted explicit [; decoder source=Thor; 3s joint-target blend; hands remain disarmed" << std::endl;
      } else if (result != md_wla::ThorHandover::Result::NoRequest) {
        std::cout << "[Thor handover] refused reason="
                  << (result == md_wla::ThorHandover::Result::NotReady ? "local_policy_not_ready" :
                      result == md_wla::ThorHandover::Result::NoRow ? "no_current_row" : "commit_rejected")
                  << "; request consumed, local source unchanged; press [ again only when ready" << std::endl;
      }
    }

    bool BufferThorPolicyCommand(MotorCommand command, const md_wla::Ticket& row) {
      command.wla_row = row; // Same immutable row used for inference, never reacquire here.
      command.wla_precontrol = false;
      command.wla_model_ready = false; // Body-only qualification never grants hand permission.
      bool buffered = false;
      wla_local_->PublishIfAuthorized(md_wla::LocalAuthority::Mode::Model,
          [&]() -> std::string {
            if (sonic::signal_stop::IsStopRequested()) return "md_wla_process_signal";
            const auto sensor_failure = LocalPolicySensorFailure();
            if (!sensor_failure.empty()) return sensor_failure;
            const auto now_ns = md_wla::NowNs();
            if (command.wla_created_ns <= 0 || now_ns < command.wla_created_ns ||
                now_ns - command.wla_created_ns >= md_wla::kStandWriteFreshNs)
              return "thor_policy_inference_deadline";
            return {};
          }, [&] {
            buffered = wla_guard_->PublishIfApplicable(row, [&] { motor_command_buffer_.SetData(command); });
          });
      return buffered;
    }

    void ReportThorReception() {
      const auto now_ns = md_wla::NowNs();
      if (thor_report_ns_ > 0 && now_ns - thor_report_ns_ < md_wla::kSecond) return;
      thor_report_ns_ = now_ns;
      const auto* receiver = dynamic_cast<md_wla::ThorPolicyInput*>(input_interface_.get());
      if (!receiver) return;
      std::cout << "[Thor receiver] source=" << (thor_policy_active_ ? "thor" : "local")
                << " received=" << receiver->Received() << " accepted=" << receiver->Accepted()
                << " rejected=" << receiver->Rejected()
                << " row_current=" << bool(wla_guard_->Acquire())
                << " rejection=" << wla_guard_->LastRejection()
                << " model_fault=" << wla_guard_->FaultReason()
                << " thor_inferences=" << thor_inferences_
                << " sdk_accepted=" << wla_dds_accepted_.load()
                << " guard_skipped=" << wla_dds_guard_skipped_.load()
                << " max_dds_gap_ms=" << wla_max_dds_gap_ns_.load() / 1000000 << std::endl;
    }
