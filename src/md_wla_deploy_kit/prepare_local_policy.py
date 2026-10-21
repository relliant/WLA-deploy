"""Specialize the guarded native candidate for local-only SONIC standing.

No network command input or Thor handover exists in this build. Reuses the
reviewed operator startup, local publication authority, observation and stop paths.
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def specialize(texts):
    main_path = 'src/g1_deploy_onnx_ref.cpp'
    main = texts[main_path]

    def replace(before, after):
        nonlocal main
        if main.count(before) != 1:
            raise ValueError('local-policy replacement must match once: ' + before[:100])
        main = main.replace(before, after)

    replace('#include "../include/md_wla/local_authority.hpp"',
            '#include "../include/md_wla/local_authority.hpp"\n'
            '#include "../include/md_wla/local_policy_input.hpp"\n'
            '#include "../include/md_wla/stationary_reference.hpp"')
    # Retain the WLA startup/observation machinery, but make this candidate
    # accept ONLY the explicit local-only source and a real encoder.
    replace('bool valid_input = (inputType == "keyboard"',
            'bool valid_input = (inputType == "local_standing" || inputType == "keyboard"')
    replace("Error: --input-type must be 'keyboard'",
            "Error: --input-type must be 'local_standing' for this build; legacy choices are 'keyboard'")
    replace('  // Parse optional arguments',
            '  bool local_policy_validate_argv = false;\n  // Parse optional arguments')
    replace('    } else if (std::string(argv[i]) == "--input-type") {',
            '    } else if (std::string(argv[i]) == "--local-policy-validate-argv") {\n'
            '      local_policy_validate_argv = true;\n'
            '    } else if (std::string(argv[i]) == "--input-type") {')
    replace('  // Do not initialize DDS or robot resources if a stop signal arrived while', '''  if (local_policy_validate_argv) {
    std::cout << R"({"schema":"md_wla.local_policy_argv.v1","passed":true,"input_type":"local_standing","controller_constructed":false,"hardware_io":false})" << std::endl;
    return 0;
  }
  // Do not initialize DDS or robot resources if a stop signal arrived while''')
    replace('input_type != "zmq" || output_type != "zmq"',
            'input_type != "local_standing" || output_type != "zmq"')
    replace('!encoder_file_path.empty() || !planner_file_path.empty() ||',
            'encoder_file_path.empty() || !planner_file_path.empty() ||')
    replace('inputType != "zmq" || outputType != "zmq"',
            'inputType != "local_standing" || outputType != "zmq"')
    replace('!encoderFile.empty() || !plannerFile.empty() || !playbackInputFile.empty()',
            'encoderFile.empty() || !plannerFile.empty() || !playbackInputFile.empty()')
    replace('  if (wla_fixed_endpoint) {', '''  if (!wla_fixed_endpoint || !wla_session.empty() || inputType != "local_standing") {
    std::cerr << "This local-policy-only build requires --wla-fixed-endpoint --input-type local_standing; Thor input is disabled" << std::endl;
    return 1;
  }
  if (wla_fixed_endpoint) {''')
    replace('      if (input_type == "gamepad") {', '''      if (input_type == "local_standing") {
        input_interface_ = std::make_unique<md_wla::LocalPolicyInput>(wla_local_);
        PrepareLocalStationaryReference();
      }
      else if (input_type == "gamepad") {''')
    replace('        ControlImpl();', '''        if (!motor_startup_.Started()) {
          PublishBodyControlStatus(sonic::body_control::State::kDisarmed, false, "");
          return;
        }
        RunLocalStandingTick();''')
    lowstate_function = main.split('    bool WlaLowStateFresh() {', 1)[1].split(
        '    md_wla::StartupSequence::Inputs WlaStartupInputs()', 1)[0]
    replace('    bool WlaLowStateFresh() {' + lowstate_function,
            '    bool WlaLowStateFresh() { return ValidateLocalPolicySensors(); }\n\n')
    replace('            if (!WlaLowStateFresh()) return "md_wla_writer_lowstate_stale";',
            '            const auto sensor_failure = LocalPolicySensorFailure();\n'
            '            if (!sensor_failure.empty()) return sensor_failure;')
    # Successful DDS publication is the source of previous commanded actions,
    # not a decoded-but-never-published model result.
    replace('            wla_wrote_command_.store(true);',
            '            wla_wrote_command_.store(true);\n'
            '            local_policy_written_command_.SetData(*mc);')
    replace('    void ReportWlaStandProgress(const LowState_& state, bool force) {',
            (ROOT / 'native/md_wla/local_policy_methods.hpp').read_text() +
            '\n    void ReportWlaStandProgress(const LowState_& state, bool force) {')
    replace('"startup_sequence_revision":16,',
            '"local_policy_revision":17,"local_policy_argv_revision":1,"local_sensor_snapshot_revision":1,"thor_input_enabled":false,'
            '"local_encoder_required":true,"stationary_reference":"default_angles_g1_mode0",'
            '"startup_sequence_revision":16,')
    replace('"encoder_required":false', '"encoder_required":true')
    replace('"standing_requires_measured_convergence":true',
            '"standing_requires_measured_convergence":false,"physical_standing_verified":false')
    replace('"model_handover_blended":true', '"model_handover_blended":false')
    # No-device preparation executes precisely the production engine loaders,
    # before signals, G1Deploy construction, DDS or device access.
    replace('int main(int argc, char const* argv[]) {', '''int main(int argc, char const* argv[]) {
  if (argc == 4 && std::string(argv[1]) == "--local-policy-engine-check") {
    PolicyEngine policy;
    EncoderEngine encoder;
    if (!policy.Initialize(argv[2], false) || !encoder.Initialize(argv[3], false)) return 2;
    if (!policy.CaptureGraph() || !encoder.CaptureGraph()) return 3;
    std::cout << "LOCAL_POLICY_ENGINE_CHECK_PASSED decoder_input=" << policy.GetInputDimension()
              << " encoder_input=" << encoder.GetInputDimension()
              << " token_dimensions=" << encoder.GetTokenDimension()
              << " controller_constructed=0 robot_commands_sent=0" << std::endl;
    return 0;
  }
''')
    texts[main_path] = main
    return texts
