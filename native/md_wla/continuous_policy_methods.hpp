// Inserted inside G1Deploy for the formal controller only.
    std::uint64_t continuous_consumed_press_ = 0;
    bool continuous_resume_ = false;
    std::string continuous_session_;
    // Retain the qualified startup history until first Thor takeover. From
    // then on, including SONIC fallback, history follows native v4: the last
    // decoder action, not a target reconstructed from an asynchronous DDS write.
    bool continuous_native_history_ = false;
    std::uint64_t continuous_discarded_results_ = 0;

    bool PrepareSourceTransition(bool to_thor) {
      if (sonic::signal_stop::IsStopRequested() || !LocalPolicySensorFailure().empty()) return false;
      const auto held = local_policy_written_command_.GetDataWithTime().data;
      const auto now = md_wla::NowNs();
      const bool fresh = held && held->wla_created_ns > 0 && now >= held->wla_created_ns &&
                         now - held->wla_created_ns < md_wla::kStandWriteFreshNs;
      if (to_thor) {
        if (!fresh) return false;
        wla_model_written_ns_.store(0);
        return true; // v4 switches token source; no post-decoder target blend.
      }
      // Switching back to encoder-generated tokens must retain the decoder's
      // full feedback correction. A fixed-origin joint blend suppresses it for
      // seconds and has no counterpart in the native v4 source switch.
      // The original standing initialization is completed before first Thor.
      local_policy_blend_.Cancel();
      wla_model_written_ns_.store(0);
      reinitialize_heading_ = true;
      return true;
    }

    bool ReturnToSonic(const char* reason) {
      if (!wla_local_->ReturnToStanding([&] { return PrepareSourceTransition(false); })) {
        const auto failure = LocalPolicySensorFailure();
        wla_local_->Fault(failure.empty() ? "sonic_fallback_unavailable" : failure);
        return false;
      }
      thor_policy_active_ = false;
      std::cout << "[Controller] source=sonic reason=" << reason
                << " monotonic_ns=" << md_wla::NowNs()
                << " thor_inferences=" << thor_inferences_
                << " discarded_results=" << continuous_discarded_results_
                << "; joint_target_blend=none; automatic resume permitted" << std::endl;
      return true;
    }

    void HandleRejectedThorCommand() {
      if (!wla_local_->FaultReason().empty()) return;
      const auto fault = wla_guard_->FaultReason();
      if (!fault.empty()) { wla_local_->Fault(fault); return; }
      const auto latest = wla_guard_->Acquire();
      if (latest && latest->session == continuous_session_) {
        // Admission of a new plan invalidates the old inference ticket. Drop
        // that result, then decode the current row on the next 20 ms tick.
        // Never attach the new ticket to the old output or renew a DDS command.
        ++continuous_discarded_results_;
        return;
      }
      ReturnToSonic(latest ? "session_changed_during_decode" : "row_unavailable_after_decode");
    }

    void CheckContinuousSource() {
      const auto row = wla_guard_->Acquire();
      if (thor_policy_active_ && (!row || row->session != continuous_session_)) {
        if (!ReturnToSonic(row ? "session_changed" : "row_unavailable_before_tick")) return;
        // Generate one fresh local command before considering automatic resume.
        return;
      }
      const auto press = wla_handover_->press_seq.load();
      const bool requested = press > continuous_consumed_press_;
      continuous_consumed_press_ = press; // Never queue an early key.
      const bool ready = motor_startup_.Started() && local_policy_active_ &&
                         !local_policy_blend_.Active() && local_policy_inferences_ > 0;
      if (thor_policy_active_ || (!requested && !continuous_resume_)) return;
      if (!ready || !row) {
        if (requested) std::cout << "[Controller] handover refused: local blend or Thor row not ready; press [ again" << std::endl;
        return;
      }
      bool prepared = false;
      const bool committed = wla_local_->Handover([&] {
        wla_guard_->PublishIfApplicable(row, [&] { prepared = PrepareSourceTransition(true); });
        return prepared;
      });
      if (committed) {
        thor_policy_active_ = true;
        continuous_native_history_ = true;
        continuous_resume_ = true;
        continuous_session_ = row->session;
        std::cout << "[Controller] source=thor handover=" << (requested ? "operator" : "automatic")
                  << " monotonic_ns=" << md_wla::NowNs()
                  << " plan_seq=" << row->plan_seq << " row=" << row->index
                  << "; token_source=external_v4 joint_target_blend=none action_history=decoder_raw; hands require explicit enable" << std::endl;
      }
    }

    void PublishContinuousStatus() {
      const auto written = local_policy_written_command_.GetDataWithTime().data;
      const auto now = md_wla::NowNs();
      const bool fresh = written && written->wla_model_ready && written->wla_row &&
          written->wla_created_ns > 0 && now >= written->wla_created_ns &&
          now - written->wla_created_ns < md_wla::kStandWriteFreshNs;
      bool written_row_current = false;
      if (fresh && written->wla_row->session == continuous_session_)
        wla_guard_->PublishIfApplicable(written->wla_row, [&] { written_row_current = true; });
      const bool enabled = md_wla::enable_hands && thor_policy_active_ && written_row_current;
      PublishBodyControlStatus(enabled ? sonic::body_control::State::kEnabled
                                          : sonic::body_control::State::kArmed, false, "");
    }
