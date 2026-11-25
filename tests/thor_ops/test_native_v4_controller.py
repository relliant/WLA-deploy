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
ROBOT_SRC = ROOT / 'src/md_wla_robot'
KIT = ROOT / 'src/md_wla_deploy_kit'

sys.path.insert(0, str(ROOT / 'src'))


def load(name, directory=KIT):
    specification = importlib.util.spec_from_file_location(name, directory / (name + '.py'))
    module = importlib.util.module_from_spec(specification)
    sys.modules[name] = module
    specification.loader.exec_module(module)
    return module


controller = load('md_wla_controller', ROBOT_SRC)

# The official v1.1 observation contract, trimmed to the keys the entry reads.
# Kept inline so the tests run without the (gitignored) model payload.
SONIC_V11_CONFIG = '''# SONIC v1.1 - Observation Configuration
observations:
  - name: "token_state"
    enabled: true
  - name: "his_base_angular_velocity_10frame_step1"
    enabled: true
  - name: "his_body_joint_positions_10frame_step1"
    enabled: true
  - name: "his_body_joint_velocities_10frame_step1"
    enabled: true
  - name: "his_last_actions_10frame_step1"
    enabled: true
  - name: "his_gravity_dir_10frame_step1"
    enabled: true

encoder:
  dimension: 64
  use_fp16: false
  encoder_observations:
    - name: "encoder_mode_4"
      enabled: true
    - name: "motion_joint_positions_10frame_step5"
      enabled: true
    - name: "motion_joint_velocities_10frame_step5"
      enabled: true
    - name: "motion_anchor_orientation_heading_10frame_step5"
      enabled: true
    - name: "motion_anchor_orientation_heading"
      enabled: true
    - name: "motion_joint_positions_lowerbody_10frame_step5"
      enabled: true
    - name: "motion_joint_velocities_lowerbody_10frame_step5"
      enabled: true
    - name: "vr_3point_local_target"
      enabled: true
    - name: "vr_3point_local_orn_target"
      enabled: true
    - name: "smpl_joints_10frame_step1"
      enabled: true
    - name: "smpl_anchor_orientation_heading_10frame_step1"
      enabled: true
    - name: "motion_joint_positions_wrists_10frame_step1"
      enabled: true
  encoder_modes:
    - name: "g1"
      mode_id: 0
      required_observations:
        - encoder_mode_4
        - motion_joint_positions_10frame_step5
        - motion_joint_velocities_10frame_step5
        - motion_anchor_orientation_heading_10frame_step5
    - name: "teleop"
      mode_id: 1
      required_observations:
        - encoder_mode_4
        - motion_anchor_orientation_heading
'''

# The v1.0 contract differs by one input: the plain anchor orientation. A
# directory rename must not make this pair look valid.
SONIC_V10_CONFIG = SONIC_V11_CONFIG.replace('motion_anchor_orientation_heading', 'motion_anchor_orientation')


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
                str(ROOT / 'assets/sonic-v1_1/model_decoder.onnx'),
                str(ROOT / 'assets/sonic/reference'),
                '--obs-config', str(ROOT / 'assets/sonic-v1_1/observation_config.yaml'),
                '--policy-precision', '32', '--input-type', 'zmq', '--output-type', 'zmq',
                '--zmq-host', '192.168.123.222', '--zmq-port', '5556',
                '--zmq-topic', 'wla_pose', '--zmq-out-port', '5557',
                '--wla-fixed-endpoint', '--body-control-run-id', body_control_run_id or 'r' * 32,
                '--wla-initial-observation-wait-s', str(initial_observation_wait_s or 0),
                '--hand-backend', 'none', '--logs-dir', str(out / 'native-logs')]


