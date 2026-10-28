"""The protocol-v4 controller profile: entry wiring and generated native text.

Nothing here builds or runs the controller. The generator is checked as text and
the entry is checked with a stub launcher, so this stays usable without DDS,
CUDA or TensorRT.
"""
import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / 'scripts'
KIT = ROOT / 'src/md_wla_deploy_kit'

sys.path.insert(0, str(SCRIPTS))


def load(name, directory=KIT):
    specification = importlib.util.spec_from_file_location(name, directory / (name + '.py'))
    module = importlib.util.module_from_spec(specification)
    sys.modules[name] = module
    specification.loader.exec_module(module)
    return module


controller = load('md_wla_controller', SCRIPTS)


class StubEntry:
    """Enough of md_wla_robot_start for the entry to compose an argv."""

    def __init__(self, validate_output='{"passed":true,"input_type":"zmq",'
                                       '"controller_constructed":false,"hardware_io":false}'):
        self.BINARY = None
        self.DECODER = None
        self.MOTIONS = None
        self.LOCK = None
        self.KEYS = ''
        self.native_argv = None
        self.validate_output = validate_output

    def native_argv_base(self, session, out, body_control_run_id=None,
                         initial_observation_wait_s=None, thor_address=None):
        return [str(ROOT / 'assets/native-controller/g1_deploy_onnx_ref'), 'eth1',
                str(ROOT / 'assets/sonic/model_decoder.onnx'), str(ROOT / 'assets/sonic/reference'),
                '--obs-config', str(ROOT / 'assets/sonic/observation_config.yaml'),
                '--policy-precision', '32', '--input-type', 'zmq', '--output-type', 'zmq',
                '--zmq-host', '192.168.123.222', '--zmq-port', '5556',
                '--zmq-topic', 'wla_pose', '--zmq-out-port', '5557',
                '--wla-fixed-endpoint', '--body-control-run-id', body_control_run_id or 'r' * 32,
                '--wla-initial-observation-wait-s', str(initial_observation_wait_s or 0),
                '--hand-backend', 'none', '--logs-dir', str(out / 'native-logs')]


def make_assets(tmp_path, *, symlink_binary=False):
    assets = tmp_path / 'assets'
    (assets / 'native-controller').mkdir(parents=True, exist_ok=True)
    (assets / 'sonic').mkdir(parents=True, exist_ok=True)
    binary = assets / 'native-controller/g1_deploy_onnx_ref'
    real = assets / 'native-controller/real-binary'
    if binary.is_symlink():
        binary.unlink()
    if real.exists():
        real.unlink()
    binary.write_text('binary')
    binary.chmod(0o755)
    for name in ('model_encoder.onnx', 'model_decoder.onnx', 'observation_config.yaml'):
        (assets / 'sonic' / name).write_text('asset')
    if symlink_binary:
        binary.rename(real)
        binary.symlink_to(real)
    return assets


def configure(tmp_path, monkeypatch, *, enable_hands=False, site=None, stub=None):
    assets = make_assets(tmp_path)
    monkeypatch.setattr(controller, 'ROOT', tmp_path)
    monkeypatch.setattr(controller, 'settings', lambda: dict(site or {}))
    stub = stub or StubEntry()
    recorded = {}

    def fake_run(argv, **kwargs):
        recorded['argv'] = argv
        return SimpleNamespace(returncode=0, stdout=stub.validate_output, stderr='')

    monkeypatch.setattr(controller.subprocess, 'run', fake_run)
    controller.configure(enable_hands=enable_hands, target_entry=stub)
    return stub, recorded


