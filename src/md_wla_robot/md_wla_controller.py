"""Configure the formal SONIC/Thor controller inside the shared foreground launcher.

The body wire is the vendor's own ZeroMQ protocol-v4 token stream. This profile
carries no lease, session identity, anti-replay or remote STOP: the receiver
records token receipt age for diagnostics and holds the last accepted token until
an explicit operator pause. Provenance is therefore a structural
and capability check, not a digest check.
"""
import json
import os
import subprocess

from md_wla_common.md_wla_site import ROOT, settings

# Launcher compatibility for older installed binaries, where omitting this argv
# would restore their shorter 500 ms default. New binaries warn and ignore it.
DEFAULT_TOKEN_MAX_AGE_MS = 500
# Fixed-endpoint flags the lease-guard candidates accepted. The protocol-v4
# profile has no session key and no observation bootstrap, so they are removed
# instead of being silently reinterpreted.
LEASE_ONLY_FLAGS = ('--wla-fixed-endpoint', '--wla-initial-observation-wait-s')

# SONIC v1.1 payload. It lives beside the v1.0 payload instead of replacing it,
# so a rollback is a path change rather than a re-download: same controller
# binary, different model/config pair. The encoder input narrowed from 1762 to
# 1751 because the anchor orientation became robot-heading-normalized, so the
# encoder, the decoder and the observation config must move together.
SONIC_VERSION = 'sonic_v1.1'
SONIC_ASSET_DIRNAME = 'assets/sonic-v1_1'
# Reference-motion CSVs are input data, not part of the model contract, and only
# planner playback consumes them. The v1.1 payload shares the v1.0 library.
SONIC_REFERENCE_DIRNAME = 'assets/sonic/reference'
SONIC_TOKEN_DIMENSIONS = 64
SONIC_V11_ENCODER_OBSERVATIONS = (
    'encoder_mode_4',
    'motion_joint_positions_10frame_step5',
    'motion_joint_velocities_10frame_step5',
    'motion_anchor_orientation_heading_10frame_step5',
    'motion_anchor_orientation_heading',
    'motion_joint_positions_lowerbody_10frame_step5',
    'motion_joint_velocities_lowerbody_10frame_step5',
    'vr_3point_local_target',
    'vr_3point_local_orn_target',
    'smpl_joints_10frame_step1',
    'smpl_anchor_orientation_heading_10frame_step1',
    'motion_joint_positions_wrists_10frame_step1',
)
SONIC_V11_STANDING_OBSERVATIONS = (
    'encoder_mode_4',
    'motion_joint_positions_10frame_step5',
    'motion_joint_velocities_10frame_step5',
    'motion_anchor_orientation_heading_10frame_step5',
)
# Hardware gain tuning lives in deploy/site.json, not in this file: it is a
# per-robot property. SONIC v1.1's tested tuning is "4,10=1.5" for both Kp and
# Kd (left and right ankle pitch); an empty value keeps the built-in gains.
SITE_MOTOR_KP_SCALE = 'motor_kp_scale'
SITE_MOTOR_KD_SCALE = 'motor_kd_scale'


def sonic_asset_dir():
    """Resolved at call time: the deployment root is configuration, not a constant."""
    return ROOT / SONIC_ASSET_DIRNAME


def controller_assets():
    """Paths whose presence and type this profile depends on."""
    return {
        'binary': ROOT / 'assets/native-controller/g1_deploy_onnx_ref',
        'encoder': sonic_asset_dir() / 'model_encoder.onnx',
        'decoder': sonic_asset_dir() / 'model_decoder.onnx',
        'config': sonic_asset_dir() / 'observation_config.yaml',
    }


def verify_controller_assets(paths=None):
    """Structural checks only: regular files inside ROOT, binary executable.

    Deliberately no SHA-256: the deployment decision is that this chain does not
    verify digests at runtime. What remains verified is identity of purpose:
    every path exists, is a regular non-symlink file, stays inside the
    deployment root, and the binary is executable.
    """
    paths = paths or controller_assets()
    for name, path in paths.items():
        if path.is_symlink() or not path.is_file():
            raise ValueError('missing or symlinked controller asset: ' + name + '=' + str(path))
        try:
            path.resolve().relative_to(ROOT.resolve())
        except ValueError:
            raise ValueError('controller asset escapes the deployment root: ' + str(path))
    if not os.access(paths['binary'], os.X_OK):
        raise ValueError('controller is not executable: ' + str(paths['binary']))
    return sorted(str(path) for path in paths.values())


