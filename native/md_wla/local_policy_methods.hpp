// Inserted inside G1Deploy by prepare_local_policy.py, not a standalone header.
    DataBuffer<MotorCommand> local_policy_written_command_;
    sonic::pico_session::PolicyHandover<G1_NUM_MOTOR> local_policy_blend_;
    md_wla::Ns local_policy_started_ns_ = 0;
    md_wla::Ns local_policy_history_first_ns_ = 0;
    md_wla::Ns local_policy_last_sample_ns_ = 0;
    md_wla::Ns local_policy_report_ns_ = 0;
    std::uint64_t local_policy_history_samples_ = 0;
    std::uint64_t local_policy_inferences_ = 0;
    bool local_policy_active_ = false;

    void PrepareLocalStationaryReference() {
      if (!encoder_engine_ || !policy_engine_ || !is_using_encoder_ ||
          encoder_engine_->GetTokenDimension() != 64 || policy_engine_->GetInputDimension() != 994)
        throw std::runtime_error("local policy requires matching v1.0 encoder and decoder");
      const std::vector<std::string> required{
          "encoder_mode_4", "motion_joint_positions_10frame_step5",
          "motion_joint_velocities_10frame_step5", "motion_anchor_orientation_10frame_step5"};
      const auto selected = std::find_if(encoder_config_.encoder_modes.begin(),
          encoder_config_.encoder_modes.end(), [](const auto& mode) { return mode.mode_id == 0; });
      if (selected == encoder_config_.encoder_modes.end() || selected->name != "g1" ||
          selected->required_observations != required)
        throw std::runtime_error("local stationary reference requires the exact g1 mode-0 contract");
      const auto mode = *selected;
      encoder_config_.encoder_modes = {mode}; // No fallback to teleop/SMPL with missing inputs.
      const auto joint_reference = md_wla::MakeStationaryJointReference(default_angles, mujoco_to_isaaclab);
      auto reference = std::make_shared<MotionSequence>();
      reference->name = "local_stationary_default_angles";
      reference->ReserveCapacity(1, G1_NUM_MOTOR, 1, 1, 0, 0);
      reference->timesteps = 1;
      reference->SetEncodeMode(0);
      std::copy(joint_reference.begin(), joint_reference.end(), reference->JointPositions(0));
      std::fill_n(reference->JointVelocities(0), G1_NUM_MOTOR, 0.0);
      reference->BodyQuaternions(0)[0] = {1.0, 0.0, 0.0, 0.0};
      // g1 mode does not consume root/body position. Do not invent measured height.
      current_motion_ = reference;
      current_frame_ = 0;
      operator_state.play = false;
      reinitialize_heading_ = true;
      std::cout << "[Local policy] static commanded reference: default_angles, zero velocity, upright orientation; "
                   "live feedback stays measured; planner=disabled Thor=disabled" << std::endl;
    }

    std::string LocalPolicySensorFailure() {
      const auto lowstate = low_state_buffer_.GetDataWithTime();
      const auto torso = imu_torso_buffer_.GetDataWithTime();
      // Sample time AFTER both immutable snapshots. A callback can update either
      // buffer while it is read; comparing against an earlier clock invents a
      // future timestamp even when the received measurement is perfectly fresh.
      const auto now = std::chrono::steady_clock::now();
      if (!lowstate.data) return "local_policy_lowstate_missing";
      if (!torso.data) return "local_policy_torso_missing";
      if (lowstate.timestamp > now) return "local_policy_lowstate_timestamp_future";
      if (torso.timestamp > now) return "local_policy_torso_timestamp_future";
      if (now - lowstate.timestamp >= std::chrono::milliseconds(150))
        return "local_policy_lowstate_stale";
      if (now - torso.timestamp >= std::chrono::milliseconds(150))
        return "local_policy_torso_stale";
      double norm_squared = 0.0;
      for (const auto value : lowstate.data->imu_state().quaternion()) {
        if (!std::isfinite(value)) return "local_policy_quaternion_nonfinite";
        norm_squared += value * value;
      }
      if (norm_squared < 0.9 || norm_squared > 1.1) return "local_policy_quaternion_norm";
      for (const auto value : lowstate.data->imu_state().gyroscope())
        if (!std::isfinite(value)) return "local_policy_gyroscope_nonfinite";
      for (int joint = 0; joint < G1_NUM_MOTOR; ++joint) {
        const auto& state = lowstate.data->motor_state()[joint];
        if (!std::isfinite(state.q()) || !std::isfinite(state.dq()))
          return "local_policy_joint_nonfinite";
        if (std::abs(state.dq()) > 35.0F) return "local_policy_joint_speed";
      }
      return {};
    }

    bool ValidateLocalPolicySensors() {
      return LocalPolicySensorFailure().empty();
    }

    bool BufferLocalPolicyCommand(MotorCommand command) {
      command.wla_row.reset();
      command.wla_precontrol = true; // Independent local source, not external policy authority.
      command.wla_model_ready = false; // This candidate must never enable hand actuation.
      // Timestamp originates before inference, so expensive work cannot freshen old observations.
      return wla_local_->PublishIfAuthorized(md_wla::LocalAuthority::Mode::Standing,
          [&]() -> std::string {
            if (sonic::signal_stop::IsStopRequested()) return "md_wla_process_signal";
            const auto sensor_failure = LocalPolicySensorFailure();
            if (!sensor_failure.empty()) return sensor_failure;
            const auto now_ns = md_wla::NowNs();
            if (command.wla_created_ns <= 0 || now_ns < command.wla_created_ns ||
                now_ns - command.wla_created_ns >= md_wla::kStandWriteFreshNs)
              return "local_policy_inference_deadline";
            return {};
          }, [&] {
            motor_command_buffer_.SetData(command);
            ++wla_stand_buffered_;
          });
    }

    void RunLocalStandingTick() {
      const auto tick_ns = md_wla::NowNs();
      if (local_policy_started_ns_ == 0) local_policy_started_ns_ = tick_ns;
      // Bounded first field qualification. No unattended infinite policy run.
      if (tick_ns - local_policy_started_ns_ >= 60 * md_wla::kSecond) {
        wla_local_->Fault("local_policy_validation_duration_complete"); return;
      }
      const auto sensor_failure = LocalPolicySensorFailure();
      if (!sensor_failure.empty()) {
        wla_local_->Fault(sensor_failure); return;
      }
      const auto sample = low_state_buffer_.GetDataWithTime();
      const auto sample_ns = std::chrono::duration_cast<std::chrono::nanoseconds>(
          sample.timestamp.time_since_epoch()).count();
      const auto previous_command = local_policy_written_command_.GetDataWithTime().data;
      for (int policy_joint = 0; policy_joint < G1_NUM_MOTOR; ++policy_joint) {
        const int hardware_joint = mujoco_to_isaaclab[policy_joint];
        const double target = previous_command ? previous_command->q_target[hardware_joint]
                                              : sample.data->motor_state()[hardware_joint].q();
        last_action[policy_joint] = (target - default_angles[hardware_joint]) / g1_action_scale[hardware_joint];
      }
      // New actual samples only. Never pad missing history with fabricated sensor values.
      if (sample_ns <= local_policy_last_sample_ns_) return;
      if (local_policy_last_sample_ns_ > 0 && sample_ns - local_policy_last_sample_ns_ > 50000000)
        { local_policy_history_first_ns_ = sample_ns; local_policy_history_samples_ = 0; }
      local_policy_last_sample_ns_ = sample_ns;
      if (local_policy_history_first_ns_ == 0) local_policy_history_first_ns_ = sample_ns;
      if (!GatherRobotStateToLogger()) {
        wla_local_->Fault("local_policy_history_failed"); return;
      }
      ++local_policy_history_samples_;
      MotorCommand command;
      command.wla_created_ns = tick_ns;
      for (int joint = 0; joint < G1_NUM_MOTOR; ++joint) {
        command.kp[joint] = kps[joint]; command.kd[joint] = kds[joint];
      }
      if (!local_policy_active_) {
        md_wla::StandingTransition<G1_NUM_MOTOR>::Pose measured{}, velocity{}, goal{};
        for (int joint = 0; joint < G1_NUM_MOTOR; ++joint) {
          measured[joint] = sample.data->motor_state()[joint].q();
          velocity[joint] = sample.data->motor_state()[joint].dq();
          goal[joint] = default_angles[joint];
        }
        const auto step = wla_standing_.Prepare(tick_ns, measured, velocity, goal, wla_stand_written_ns_.load());
        command.q_target = step.target;
        if (!BufferLocalPolicyCommand(command)) return;
        const auto progress = wla_standing_.Inspect(tick_ns);
        // This gate proves initialization progress, not physical standing. Actual
        // closed-loop policy must run before a standing outcome can be evaluated.
        if (progress.ramp_elapsed_ns >= md_wla::kStandRampNs && previous_command &&
            local_policy_history_samples_ >= 10 && sample_ns - local_policy_history_first_ns_ >= 200000000) {
          local_policy_blend_.Begin(previous_command->q_target, 3.0);
          local_policy_active_ = true;
          std::cout << "[Local policy] INIT -> encoder+decoder CONTROL; no Thor row; physical_standing_verified=0" << std::endl;
        }
      } else {
        if (local_policy_history_samples_ < 10 || sample_ns - local_policy_history_first_ns_ < 200000000) {
          wla_local_->Fault("local_policy_history_gap"); return;
        }
        // The encoder receives a frozen command reference, while decoder history
        // and relative orientation are regenerated from live robot feedback.
        current_frame_ = 0; operator_state.play = false; is_using_encoder_ = true;
        UpdateHeadingState();
        if (!GatherObservations()) { wla_local_->Fault("local_policy_observation_failed"); return; }
        auto& input = policy_engine_->GetInputBuffer();
        if (input.size() != obs_buffer_.size()) { wla_local_->Fault("local_policy_input_dimension"); return; }
        for (std::size_t index = 0; index < input.size(); ++index) {
          if (!std::isfinite(obs_buffer_[index])) { wla_local_->Fault("local_policy_nonfinite_input"); return; }
          input[index] = static_cast<float>(obs_buffer_[index]);
        }
        if (!policy_engine_->Infer()) { wla_local_->Fault("local_policy_inference_failed"); return; }
        const auto& action = policy_engine_->GetActionBuffer();
        if (action.size() != G1_NUM_MOTOR) { wla_local_->Fault("local_policy_output_dimension"); return; }
        for (int joint = 0; joint < G1_NUM_MOTOR; ++joint) {
          const auto value = action[isaaclab_to_mujoco[joint]];
          if (!std::isfinite(value)) { wla_local_->Fault("local_policy_nonfinite_output"); return; }
          command.q_target[joint] = default_angles[joint] + value * g1_action_scale[joint];
        }
        command.q_target = local_policy_blend_.Apply(command.q_target, control_dt_);
        if (!BufferLocalPolicyCommand(command)) return;
        ++local_policy_inferences_;
      }
      state_logger_->LogPostState(sonic::span(token_state_data_), 0, current_motion_->name, false);
      PublishBodyControlStatus(sonic::body_control::State::kArmed, false, "");
      if (local_policy_report_ns_ == 0 || tick_ns - local_policy_report_ns_ >= md_wla::kSecond) {
        local_policy_report_ns_ = tick_ns;
        std::cout << "[Local policy] phase=" << (local_policy_active_ ? "policy" : "init")
                  << " inference_ticks=" << local_policy_inferences_
                  << " history_samples=" << local_policy_history_samples_
                  << " sdk_accepted=" << wla_dds_accepted_.load()
                  << " max_dds_gap_ms=" << wla_max_dds_gap_ns_.load() / 1000000
                  << " blend_active=" << local_policy_blend_.Active()
                  << " thor_enabled=0 physical_standing_verified=0" << std::endl;
      }
    }