def test_entry_selects_the_native_zmq_input_and_drops_lease_only_flags(tmp_path, monkeypatch):
    stub, recorded = configure(tmp_path, monkeypatch, enable_hands=True)
    argv = stub.native_argv(None, tmp_path / 'out', 'a' * 32, 0, '192.168.123.222')
    assert argv[argv.index('--input-type') + 1] == 'zmq'
    assert argv[argv.index('--zmq-topic') + 1] == 'wla_pose'
    assert '--wla-fixed-endpoint' not in argv
    assert '--wla-initial-observation-wait-s' not in argv
    assert argv[argv.index('--body-control-run-id') + 1] == 'a' * 32
    assert '--enable-hands' in argv
    assert argv[argv.index('--token-max-age-ms') + 1] == str(controller.DEFAULT_TOKEN_MAX_AGE_MS)
    assert argv[argv.index('--encoder-file') + 1].endswith('model_encoder.onnx')
    assert recorded['argv'][-1] == '--local-policy-validate-argv'


def test_entry_omits_enable_hands_when_not_opted_in(tmp_path, monkeypatch):
    stub, _ = configure(tmp_path, monkeypatch)
    argv = stub.native_argv(None, tmp_path / 'out', 'b' * 32, None, None)
    assert '--enable-hands' not in argv
    assert 'body heartbeat' not in stub.KEYS.replace('enabled heartbeat', 'body heartbeat')


def test_entry_reads_the_dds_interface_and_token_window_from_site(tmp_path, monkeypatch):
    stub, _ = configure(tmp_path, monkeypatch,
                        site={'dds_interface': 'eth2', 'token_max_age_ms': 750})
    argv = stub.native_argv(None, tmp_path / 'out', 'c' * 32, None, None)
    assert argv[1] == 'eth2'
    assert argv[argv.index('--token-max-age-ms') + 1] == '750'


def test_entry_refuses_a_stale_or_wrong_capability_report(tmp_path, monkeypatch):
    for report in ('{"passed":true,"input_type":"sonic_thor","controller_constructed":false,'
                   '"hardware_io":false}',
                   '{"passed":false,"input_type":"zmq","controller_constructed":false,'
                   '"hardware_io":false}',
                   '{"passed":true,"input_type":"zmq","controller_constructed":true,'
                   '"hardware_io":false}'):
        stub, _ = configure(tmp_path, monkeypatch, stub=StubEntry(validate_output=report))
        with pytest.raises(ValueError):
            stub.native_argv(None, tmp_path / 'out', 'd' * 32, None, None)


def test_entry_rejects_an_external_session(tmp_path, monkeypatch):
    stub, _ = configure(tmp_path, monkeypatch)
    with pytest.raises(ValueError):
        stub.native_argv('e' * 32, tmp_path / 'out', 'e' * 32, None, None)


def test_asset_check_is_structural_and_does_not_compare_digests(tmp_path, monkeypatch):
    assets = make_assets(tmp_path)
    monkeypatch.setattr(controller, 'ROOT', tmp_path)
    checked = controller.verify_controller_assets(controller.controller_assets())
    assert len(checked) == 4
    # Different bytes in the same structure must still pass: this chain does not
    # verify content for provenance.
    (assets / 'sonic/model_decoder.onnx').write_text('rewritten bytes')
    controller.verify_controller_assets(controller.controller_assets())


def test_asset_check_rejects_symlinks_and_missing_files(tmp_path, monkeypatch):
    assets = make_assets(tmp_path, symlink_binary=True)
    monkeypatch.setattr(controller, 'ROOT', tmp_path)
    with pytest.raises(ValueError, match='symlinked'):
        controller.verify_controller_assets(controller.controller_assets())
    (assets / 'native-controller/g1_deploy_onnx_ref').unlink()
    assets.joinpath('native-controller/g1_deploy_onnx_ref').write_text('binary')
    (assets / 'sonic/observation_config.yaml').unlink()
    with pytest.raises(ValueError, match='missing'):
        controller.verify_controller_assets(controller.controller_assets())


def test_strip_lease_only_flags_is_exact_about_its_own_arguments():
    argv = ['bin', '--wla-fixed-endpoint', '--keep', '1',
            '--wla-initial-observation-wait-s', '0', '--last']
    assert controller.strip_lease_only_flags(argv) == ['bin', '--keep', '1', '--last']


