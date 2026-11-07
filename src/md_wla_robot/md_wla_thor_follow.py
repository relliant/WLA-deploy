#!/usr/bin/env python3
"""ARCHIVE ONLY: the body-only r18 Thor handover candidate.

Not a runtime entry. The formal deployment uses the protocol-v4 controller
profile instead, which has no lease, no session identity and no remote STOP, and
which returns to the local standing reference when no token is current. Keep this
file as the record of the r18 body-only candidate and its explicit handover.

Opt-in body-only Thor follow, after operator-confirmed local standing. The hand
agent may be started by this session solely for real model observations; body
heartbeats stay armed and this entry grants no hand-actuation permission.
"""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import md_wla_robot.md_wla_local_stand as baseline
import md_wla_robot.md_wla_robot_session as session

entry = session.entry
BINARY = entry.ROOT / 'assets/native-controller-20261021-r18/g1_deploy_onnx_ref'
BASE_NATIVE_ARGV = baseline.BASE_NATIVE_ARGV


def verify_candidate():
    expected = {
        baseline.ENCODER: baseline.EXPECTED_ENCODER_SHA256,
        entry.DECODER / 'model_decoder.onnx': baseline.EXPECTED_DECODER_SHA256,
        entry.DECODER / 'observation_config.yaml': baseline.EXPECTED_CONFIG_SHA256,
    }
    for path, digest in expected.items():
        if path.is_symlink() or not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise ValueError('Thor candidate model identity mismatch: ' + str(path))
    if BINARY.is_symlink() or not BINARY.is_file():
        raise ValueError('missing persistent Thor candidate: ' + str(BINARY))
    result = subprocess.run([str(BINARY), '--md_wla-build-info'], capture_output=True,
                            text=True, check=True, timeout=15)
    info = json.loads(result.stdout)
    if (info.get('thor_handover_revision') != 18 or info.get('thor_input_enabled') is not True
            or info.get('hand_actuation_enabled') is not False
            or info.get('local_sensor_snapshot_revision') != 1
            or info.get('controller_constructed') is not False):
        raise ValueError('wrong Thor handover candidate build identity')


def thor_native_argv(session_id, out, body_control_run_id=None, initial_observation_wait_s=None,
                     thor_address=None):
    if session_id is not None:
        raise ValueError('Thor standing handover uses fixed endpoints, not external session overrides')
    argv = BASE_NATIVE_ARGV(None, out, body_control_run_id, initial_observation_wait_s, thor_address)
    argv[0] = str(BINARY)
    argv[argv.index('--input-type') + 1] = 'thor_standing'
    return argv + ['--encoder-file', str(baseline.ENCODER)]


def checked_thor_native_argv(*args, **kwargs):
    argv = thor_native_argv(*args, **kwargs)
    result = subprocess.run(argv + ['--local-policy-validate-argv'], capture_output=True,
                            text=True, timeout=15)
    records = [json.loads(line) for line in result.stdout.splitlines() if line.startswith('{')]
    if result.returncode != 0 or not any(
            record.get('schema') == 'md_wla.local_policy_argv.v1' and record.get('passed') is True
            and record.get('controller_constructed') is False and record.get('hardware_io') is False
            and record.get('input_type') == 'thor_standing' for record in records):
        raise ValueError('Thor native argv rejected: ' + (result.stderr or result.stdout)[-2000:])
    print('Thor native argv validated without controller construction.', flush=True)
    return argv


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--permit-controller-start', action='store_true')
    parser.add_argument('--dry-run', action='store_true')
    parser.add_argument('--thor-address', type=session.ipv4, default=session.THOR_ADDRESS)
    parser.add_argument('--hand-mode', choices=('agent', 'none'), default='agent',
                        help='agent opens both hands for feedback; none requires an external feedback owner')
    args = parser.parse_args(argv)
    if not args.dry_run and not args.permit_controller_start:
        parser.error('starting this candidate requires --permit-controller-start')
    try:
        verify_candidate()
        entry.BINARY = BINARY
        entry.native_argv = checked_thor_native_argv
        entry.KEYS = (
            '] starts the standing-qualified LOCAL policy, independent of Thor.\n'
            '[ is a one-shot handover request ONLY after physically confirming standing.\n'
            'Requires completed local blend, fresh local command and current Thor row.\n'
            'Hands remain disarmed. No automatic fallback, rearm or expired-token reuse.\n'
            '60-second total validation window; o/O stops motion, Ctrl+C exits. Hardware estop remains required.'
        )
        if args.dry_run:
            # Unlike the session print-only check, run the actual native parser too.
            code = entry.main(['--dry-run', '--thor-address', args.thor_address])
            if code:
                return code
        forwarded = ['--thor-address', args.thor_address, '--hand-mode', args.hand_mode]
        if args.dry_run:
            forwarded.append('--dry-run')
        return session.main(forwarded, controller_profile='legacy')
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print('Thor follow refused: ' + str(error), file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