def parse_observation_config(text):
    """Read the subset of the vendor YAML that decides the model contract.

    The file uses the same `- name:` line shape for policy observations, encoder
    observations and every encoder mode, so this parser dispatches on indentation
    instead of matching keywords: reading it wrongly would let a v1.0 config pass
    for a v1.1 encoder.
    """
    config = {'observations': [], 'encoder_observations': [], 'encoder_modes': [],
              'dimension': None, 'use_fp16': None}
    section = None
    subsection = None
    current_mode = None
    for raw_line in text.splitlines():
        line = raw_line.rstrip()
        stripped = line.strip()
        if not stripped or stripped.startswith('#'):
            continue
        indent = len(line) - len(stripped)
        if indent == 0:
            section = stripped[:-1] if stripped.endswith(':') else None
            subsection = None
            continue
        if section == 'observations':
            if stripped.startswith('- name:'):
                config['observations'].append([_yaml_value(stripped), None])
            elif stripped.startswith('enabled:') and config['observations']:
                config['observations'][-1][1] = stripped.split(':', 1)[1].strip() == 'true'
            continue
        if section != 'encoder':
            continue
        if indent == 2:
            if stripped.startswith('dimension:'):
                config['dimension'] = int(stripped.split(':', 1)[1])
            elif stripped.startswith('use_fp16:'):
                config['use_fp16'] = stripped.split(':', 1)[1].strip() == 'true'
            elif stripped.startswith('encoder_observations:'):
                subsection = 'encoder_observations'
            elif stripped.startswith('encoder_modes:'):
                subsection = 'encoder_modes'
            continue
        if subsection == 'encoder_observations':
            if stripped.startswith('- name:'):
                config['encoder_observations'].append([_yaml_value(stripped), None])
            elif stripped.startswith('enabled:') and config['encoder_observations']:
                config['encoder_observations'][-1][1] = stripped.split(':', 1)[1].strip() == 'true'
            continue
        if subsection != 'encoder_modes':
            continue
        if indent == 4 and stripped.startswith('- name:'):
            current_mode = {'name': _yaml_value(stripped), 'mode_id': None,
                            'required_observations': []}
            config['encoder_modes'].append(current_mode)
        elif current_mode is not None and stripped.startswith('mode_id:'):
            current_mode['mode_id'] = int(stripped.split(':', 1)[1])
        elif current_mode is not None and indent >= 8 and stripped.startswith('- '):
            current_mode['required_observations'].append(stripped[2:].strip())
    return config


def _yaml_value(line):
    """Value of a `- name: "value"` line, without quotes."""
    return line.split(':', 1)[1].strip().strip('"').strip("'")


def enabled_names(entries):
    return tuple(name for name, enabled in entries if enabled)


def verify_sonic_v1_1_contract(config_path):
    """Refuse a model/config pair that is not exactly SONIC v1.1.

    The controller validates the same contract at startup; this earlier check
    keeps an operator from pairing the v1.1 encoder with a v1.0 config, which is
    exactly the mistake a directory rename would hide.
    """
    config = parse_observation_config(config_path.read_text())
    if config['dimension'] != SONIC_TOKEN_DIMENSIONS or config['use_fp16'] is not False:
        raise ValueError('observation config is not a 64-token fp32 encoder: ' + str(config_path))
    if enabled_names(config['encoder_observations']) != SONIC_V11_ENCODER_OBSERVATIONS:
        raise ValueError('observation config is not the SONIC v1.1 encoder contract '
                         '(robot-heading-normalized anchor orientation): ' + str(config_path))
    standing_modes = [mode for mode in config['encoder_modes'] if mode['mode_id'] == 0]
    if (len(standing_modes) != 1 or standing_modes[0]['name'] != 'g1'
            or tuple(standing_modes[0]['required_observations'])
            != SONIC_V11_STANDING_OBSERVATIONS):
        raise ValueError('observation config has no SONIC v1.1 g1 mode-0 standing contract: '
                         + str(config_path))
    return {'sonic_version': SONIC_VERSION, 'encoder_input_dimensions': 1751,
            'decoder_input_dimensions': 994, 'token_dimensions': SONIC_TOKEN_DIMENSIONS}


