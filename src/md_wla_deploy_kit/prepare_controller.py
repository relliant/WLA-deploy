"""Formal continuous SONIC/Thor controller, derived from the frozen standing loop."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def specialize(texts):
    key = 'src/g1_deploy_onnx_ref.cpp'
    main = texts[key]

    def replace(before, after):
        nonlocal main
        if main.count(before) != 1:
            raise ValueError('controller specialization must match once: ' + before[:100])
        main = main.replace(before, after)

    replace('#include "../include/md_wla/thor_handover.hpp"',
            '#include "../include/md_wla/thor_handover.hpp"\n'
            '#include "../include/md_wla/continuous_policy.hpp"\n'
            '#include "../include/md_wla/control_history.hpp"')
    replace('        PrepareLocalStationaryReference();',
            '        continuous_logs_dir_ = logs_dir;\n        PrepareLocalStationaryReference();')
    replace('    void PrepareLocalStationaryReference() {', '''    std::string continuous_logs_dir_;
    bool continuous_history_saved_ = false;
    void SaveContinuousHistory(const std::string& reason) noexcept {
      if (continuous_history_saved_ || continuous_logs_dir_.empty() || !state_logger_) return;
      continuous_history_saved_ = true;
      try {
        md_wla::WriteControlHistory(continuous_logs_dir_, reason, state_logger_->GetLatest(1000, false));
        std::cout << "[Controller history] saved " << continuous_logs_dir_ << "/motion-stop-history.json" << std::endl;
      } catch (const std::exception& e) {
        std::cerr << "[Controller history] save failed: " << e.what() << std::endl;
      }
    }

    void PrepareLocalStationaryReference() {''')
    replace('            WriteLowCommandOnce(true); // one damping command, never a model hold',
            '            WriteLowCommandOnce(true); // one damping command, never a model hold\n'
            '            SaveContinuousHistory(local_fault);')
    replace('      QuiesceForDestruction(); // no service RPC or additional motor write',
            '      QuiesceForDestruction(); // no service RPC or additional motor write\n'
            '      SaveContinuousHistory("process_exit");')
    replace('    void PrepareLocalStationaryReference() {',
            (ROOT / 'native/md_wla/continuous_policy_methods.hpp').read_text() +
            '\n    void PrepareLocalStationaryReference() {')
    replace('        CheckThorHandoverRequest();', '        CheckContinuousSource();')
    replace('    sonic::pico_session::PolicyHandover<G1_NUM_MOTOR> local_policy_blend_;',
            '    md_wla::RepeatableSourceBlend<sonic::pico_session::PolicyHandover<G1_NUM_MOTOR>> local_policy_blend_;')
    replace('    sonic::pico_session::PolicyHandover<G1_NUM_MOTOR> thor_policy_blend_;\n', '')
    legacy_handover = '    void CheckThorHandoverRequest() {' + main.split(
        '    void CheckThorHandoverRequest() {', 1)[1].split('    bool BufferThorPolicyCommand', 1)[0]
    replace(legacy_handover, '')
    # The frozen standing build still reconstructs previous SDK-written targets.
    # Only the formal runtime switches to native decoder-action history after
    # its first explicit Thor takeover, and keeps it across source changes.
    written_history = '      for (int policy_joint = 0; policy_joint < G1_NUM_MOTOR; ++policy_joint) {' + main.split(
        '      for (int policy_joint = 0; policy_joint < G1_NUM_MOTOR; ++policy_joint) {', 1)[1].split(
        '      // New actual samples only.', 1)[0]
    replace(written_history, '      if (!continuous_native_history_) {\n' + written_history + '      }\n')
    replace('''        command.q_target = local_policy_blend_.Apply(command.q_target, control_dt_);
        if (thor_policy_active_) {
          command.q_target = thor_policy_blend_.Apply(command.q_target, control_dt_);''',
            '''        // Native v4 records raw decoder output in policy order. Update
        // even if a ticket expires before publication; it is inference history,
        // while write authority remains guarded separately below.
        for (int policy_joint = 0; policy_joint < G1_NUM_MOTOR; ++policy_joint)
          last_action[policy_joint] = static_cast<double>(action[policy_joint]);
        if (thor_policy_active_) {''')
    replace('''        } else {
          if (!BufferLocalPolicyCommand(command)) return;
          ++local_policy_inferences_;''',
            '''        } else {
          command.q_target = local_policy_blend_.Apply(command.q_target, control_dt_);
          if (!BufferLocalPolicyCommand(command)) return;
          ++local_policy_inferences_;''')
    replace('''          if (!thor_tick_row) return; // no expired token inference or target re-ticketing
          std::copy(thor_tick_row->token.begin(), thor_tick_row->token.end(), token_state_data_.begin());''',
            '''          if (!thor_tick_row || thor_tick_row->session != continuous_session_) {
            // A row may expire between source selection and this tick. Compute
            // a fresh local command in this same tick, never a stale Thor hold.
            if (!ReturnToSonic(thor_tick_row ? "session_changed_before_decode" : "row_unavailable_before_decode")) return;
          } else {
            std::copy(thor_tick_row->token.begin(), thor_tick_row->token.end(), token_state_data_.begin());
          }''')
    replace('          if (!BufferThorPolicyCommand(command, thor_tick_row)) return;',
            '''          if (!BufferThorPolicyCommand(command, thor_tick_row)) {
            HandleRejectedThorCommand();
            return;
          }''')
    replace('        if (!policy_engine_->Infer()) {', '''        // Record the exact token source before decoding, including results
        // later discarded by the publication guard. Reuse SONIC's memory ring.
        state_logger_->LogPostState(sonic::span(token_state_data_), thor_policy_active_ ? -1 : 0,
            thor_policy_active_ ? "thor/" + std::to_string(thor_tick_row->plan_seq) + "/" +
                std::to_string(thor_tick_row->index) + "/" + std::to_string(thor_tick_row->frame)
                : "sonic", false);
        if (!policy_engine_->Infer()) {''')
    replace('        wla_guard_->SetInitialObservationWait(wla_initial_observation_wait_ns);',
            '        wla_guard_->EnableContinuous();\n'
            '        wla_guard_->SetInitialObservationWait(wla_initial_observation_wait_ns);')
    replace('''      // Bounded first field qualification. No unattended infinite policy run.
      if (tick_ns - local_policy_started_ns_ >= 60 * md_wla::kSecond) {
        wla_local_->Fault("local_policy_validation_duration_complete"); return;
      }
''', '')
    replace('''        if (model_fault == "md_wla_sender_stop" ||
            (wla_local_->GetMode() == md_wla::LocalAuthority::Mode::Model && !model_fault.empty()))''',
            '        if (!model_fault.empty())')
    replace('      command.wla_model_ready = false; // Body-only qualification never grants hand permission.',
            '      command.wla_model_ready = md_wla::enable_hands; // Permission still requires an actual current SDK write.')
    replace('''      state_logger_->LogPostState(sonic::span(token_state_data_), 0, current_motion_->name, false);
      PublishBodyControlStatus(sonic::body_control::State::kArmed, false, "");''',
            '''      if (!local_policy_active_)
        state_logger_->LogPostState(sonic::span(token_state_data_), 0, "sonic_initialization", false);
      PublishContinuousStatus();''')
    replace('                << " model_fault=" << wla_guard_->FaultReason()',
            '                << " model_fault=" << wla_guard_->FaultReason()\n'
            '                << " discarded_results=" << continuous_discarded_results_\n'
            '                << " monotonic_ns=" << now_ns')
    replace('    } else if (std::string(argv[i]) == "--local-policy-validate-argv") {',
            '    } else if (std::string(argv[i]) == "--enable-hands") {\n'
            '      md_wla::enable_hands = true;\n'
            '    } else if (std::string(argv[i]) == "--local-policy-validate-argv") {')
    replace('"thor_handover_revision":18,"hand_actuation_enabled":false,',
            '"thor_handover_revision":18,"controller_profile":"continuous",'
            '"hand_actuation_opt_in":true,"row_slack_ms":300,"transport_timeout_ms":1000,'
            '"final_row_hold_ms":1000,"maximum_plan_execution_age_ms":2000,')
    replace('"model_handover_blended":false',
            '"model_handover_blended":false,"thor_token_path":"native_v4_direct",'
            '"thor_joint_target_blend_ms":0,"action_history_after_thor":"decoder_raw",'
            '"sonic_fallback_blend_ms":0,"plan_replacement_keeps_thor":true,"motion_stop_history":true,'
            '"automatic_thor_resume":true,"total_duration_limit_seconds":0')
    replace('"controller_profile":"continuous",',
            '"controller_profile":"continuous","repeatable_source_blend":true,"measured_sonic_fallback":false,'
            '"sonic_fallback_path":"direct_encoder_decoder",')
    main = main.replace('"thor_standing"', '"sonic_thor"').replace("'thor_standing'", "'sonic_thor'")
    texts[key] = main
    return texts
