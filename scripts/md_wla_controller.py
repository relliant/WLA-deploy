"""Configure the formal SONIC/Thor controller inside the shared foreground launcher.

The body wire is the vendor's own ZeroMQ protocol-v4 token stream. This profile
carries no lease, session identity, anti-replay or remote STOP: the receiver
decides token freshness from its own receipt time and falls back to the local
encoder reference when no token is current. Provenance is therefore a structural
and capability check, not a digest check.
"""
import json
import os
import subprocess

from md_wla_site import ROOT, settings

# Kept identical to prepare_native_v4.DEFAULT_TOKEN_MAX_AGE_MS: the receiver
# ignores a token older than this and keeps standing on the local reference.
DEFAULT_TOKEN_MAX_AGE_MS = 500
# Fixed-endpoint flags the lease-guard candidates accepted. The protocol-v4
# profile has no session key and no observation bootstrap, so they are removed
# instead of being silently reinterpreted.
LEASE_ONLY_FLAGS = ('--wla-fixed-endpoint', '--wla-initial-observation-wait-s')


def controller_assets():
    """Paths whose presence and type this profile depends on."""
    return {
        'binary': ROOT / 'assets/native-controller/g1_deploy_onnx_ref',
        'encoder': ROOT / 'assets/sonic/model_encoder.onnx',
        'decoder': ROOT / 'assets/sonic/model_decoder.onnx',
        'config': ROOT / 'assets/sonic/observation_config.yaml',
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
    entry.DECODER = ROOT / 'assets/sonic'
    entry.MOTIONS = ROOT / 'assets/sonic/reference'
    entry.LOCK = ROOT / 'service/.md_wla-native-5557.lock'
    entry.KEYS = (
        '] starts continuous local SONIC standing on the stationary reference.\n'
        '   Confirm standing, then [ hands the decoder the Thor protocol-v4 token.\n'
        '   No token (or an expired one) is ignored: the local reference keeps standing.\n'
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
        argv = base_native_argv(None, out, body_control_run_id, initial_observation_wait_s,
                                thor_address or site.get('thor_address'))
        argv = strip_lease_only_flags(argv)
        # Base argv already selects --input-type zmq, wla_pose and 5556/5557.
        argv[1] = site.get('dds_interface', 'eth1')
        argv += ['--encoder-file', str(entry.DECODER / 'model_encoder.onnx'),
                 '--token-max-age-ms', str(int(site.get('token_max_age_ms',
                                                         DEFAULT_TOKEN_MAX_AGE_MS)))]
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