def test_native_v4_profile_drops_the_lease_guard_layer():
    preparation = load('prepare_md_wla_native')
    profile = load('prepare_native_v4')
    texts = profile.specialize(preparation.base_texts())
    main = texts['src/g1_deploy_onnx_ref.cpp']
    endpoint = texts['include/input_interface/zmq_endpoint_interface.hpp']
    assert 'lease_guard.hpp' not in main
    assert 'wla_guard_' not in main
    assert 'md_wla::Ticket' not in main
    assert 'Enablemd_wla' not in texts['include/input_interface/zmq_packed_message_subscriber.hpp']
    assert 'wla_row' not in texts['include/robot_parameters.hpp']
    assert 'TokenIntakeAllowed' in endpoint
    # The key latches consent and says so on the console.
    assert "case '[':" in endpoint
    assert "token_handover_latched_.store(true" in endpoint


def test_native_v4_profile_keys_the_hand_heartbeat_to_a_real_write():
    preparation = load('prepare_md_wla_native')
    profile = load('prepare_native_v4')
    main = profile.specialize(preparation.base_texts())['src/g1_deploy_onnx_ref.cpp']
    decision = main.split('sonic::body_control::Decision NativeV4Decision() {', 1)[1].split(
        'void Control() {', 1)[0]
    assert 'native_v4_enable_hands' in decision
    assert 'BodyControlStatusEnabled()' in decision
    assert 'fresh_write' in decision
    assert 'kEnabled' in decision and 'kArmed' in decision
    # The vendor manager attestation cannot apply without a scoped planner.
    assert 'EvaluateCompletedControlTick' not in decision
    assert 'RequiresStickyStop' not in main.split('case ProgramState::CONTROL', 1)[1]
    writer = main.split('void WriteLowCommandOnce(', 1)[1].split('void Stop()', 1)[0]
    assert 'if (lowcmd_publisher_->Write(dds_low_command)) {' in writer
    assert 'native_v4_write_ns_.store(' in writer
    assert 'native_v4_write_from_token_.store(' in writer


def test_native_v4_profile_installs_the_stationary_reference_and_blends_sources():
    preparation = load('prepare_md_wla_native')
    profile = load('prepare_native_v4')
    main = profile.specialize(preparation.base_texts())['src/g1_deploy_onnx_ref.cpp']
    reference = main.split('bool PrepareLocalStationaryReference() {', 1)[1].split(
        'void PrepareNativeV4SourceTransition()', 1)[0]
    assert 'MakeStationaryJointReference(default_angles, mujoco_to_isaaclab)' in reference
    assert 'local_stationary_default_angles' in reference
    assert 'SetEncodeMode(0)' in reference
    transition = main.split('void PrepareNativeV4SourceTransition() {', 1)[1].split(
        'void PublishNativeV4Observation()', 1)[0]
    assert 'native_v4_last_token_source_' in transition
    assert 'native_v4_blend_->Begin(origin, duration_)' in transition
    assert 'fresh_measurement' not in transition  # measured pose fallback is logged elsewhere
    assert 'measured.data->motor_state()[joint].q()' in transition
    # Installed once, in the zmq input branch, before any control tick.
    assert main.count('PrepareLocalStationaryReference();') == 1
    branch = main.split('else if (input_type == "zmq") {', 1)[1].split('}', 1)[0]
    assert 'PrepareLocalStationaryReference();' in branch
    assert 'SetTokenMaxAgeMs(native_v4_token_max_age_ms)' in branch


def test_native_v4_profile_has_no_total_duration_or_stop_packet_path():
    preparation = load('prepare_md_wla_native')
    profile = load('prepare_native_v4')
    main = profile.specialize(preparation.base_texts())['src/g1_deploy_onnx_ref.cpp']
    assert 'local_policy_validation_duration_complete' not in main
    assert '"total_duration_limit_seconds":0' in main
    assert '"remote_stop_supported":false' in main


def test_native_v4_profile_allows_the_standalone_endpoint_run_id():
    preparation = load('prepare_md_wla_native')
    profile = load('prepare_native_v4')
    status = profile.specialize(preparation.base_texts())['include/body_control_status.hpp']
    assert 'input_type != "zmq_manager" && input_type != "zmq"' in status