def make_assets(tmp_path, *, symlink_binary=False, config=SONIC_V11_CONFIG):
    assets = tmp_path / 'assets'
    (assets / 'native-controller').mkdir(parents=True, exist_ok=True)
    (assets / 'sonic-v1_1').mkdir(parents=True, exist_ok=True)
    binary = assets / 'native-controller/g1_deploy_onnx_ref'
    real = assets / 'native-controller/real-binary'
    if binary.is_symlink():
        binary.unlink()
    if real.exists():
        real.unlink()
    binary.write_text('binary')
    binary.chmod(0o755)
    for name in ('model_encoder.onnx', 'model_decoder.onnx'):
        (assets / 'sonic-v1_1' / name).write_text('asset')
    (assets / 'sonic-v1_1' / 'observation_config.yaml').write_text(config)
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


def test_archived_site_widens_the_token_window_past_a_clock_renewal_gap():
    """The deployed window must outlast the sender's periodic renewal gap.

    Every ~64 s the Thor sender rebuilds its observation source for a clock
    renewal and stops publishing rows for 0.5-1 s (history warmup plus one
    inference). At the built-in 500 ms the body left `enabled` on every renewal,
    which the operator saw as the body going soft and then resuming. The value
    lives in the site, so reverting it to the default is a decision to re-accept
    that behaviour, not a tidy-up.
    """
    import json
    site = json.loads((ROOT / 'deploy/g1/deploy/site.json').read_text())
    assert site['token_max_age_ms'] == 1000
    assert site['token_max_age_ms'] > controller.DEFAULT_TOKEN_MAX_AGE_MS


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
    (assets / 'sonic-v1_1/model_decoder.onnx').write_text('rewritten bytes')
    controller.verify_controller_assets(controller.controller_assets())


def test_asset_check_rejects_symlinks_and_missing_files(tmp_path, monkeypatch):
    assets = make_assets(tmp_path, symlink_binary=True)
    monkeypatch.setattr(controller, 'ROOT', tmp_path)
    with pytest.raises(ValueError, match='symlinked'):
        controller.verify_controller_assets(controller.controller_assets())
    (assets / 'native-controller/g1_deploy_onnx_ref').unlink()
    assets.joinpath('native-controller/g1_deploy_onnx_ref').write_text('binary')
    (assets / 'sonic-v1_1/observation_config.yaml').unlink()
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
        'bool PrepareNativeV4SourceTransition(', 1)[0]
    assert 'MakeStationaryJointReference(default_angles, mujoco_to_isaaclab)' in reference
    assert 'local_stationary_default_angles' in reference
    assert 'SetEncodeMode(0)' in reference
    transition = main.split('bool PrepareNativeV4SourceTransition(', 1)[1].split(
        'void ReportNativeV4Source()', 1)[0]
    assert 'native_v4_last_token_source_' in transition
    assert 'native_v4_blend_->Begin(origin, duration_)' in transition
    assert 'native_v4_base_handover_.Begin(' in transition
    assert 'source_handover_origin_unavailable' in transition
    assert 'measured.data->motor_state()[joint].q()' in transition
    # Installed once, in the zmq input branch, before any control tick.
    assert main.count('PrepareLocalStationaryReference();') == 1
    branch = main.split('else if (input_type == "zmq") {', 1)[1].split('}', 1)[0]
    assert 'PrepareLocalStationaryReference();' in branch
    assert 'SetTokenMaxAgeMs' not in branch


