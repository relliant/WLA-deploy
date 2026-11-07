#!/usr/bin/env python3
"""ARCHIVE ONLY: the frozen r17d local standing qualification.

This is not a runtime entry for the formal deployment. The running system is
`tools/md_wla_robot_session.py`, which uses the protocol-v4 controller profile in
`tools/md_wla_controller.py`. Keep this file because it is the exact entry that
produced the accepted r17d standing run, and it stays reproducible evidence.

Explicit local-only SONIC standing qualification; no Thor or hand agent.
Starting the process is not motor authorization: the operator must press ].
[ never enables Thor here.
"""
import hashlib
import json
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import md_wla_robot.md_wla_robot_start as entry

BINARY = entry.ROOT / 'assets/native-controller-20261021-r17d/g1_deploy_onnx_ref'
ENCODER = entry.ROOT / 'assets/encoder-engine-sonic-v1-20261020/model_encoder.onnx'
EXPECTED_ENCODER_SHA256 = '013ab0287236aa2721e13f1e936d699db982302d0de0bfcdae76d5c3245362d3'
EXPECTED_DECODER_SHA256 = 'c7241a123eaa36b5d64bad19540efde93cac1ad443bd4572fd12ca99898118ed'
EXPECTED_CONFIG_SHA256 = '466d05947c78af6c76388adfb86e3a2a77b2a1d921a64883ed3d085ebf58de1b'
BASE_NATIVE_ARGV = entry.native_argv_base


def local_native_argv(session, out, body_control_run_id=None, initial_observation_wait_s=None,
                      thor_address=None):
    if session is not None:
        raise ValueError('local-only standing does not accept external sessions')
    argv = BASE_NATIVE_ARGV(None, out, body_control_run_id, initial_observation_wait_s, thor_address)
    argv[0] = str(BINARY)
    argv[argv.index('--input-type') + 1] = 'local_standing'
    return argv + ['--encoder-file', str(ENCODER)]


def verify_local_models():
    expected = {
        ENCODER: EXPECTED_ENCODER_SHA256,
        entry.DECODER / 'model_decoder.onnx': EXPECTED_DECODER_SHA256,
        entry.DECODER / 'observation_config.yaml': EXPECTED_CONFIG_SHA256,
    }
    for path, digest in expected.items():
        if path.is_symlink() or not path.is_file():
            raise ValueError('missing or symlinked local policy asset: ' + str(path))
        if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise ValueError('local v1.0 model/config identity mismatch: ' + str(path))
    if BINARY.is_symlink() or not BINARY.is_file():
        raise ValueError('missing or symlinked local policy binary: ' + str(BINARY))
    result = subprocess.run([str(BINARY), '--md_wla-build-info'], capture_output=True,
                            text=True, timeout=15, check=True)
    info = json.loads(result.stdout)
    if (info.get('local_policy_revision') != 17 or info.get('thor_input_enabled') is not False
            or info.get('local_policy_argv_revision') != 1
            or info.get('local_sensor_snapshot_revision') != 1
            or info.get('controller_constructed') is not False):
        raise ValueError('binary is not the qualified local-policy-only candidate')


def checked_local_native_argv(*args, **kwargs):
    argv = local_native_argv(*args, **kwargs)
    try:
        result = subprocess.run(argv + ['--local-policy-validate-argv'], capture_output=True,
                                text=True, timeout=15)
        records = [json.loads(line) for line in result.stdout.splitlines() if line.startswith('{')]
        valid = any(record.get('schema') == 'md_wla.local_policy_argv.v1'
                    and record.get('passed') is True
                    and record.get('controller_constructed') is False
                    and record.get('hardware_io') is False for record in records)
        if result.returncode != 0 or not valid:
            raise ValueError('native argument validation failed: ' + (result.stderr or result.stdout)[-2000:])
    except (OSError, subprocess.SubprocessError) as error:
        raise ValueError('native argument validation could not run: ' + str(error)) from error
    print('Native argument validation passed; controller not constructed.', flush=True)
    return argv


def main(argv=None):
    try:
        verify_local_models()
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print('Local standing startup refused: ' + str(error), file=sys.stderr)
        return 1
    entry.BINARY = BINARY
    entry.native_argv = checked_local_native_argv
    entry.KEYS = (
        '] starts local stationary encoder+decoder control after guarded initialization.\n'
        '[ is disabled; no Thor subscription and no hand agent are started.\n'
        'Reference is a command, not measured standing proof. Keep physical support.\n'
        'Validation lasts at most 60 seconds after motor authorization.\n'
        'o/O stops motion; Ctrl+C exits. Software stop is NOT a hardware emergency stop.'
    )
    return entry.main(argv)


if __name__ == '__main__':
    raise SystemExit(main())