def test_generated_build_info_is_valid_json_with_the_expected_capabilities():
    """A malformed build-info string is a silent runtime failure, so parse it."""
    import json
    import re
    preparation = load('prepare_md_wla_native')
    profile = load('prepare_native_v4')
    main = profile.specialize(preparation.base_texts())['src/g1_deploy_onnx_ref.cpp']
    match = re.search(r'R"\((\{"schema":"md_wla\.native_build_info\.v1".*?\})\)"', main)
    assert match is not None
    value = json.loads(match.group(1))
    assert value['controller_profile'] == 'native_v4'
    assert value['body_targets_telemetry'] is True
    assert value['body_targets_schema'] == 'md_wla.body_targets.v1'
    assert value['token_max_age_ms'] == profile.DEFAULT_TOKEN_MAX_AGE_MS
    assert value['remote_stop_supported'] is False
    assert value['session_identity_supported'] is False
    assert value['clock_mapping_supported'] is False
    assert value['total_duration_limit_seconds'] == 0
    assert value['controller_constructed'] is False
    assert value['hardware_io'] is False


def test_generated_main_declares_each_no_device_branch_exactly_once():
    preparation = load('prepare_md_wla_native')
    profile = load('prepare_native_v4')
    main = profile.specialize(preparation.base_texts())['src/g1_deploy_onnx_ref.cpp']
    assert main.count('int main(int argc, char const* argv[]) {') == 1
    assert main.count('"--md-wla-build-info"') == 1
    assert main.count('"--local-policy-engine-check"') == 1
    assert main.count('"--local-policy-validate-argv"') == 1
    assert main.count('{') == main.count('}')


def test_generated_entry_configures_the_token_window_before_control_ticks():
    """The freshness window is parse-time state, so it must precede the ctor."""
    preparation = load('prepare_md_wla_native')
    profile = load('prepare_native_v4')
    main = profile.specialize(preparation.base_texts())['src/g1_deploy_onnx_ref.cpp']
    declaration = main.index('static int native_v4_token_max_age_ms')
    constructor_use = main.index('SetTokenMaxAgeMs(native_v4_token_max_age_ms)')
    assert declaration < constructor_use
    assert 'token_max_age_from_argv' not in main
    # A non-positive window is rejected at parse time instead of disabling intake.
    assert 'must be positive' in main


def test_legacy_state_packet_is_suppressed_on_the_debug_topic():
    """The legacy packet lacks controller identity and shares the topic.

    A Thor subscriber reading it first reports "body controller instance is
    unavailable", so this profile must be the only publisher on that topic.
    """
    preparation = load('prepare_md_wla_native')
    profile = load('prepare_native_v4')
    main = profile.specialize(preparation.base_texts())['src/g1_deploy_onnx_ref.cpp']
    assert 'static bool native_v4_observation_only = false;' in main
    assert 'native_v4_observation_only = true;' in main
    # The flag name must be used verbatim; a stray suffix would not compile.
    assert 'native_v4_observation_only_' not in main
    guard = main.split('if (!native_v4_observation_only) {', 1)[1]
    legacy = guard.split('// Publish output data (state logger data', 1)[1]
    body = legacy.split('// Handle recording of streamed motion', 1)[0]
    assert 'output_interface->publish(' in body
    # The profile's own packet still goes out, before the guard.
    assert main.index('PublishNativeV4Observation();') < main.index('if (!native_v4_observation_only) {')
    assert main.count('{') == main.count('}')


def test_stream_intake_does_not_depend_on_the_enter_toggle():
    """The vendor gate only consumed a token while use_zmq_stream was true.

    Nothing sets that flag except ENTER, so the receiver logged every packet and
    stored none; the operator's `[` then had no visible effect. Intake must be
    unconditional for this profile.
    """
    preparation = load('prepare_md_wla_native')
    profile = load('prepare_native_v4')
    endpoint = profile.specialize(preparation.base_texts())[
        'include/input_interface/zmq_endpoint_interface.hpp']
    assert 'if (use_zmq_stream) {\n            ConsumeStreamedInput' not in endpoint
    gate = endpoint.split('// The protocol-v4 token stream is this profile', 1)[1]
    assert 'use_zmq_stream = true;' in gate
    assert 'ConsumeStreamedInput(' in gate
    assert endpoint.index('ConsumeStreamedInput(motion_reader') < endpoint.index(
        '// Standard keyboard controls')


