"""Opt-in Thor body-token handover layered on the standing-qualified local loop."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def specialize(texts):
    main_path = 'src/g1_deploy_onnx_ref.cpp'
    main = texts[main_path]

    def replace(before, after):
        nonlocal main
        if main.count(before) != 1:
            raise ValueError('Thor specialization must match once: ' + before[:100])
        main = main.replace(before, after)

    replace('#include "../include/md_wla/local_policy_input.hpp"',
            '#include "../include/md_wla/thor_policy_input.hpp"\n'
            '#include "../include/md_wla/thor_handover.hpp"')
    replace('input_interface_ = std::make_unique<md_wla::LocalPolicyInput>(wla_local_);',
            'input_interface_ = std::make_unique<md_wla::ThorPolicyInput>(\n'
            '            wla_local_, wla_guard_, wla_handover_, zmq_host);')
    replace('        if (!motor_startup_.Started()) {\n          PublishBodyControlStatus',
            '        ReportThorReception();\n        CheckThorHandoverRequest();\n'
            '        if (!motor_startup_.Started()) {\n          PublishBodyControlStatus')
    replace('    void PrepareLocalStationaryReference() {',
            (ROOT / 'native/md_wla/thor_policy_methods.hpp').read_text() +
            '\n    void PrepareLocalStationaryReference() {')
    replace('        current_frame_ = 0; operator_state.play = false; is_using_encoder_ = true;', '''        md_wla::Ticket thor_tick_row;
        if (thor_policy_active_) {
          thor_tick_row = wla_guard_->Acquire();
          if (!thor_tick_row) return; // no expired token inference or target re-ticketing
          std::copy(thor_tick_row->token.begin(), thor_tick_row->token.end(), token_state_data_.begin());
        }
        current_frame_ = 0; operator_state.play = false; is_using_encoder_ = !thor_policy_active_;''')
    replace('''        command.q_target = local_policy_blend_.Apply(command.q_target, control_dt_);
        if (!BufferLocalPolicyCommand(command)) return;
        ++local_policy_inferences_;''', '''        command.q_target = local_policy_blend_.Apply(command.q_target, control_dt_);
        if (thor_policy_active_) {
          command.q_target = thor_policy_blend_.Apply(command.q_target, control_dt_);
          if (!BufferThorPolicyCommand(command, thor_tick_row)) return;
          ++thor_inferences_;
        } else {
          if (!BufferLocalPolicyCommand(command)) return;
          ++local_policy_inferences_;
        }''')
    replace('<< " thor_enabled=0 physical_standing_verified=0"',
            '<< " thor_enabled=" << thor_policy_active_ << " physical_standing_verified=operator_only"')
    replace('"live feedback stays measured; planner=disabled Thor=disabled"',
            '"live feedback stays measured; planner=disabled Thor=explicit_handover_only"')
    replace('"local_policy_revision":17,',
            '"local_policy_revision":17,"thor_handover_revision":18,"hand_actuation_enabled":false,')
    replace('"thor_input_enabled":false', '"thor_input_enabled":true')
    # This separate binary refuses the local-only input choice and all legacy modes.
    main = main.replace('"local_standing"', '"thor_standing"')
    main = main.replace("'local_standing'", "'thor_standing'")
    main = main.replace('This local-policy-only build requires --wla-fixed-endpoint --input-type local_standing; Thor input is disabled',
                        'This Thor handover build requires --wla-fixed-endpoint --input-type thor_standing')
    texts[main_path] = main
    return texts