def strip_lease_only_flags(argv):
    """Drop flags that only exist for the lease-guard candidates."""
    result = []
    index = 0
    while index < len(argv):
        value = argv[index]
        if value == '--wla-initial-observation-wait-s':
            index += 2  # flag plus its value
            continue
        if value == '--wla-fixed-endpoint':
            index += 1
            continue
        result.append(value)
        index += 1
    return result


def configure(enable_hands=False, *, target_entry=None):
    entry = target_entry or __import__('md_wla_robot_start')
    base_native_argv = entry.native_argv_base
    site = settings()
    entry.ROOT = ROOT
    entry.BINARY = controller_assets()['binary']
    entry.DECODER = sonic_asset_dir()
    entry.MOTIONS = ROOT / SONIC_REFERENCE_DIRNAME
    entry.LOCK = ROOT / 'service/.md_wla-native-5557.lock'
    entry.KEYS = (
        '] starts continuous local SONIC v1.1 standing on the stationary reference.\n'
        '   Confirm standing, then [ hands the decoder the Thor protocol-v4 token.\n'
        '   p/P pauses: hold measured arms and finger targets; legs keep standing. [ resumes.\n'
        '   New native binary: token age is diagnostic; the last token remains active until p/P.\n'
        '   [ clears the old token and requires a token received after the key.\n'
        '   Legacy --token-max-age-ms remains in argv for old installed binaries; new binaries ignore it.\n'
        '   No total duration limit. o/O stops motion; Ctrl+C exits.\n'
        '   Hands: ' + ('opted in; the enabled heartbeat follows a fresh successful DDS write, '
                        'so arm then enable once the body is standing.' if enable_hands
                        else 'disabled.') + '\n'
        '   No remote STOP, session identity, anti-replay or clock mapping on this wire.'
    )

    def native_argv(session, out, body_control_run_id=None, initial_observation_wait_s=None,
                    thor_address=None):
        if session is not None:
            raise ValueError('formal controller uses fixed endpoints')
        verify_controller_assets()
        verify_sonic_v1_1_contract(controller_assets()['config'])
        argv = base_native_argv(None, out, body_control_run_id, initial_observation_wait_s,
                                thor_address or site.get('thor_address'))
        argv = strip_lease_only_flags(argv)
        # Base argv already selects --input-type zmq, wla_pose and 5556/5557.
        argv[1] = site.get('dds_interface', 'eth1')
        argv += ['--encoder-file', str(entry.DECODER / 'model_encoder.onnx'),
                 '--token-max-age-ms', str(int(site.get('token_max_age_ms',
                                                         DEFAULT_TOKEN_MAX_AGE_MS)))]
        # Gain factors are site configuration: they describe this robot's ankles,
        # not the model. The controller rejects a malformed value at startup.
        for flag, key in (('--motor-kp-scale', SITE_MOTOR_KP_SCALE),
                          ('--motor-kd-scale', SITE_MOTOR_KD_SCALE)):
            value = site.get(key)
            if value is None:
                continue
            if not isinstance(value, str) or not value.strip():
                raise ValueError('site ' + key + ' must be a <motor-list>=<factor> string')
            argv += [flag, value.strip()]
        if enable_hands:
            argv.append('--enable-hands')
        checked = subprocess.run(argv + ['--local-policy-validate-argv'], capture_output=True,
                                 text=True, timeout=15)
        records = [json.loads(line) for line in checked.stdout.splitlines() if line.startswith('{')]
        if checked.returncode != 0 or not any(
                record.get('passed') is True and record.get('input_type') == 'zmq'
                and record.get('controller_constructed') is False
                and record.get('hardware_io') is False for record in records):
            raise ValueError('formal native argument validation failed: '
                             + (checked.stderr or checked.stdout)[-2000:])
        return argv

    entry.native_argv = native_argv