def test_per_packet_logging_is_not_emitted_at_the_token_rate():
    preparation = load('prepare_md_wla_native')
    profile = load('prepare_native_v4')
    endpoint = profile.specialize(preparation.base_texts())[
        'include/input_interface/zmq_endpoint_interface.hpp']
    assert 'Received ZMQ message' not in endpoint
    assert 'if (verbose_) {' in endpoint


def test_operator_gets_visible_feedback_for_the_handover_key_and_source():
    preparation = load('prepare_md_wla_native')
    profile = load('prepare_native_v4')
    texts = profile.specialize(preparation.base_texts())
    endpoint = texts['include/input_interface/zmq_endpoint_interface.hpp']
    main = texts['src/g1_deploy_onnx_ref.cpp']
    assert "may drive the decoder" in endpoint
    assert 'TokenAcceptedNs() const' in endpoint
    assert 'void ReportNativeV4Source()' in main
    assert 'ReportNativeV4Source();' in main
    # The status line must follow the tick, not the operator's key.
    assert main.index('PrepareNativeV4SourceTransition();') < main.index('ReportNativeV4Source();')


def test_body_target_taps_preserve_control_order_and_buffer_source_identity():
    preparation = load('prepare_md_wla_native')
    profile = load('prepare_native_v4')
    texts = profile.specialize(preparation.base_texts())
    main = texts[profile.MAIN]
    policy = main.split('bool CreatePolicyCommand() {', 1)[1].split(
        'bool CurrentFrameAdvancement()', 1)[0]
    assert policy.index('native_v4_inference_source = is_using_encoder_') < policy.index(
        'policy_engine_->Infer()')
    conversion = policy.index('default_angles[i] + action_value')
    decoded = policy.index('native_v4_decoded_target_ = md_wla::MakeDecodedBodyTarget(')
    assert conversion < decoded < policy.index('policy_handover_.Apply(')
    assert decoded < policy.index('pose_resume_handover_.Apply(')
    assert decoded < policy.index('native_v4_blend_->Apply(')
    assert 'motor_command_tmp.native_v4_decoded_target = native_v4_decoded_target_;' in policy
    assert 'md_wla::BodyTargetSample native_v4_decoded_target;' in texts[
        'include/robot_parameters.hpp']
    writer = main.split('void WriteLowCommandOnce(', 1)[1].split('void Stop()', 1)[0]
    assert writer.index('lowcmd_publisher_->Write(dds_low_command)') < writer.index(
        'native_v4_body_targets_.RecordAccepted(')
    assert 'dds_low_command, mc->native_v4_decoded_target, written_ns' in writer
    assert 'std::atomic<bool> native_v4_from_token_{false};' in main
    assert ('float* floatarr = action_buffer.data();\n'
            '      native_v4_from_token_.store(!is_using_encoder_, std::memory_order_release);'
            in policy)
    assert ('native_v4_write_from_token_.store(\n'
            '              native_v4_from_token_.load(std::memory_order_acquire), '
            'std::memory_order_release);' in writer)
    # No command computation, gains, or input-dependent gates moved into telemetry.
    assert 'nlohmann' not in writer and 'publish_wla_observation' not in writer
    observation = main.split('void PublishNativeV4Observation() {', 1)[1].split(
        'sonic::body_control::Decision NativeV4Decision()', 1)[0]
    assert 'packet["body_targets"] = native_v4_body_targets_.Sample(' in observation
    assert 'try {' in observation and 'catch (...)' in observation
    assert 'packet["body_q"] =' not in observation
    assert 'packet["body_dq"] =' not in observation
    assert 'zmq::send_flags::dontwait' in texts[profile.OUTPUT]