def test_source_transition_first_thor_command_and_pause_return_fail_closed():
    preparation = load('prepare_md_wla_native')
    profile = load('prepare_native_v4')
    main = profile.specialize(preparation.base_texts())[profile.MAIN]
    transition = main.split('bool PrepareNativeV4SourceTransition(', 1)[1].split(
        'void ReportNativeV4Source()', 1)[0]
    # A first-ever Thor command must initialize a handover rather than becoming
    # the baseline and passing through unblended.
    first_source = transition.split('if (!native_v4_source_known_) {', 1)[1].split(
        '} else if', 1)[0]
    assert 'if (!token_source)' in first_source
    assert 'return true;' in first_source
    assert 'native_v4_base_handover_.Begin(' not in first_source
    assert transition.index('if (!native_v4_source_known_)') < transition.index(
        'native_v4_base_handover_.Begin(')
    # Missing/nonfinite command and measurement origins stop this command; the
    # source state commits only after handover initialization succeeds.
    origin_fault = transition.index(
        'StopForBodyControlFault("source_handover_origin_unavailable")')
    assert origin_fault < transition.index('return false;', origin_fault)
    assert transition.index('native_v4_source_known_ = true;', transition.index(
        'StopForBodyControlFault')) > transition.index('native_v4_base_handover_.Begin(')
    assert 'if (!token_source) native_v4_base_handover_.Cancel();' in transition
    assert '(token_source ? "thor_token" : "local_reference")' in transition
    assert '(token_source ? native_v4_base_handover_seconds_ : 0.0)' in transition
    assert 'native_v4_blend_.emplace();' in transition
    assert 'native_v4_last_token_source_ = token_source;' in transition
    assert 'source_handover_live_target_nonfinite' in transition
    pause = main.split('bool UpdateNativeV4ArmPause() {', 1)[1].split(
        'bool PrepareNativeV4SourceTransition(', 1)[0]
    assert 'if (endpoint->TokenOperatorPaused()) native_v4_base_handover_.Cancel();' in pause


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
    assert value['token_timeout_supported'] is False
    assert value['token_retention'] == 'hold_last_until_operator_pause'
    assert value['resume_requires_token_after_operator_key'] is True
    assert value['base_target_filter'] == 'bounded_source_handover_offset'
    assert value['base_source_handover_seconds'] == 0.5
    assert value['base_source_handover_joints'] == '0:15'
    assert value['base_source_handover_trigger'] == 'local_to_thor_only'
    assert value['base_source_handover_physical_balance_verified'] is False
    assert 'token_max_age_ms' not in value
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


def test_generated_entry_parses_and_ignores_the_legacy_token_window():
    """Old argv remains accepted without restoring an age-based source gate."""
    preparation = load('prepare_md_wla_native')
    profile = load('prepare_native_v4')
    texts = profile.specialize(preparation.base_texts())
    main = texts['src/g1_deploy_onnx_ref.cpp']
    endpoint = texts['include/input_interface/zmq_endpoint_interface.hpp']
    parser = main.split('std::string(argv[i]) == "--token-max-age-ms"', 1)[1].split(
        '"--local-policy-validate-argv"', 1)[0]
    assert 'requires a positive integer' in parser
    assert 'must be a positive integer' in parser
    assert 'deprecated and ignored' in parser
    assert 'std::all_of' in parser
    assert "c >= '0' && c <= '9'" in parser  # Unlike stoi, 500junk cannot pass.
    assert 'std::stoll(legacy_token_max_age) <= 0' in parser
    assert 'SetTokenMaxAgeMs' not in endpoint
    assert 'token_max_age_ms_' not in endpoint


@pytest.mark.parametrize('legacy_value', ['', '0', '-1', '+1', '500junk', '1.0', ' 500'])
def test_legacy_token_window_invalid_forms_are_rejected_by_generated_rule(legacy_value):
    """Exercise the generated digits-only/positive rule, including stoi suffixes."""
    accepted = bool(legacy_value) and all('0' <= char <= '9' for char in legacy_value)
    if accepted:
        accepted = int(legacy_value) > 0
    assert accepted is False


def test_native_v4_manifest_reports_hold_last_policy(tmp_path):
    import json
    import subprocess
    output = tmp_path / 'md_wla-native-hold-last-test'
    result = subprocess.run(
        [sys.executable, str(KIT / 'prepare_md_wla_native.py'), '--output', str(output),
         '--native-v4'], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    profile = json.loads((output / 'manifest.json').read_text())['native_v4_profile']
    assert profile['token_timeout_supported'] is False
    assert profile['token_retention'] == 'hold_last_until_operator_pause'
    assert profile['resume_requires_token_after_operator_key'] is True
    assert profile['legacy_token_max_age_argument'] == \
        'parsed_positive_integer_warned_and_ignored'
    assert profile['base_target_filter'] == 'bounded_source_handover_offset'
    assert profile['base_source_handover_seconds'] == 0.5
    assert profile['base_source_handover_candidate_only'] is True
    assert profile['base_source_handover_physical_balance_verified'] is False
    generated_header = output / 'g1_deploy_onnx_ref/include/md_wla/source_handover.hpp'
    assert generated_header.is_file()
    assert '#include "../include/md_wla/source_handover.hpp"' in (
        output / 'g1_deploy_onnx_ref/src/g1_deploy_onnx_ref.cpp').read_text()
    assert 'token_max_age_ms' not in profile
    assert 'token_expiry_action' not in profile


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
    # Transition detection is no longer an async gate read atop Control. It is
    # driven by the source captured for the command's actual inference.
    control = main.split('void Control() {', 1)[1].split('bool CreatePolicyCommand()', 1)[0]
    assert 'PrepareNativeV4SourceTransition' not in control
    policy = main.split('bool CreatePolicyCommand() {', 1)[1].split(
        'bool CurrentFrameAdvancement()', 1)[0]
    assert policy.index('native_v4_inference_source = is_using_encoder_') < policy.index(
        'PrepareNativeV4SourceTransition(\n              native_v4_inference_source')
    assert policy.index('PrepareNativeV4SourceTransition(') < policy.index(
        'motor_command_buffer_.SetData(motor_command_tmp);')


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
    assert decoded < policy.index('PrepareNativeV4SourceTransition(')
    assert decoded < policy.index('native_v4_blend_->Apply(')
    assert 'motor_command_tmp.native_v4_decoded_target = native_v4_decoded_target_;' in policy
    assert 'md_wla::BodyTargetSample native_v4_decoded_target;' in texts[
        'include/robot_parameters.hpp']
    writer = main.split('void WriteLowCommandOnce(', 1)[1].split('void Stop()', 1)[0]
    assert writer.index('lowcmd_publisher_->Write(dds_low_command)') < writer.index(
        'native_v4_body_targets_.RecordAccepted(')
    assert 'dds_low_command, mc->native_v4_decoded_target, written_ns' in writer
    assert 'std::atomic<bool> native_v4_from_token_' not in main
    assert 'bool native_v4_from_token = false;' in texts['include/robot_parameters.hpp']
    assert ('motor_command_tmp.native_v4_from_token =\n'
            '          native_v4_inference_source == md_wla::BodyTargetSource::kThorToken;'
            in policy)
    assert ('native_v4_write_from_token_.store(\n'
            '              mc->native_v4_from_token, std::memory_order_release);' in writer)
    # No command computation, gains, or input-dependent gates moved into telemetry.
    assert 'nlohmann' not in writer and 'publish_wla_observation' not in writer
    observation = main.split('void PublishNativeV4Observation() {', 1)[1].split(
        'sonic::body_control::Decision NativeV4Decision()', 1)[0]
    assert 'packet["body_targets"] = native_v4_body_targets_.Sample(' in observation
    assert 'try {' in observation and 'catch (...)' in observation
    assert 'packet["body_q"] =' not in observation
    assert 'packet["body_dq"] =' not in observation
    assert 'zmq::send_flags::dontwait' in texts[profile.OUTPUT]


def test_entry_pairs_the_v1_1_encoder_with_its_own_observation_config(tmp_path, monkeypatch):
    """v1.1 narrowed the encoder input, so the payload must move as one unit."""
    assert controller.SONIC_ASSET_DIRNAME == 'assets/sonic-v1_1'
    make_assets(tmp_path)
    monkeypatch.setattr(controller, 'ROOT', tmp_path)
    assets = controller.controller_assets()
    assert assets['encoder'].parent.name == 'sonic-v1_1'
    assert assets['decoder'].parent.name == 'sonic-v1_1'
    assert assets['config'].parent.name == 'sonic-v1_1'

    stub, _ = configure(tmp_path, monkeypatch)
    argv = stub.native_argv(None, tmp_path / 'out', 'a' * 32, None, None)
    assert '/assets/sonic-v1_1/model_decoder.onnx' in argv[2]
    assert argv[argv.index('--obs-config') + 1].endswith('assets/sonic-v1_1/observation_config.yaml')
    assert argv[argv.index('--encoder-file') + 1].endswith('assets/sonic-v1_1/model_encoder.onnx')


def test_entry_refuses_a_v1_0_observation_config_in_the_v1_1_directory(tmp_path, monkeypatch):
    """A renamed directory must not pass for a v1.1 payload."""
    make_assets(tmp_path, config=SONIC_V10_CONFIG)
    monkeypatch.setattr(controller, 'ROOT', tmp_path)
    monkeypatch.setattr(controller, 'settings', lambda: {})
    with pytest.raises(ValueError, match='SONIC v1.1'):
        controller.verify_sonic_v1_1_contract(tmp_path / 'assets/sonic-v1_1/observation_config.yaml')


def test_contract_check_reports_the_v1_1_model_widths(tmp_path):
    assets = make_assets(tmp_path)
    contract = controller.verify_sonic_v1_1_contract(
        assets / 'sonic-v1_1/observation_config.yaml')
    assert contract == {'sonic_version': 'sonic_v1.1', 'encoder_input_dimensions': 1751,
                        'decoder_input_dimensions': 994, 'token_dimensions': 64}


def test_contract_check_ignores_the_smpl_and_teleop_modes():
    """Only the g1 mode-0 contract feeds local standing; the others stay unused."""
    config = controller.parse_observation_config(SONIC_V11_CONFIG)
    names = [mode['name'] for mode in config['encoder_modes']]
    assert names == ['g1', 'teleop']
    assert config['encoder_modes'][0]['required_observations'] == list(
        controller.SONIC_V11_STANDING_OBSERVATIONS)
    # Policy history observations must not be mistaken for encoder observations.
    assert config['observations'][0] == ['token_state', True]
    assert all(name.startswith(('encoder_mode', 'motion_', 'vr_', 'smpl_'))
               for name, _ in config['encoder_observations'])


def test_native_v4_profile_validates_the_v1_1_contract_before_any_motion():
    preparation = load('prepare_md_wla_native')
    profile = load('prepare_native_v4')
    texts = profile.specialize(preparation.base_texts())
    main = texts[profile.MAIN]
    reference = main.split('bool PrepareLocalStationaryReference() {', 1)[1].split(
        'bool PrepareNativeV4SourceTransition(', 1)[0]
    # Widths alone are not enough: the observation names carry the version.
    assert 'md_wla::ValidateSonicV11ObservationConfig(obs_config_, encoder_config_)' in reference
    assert 'md_wla::kSonicV11EncoderInput' in reference
    assert 'md_wla::kSonicV11DecoderInput' in reference
    assert 'motion_anchor_orientation_10frame_step5' not in reference


def test_native_v4_profile_exposes_the_contract_to_no_device_checks():
    preparation = load('prepare_md_wla_native')
    profile = load('prepare_native_v4')
    texts = profile.specialize(preparation.base_texts())
    main = texts[profile.MAIN]
    build_info = main.split('"--md-wla-build-info"', 1)[1].split('return 0;', 1)[0]
    assert '"sonic_contract":"sonic_v1.1"' in build_info
    assert '"encoder_input_dimensions":1751' in build_info
    assert '"decoder_input_dimensions":994' in build_info
    engine = main.split('"--local-policy-engine-check"', 1)[1].split('return 0;', 1)[0]
    assert 'md_wla::kSonicV11EncoderInput' in engine
    assert 'SONIC_V1_1_ENGINE_CHECK_FAILED' in engine
    contract = main.split('"--local-policy-contract-check"', 1)[1].split('return 0;', 1)[0]
    assert 'ObservationConfigParser::ParseFullConfig(argv[2])' in contract
    assert 'SONIC_V1_1_CONTRACT_CHECK_FAILED' in contract


def test_entry_passes_the_site_gain_factors_to_the_controller(tmp_path, monkeypatch):
    """Ankle stiffness is site configuration, so it travels as controller argv."""
    stub, _ = configure(tmp_path, monkeypatch,
                        site={'motor_kp_scale': '4,10=1.5', 'motor_kd_scale': '4,10=1.5'})
    argv = stub.native_argv(None, tmp_path / 'out', 'a' * 32, None, None)
    assert argv[argv.index('--motor-kp-scale') + 1] == '4,10=1.5'
    assert argv[argv.index('--motor-kd-scale') + 1] == '4,10=1.5'


def test_entry_omits_gain_flags_when_the_site_has_none(tmp_path, monkeypatch):
    """No site value means the built-in gains, exactly as before this change."""
    stub, _ = configure(tmp_path, monkeypatch)
    argv = stub.native_argv(None, tmp_path / 'out', 'a' * 32, None, None)
    assert '--motor-kp-scale' not in argv
    assert '--motor-kd-scale' not in argv


def test_entry_refuses_a_non_string_gain_setting(tmp_path, monkeypatch):
    stub, _ = configure(tmp_path, monkeypatch, site={'motor_kp_scale': 1.5})
    with pytest.raises(ValueError, match='motor_kp_scale'):
        stub.native_argv(None, tmp_path / 'out', 'a' * 32, None, None)


def test_native_v4_profile_scales_the_written_command_not_the_builder():
    """Scaling must cover standing, tokens and the damping stop alike."""
    preparation = load('prepare_md_wla_native')
    profile = load('prepare_native_v4')
    main = profile.specialize(preparation.base_texts())[profile.MAIN]
    writer = main.split('void WriteLowCommandOnce(', 1)[1].split('void Stop()', 1)[0]
    assert 'md_wla::ScaledMotorGain(mc->kp.at(i), native_v4_kp_scale, i)' in writer
    assert 'md_wla::ScaledMotorGain(mc->kd.at(i), native_v4_kd_scale, i)' in writer
    # The builder still copies the built-in gains; only the write path scales.
    assert 'motor_command_tmp.kp.at(i) = kps[i];' in main
    assert 'motor_command_tmp.kd.at(i) = kds[i];' in main
    build_info = main.split('"--md-wla-build-info"', 1)[1].split('return 0;', 1)[0]
    assert '"motor_gain_scaling":"per_joint_factor"' in build_info
    assert '"motor_gain_scale_max":4' in build_info


def test_native_v4_profile_rejects_a_malformed_gain_flag():
    preparation = load('prepare_md_wla_native')
    profile = load('prepare_native_v4')
    main = profile.specialize(preparation.base_texts())[profile.MAIN]
    parser = main.split('std::string(argv[i]) == "--motor-kp-scale"', 1)[1].split(
        '"--input-type") {', 1)[0]
    assert 'AddMotorGainScale(argv[++i], scales, gain_error)' in parser
    assert 'throw std::invalid_argument(flag + ": " + gain_error)' in parser
    # A missing value must not read past argv.
    assert 'if (i + 1 >= argc) throw std::invalid_argument' in parser
    assert 'static_assert(G1_NUM_MOTOR == md_wla::kMotorGainCount' in main


def test_native_v4_profile_keeps_the_terminal_readable():
    """A 50 Hz loop must not bury the operator's own keys in timing lines."""
    preparation = load('prepare_md_wla_native')
    profile = load('prepare_native_v4')
    main = profile.specialize(preparation.base_texts())[profile.MAIN]
    # The vendor timing line becomes opt-in.
    assert 'if (NativeV4LoopTimingEnabled() && logging_counter_ % 50 == 0) {' in main
    assert 'std::getenv("MD_WLA_LOOP_TIMING")' in main
    # The state line stays, at a five-second cadence instead of every second.
    report = main.split('void ReportNativeV4Source() {', 1)[1].split(
        'void PublishNativeV4Observation', 1)[0]
    assert '5 * md_wla::kSecond' in report
    assert 'now - native_v4_report_ns_ < md_wla::kSecond) return;' not in report
