#!/usr/bin/env python3
"""Inspect a full native build without constructing the controller; verify the hosted stop entry."""
from __future__ import annotations
import argparse
import base64
import json
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]

# The stop entry is repository code, not a per-candidate generated file: it is
# synced to the host's tools/ directory by src/md_wla_deploy_kit/sync_deployment.py and takes
# an explicit --binary path, so no code copy is left inside experiments/.
STOP_ENTRY_PATH = Path(__file__).resolve().parents[2] / 'entrypoints/g1/stop_native.py'


REMOTE = r'''
import datetime, json, pathlib, subprocess, sys
out = pathlib.Path(PAYLOAD['binary']).parents[3]
report_path = out / 'deployment-receipt.json'
build_info_stdout = out / 'build-info.stdout'
if report_path.exists() or build_info_stdout.exists():
    raise RuntimeError('Deployment evidence already exists; refusing overwrite')
# argv has exactly one argument; main returns before installing signals,
# creating G1Deploy or initializing any communication/backend.
p = subprocess.run([PAYLOAD['binary'], '--md_wla-build-info'],
                   capture_output=True, text=True, timeout=10)
(out / 'build-info.stdout').write_text(p.stdout)
(out / 'build-info.stderr').write_text(p.stderr)
info = json.loads(p.stdout) if p.returncode == 0 else None
info_ok = (info is not None and info.get('schema') == 'md_wla.native_build_info.v1'
           and info.get('topic') == 'wla_pose' and info.get('body_token_dimensions') == 64
           and info.get('controller_constructed') is False
           and info.get('hardware_io') is False and info.get('planner_required') is False
           and info.get('encoder_required') is False
           and info.get('fixed_endpoint_supported') is True)
# Verify the persistent, repository-owned stop entry on the host, not a copy
# inside this candidate directory.
stop_entry = pathlib.Path('/home/unitree/lsy/md_wla_deploy/tools/stop_native.py')
check = subprocess.run(['/usr/bin/python3', '-I', '-B', str(stop_entry), 'check',
                        '--binary', PAYLOAD['binary']],
                       capture_output=True, text=True, timeout=10)
(out / 'stop-check.stdout').write_text(check.stdout)
(out / 'stop-check.stderr').write_text(check.stderr)
check_record = json.loads(check.stdout) if check.stdout.strip() else None
# Absence is expected. It is NOT a passed live stop qualification.
absent = (check.returncode == 4 and check_record is not None
          and check_record.get('status') == 'target_not_unique_or_absent'
          and check_record.get('matching_pids') == [])
report = {
    'schema': 'md_wla.native_candidate_deployment.v1',
    'created_at': datetime.datetime.now(datetime.timezone.utc).isoformat(),
    'binary': PAYLOAD['binary'],
    'files_deployed': True, 'full_controller_built': True,
    'build_info_returncode': p.returncode, 'build_info': info,
    'build_info_passed': info_ok,
    'stop_entry': str(stop_entry),
    'stop_check_returncode': check.returncode, 'stop_check_result': check_record,
    'candidate_process_absent': absent,
    'controller_constructed': False, 'controller_started': False,
    'robot_commands_sent': 0, 'physical_stop_verified': False,
    'physical_control_ready': False,
    'activation_blockers': [
        'on-site explicit startup authorization and first-token handover not physically qualified',
        'live source timestamps and physical hand calibration unresolved',
        'physical body/hand stop acceptance pending',
    ],
}
report['deployment_passed'] = info_ok and absent
report_path.write_text(json.dumps(report, indent=2) + '\n')
print(json.dumps(report))
sys.exit(0 if report['deployment_passed'] else 1)
'''


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--candidate', type=Path, required=True)
    args = parser.parse_args()
    out = args.candidate.resolve()
    if not re.fullmatch(r'md_wla-native-[a-zA-Z0-9-]+', out.name):
        parser.error('candidate must be a directory named md_wla-native-*')
    if not (out / 'robot-build-receipt.json').is_file():
        parser.error('candidate requires a completed full robot build receipt')
    if (out / 'robot-deployment-receipt.json').exists():
        parser.error('stage evidence already exists; refusing overwrite')
    receipt = json.loads((out / 'robot-build-receipt.json').read_text())
    if not receipt.get('passed') or not receipt.get('controller_built'):
        parser.error('candidate requires a passed full robot build receipt')
    binary = receipt['binary']
    if not STOP_ENTRY_PATH.is_file():
        parser.error('missing repository stop entry: ' + str(STOP_ENTRY_PATH))
    # Validate the shipped stop entry without copying it into the candidate tree.
    compile(STOP_ENTRY_PATH.read_text(), 'stop_native.py', 'exec')
    compile(REMOTE, 'stage_remote.py', 'exec')
    payload = {'binary': binary}
    encoded = base64.b64encode(json.dumps(payload).encode()).decode()
    program = 'import base64,json\nPAYLOAD=json.loads(base64.b64decode(' + repr(encoded) + '))\n' + REMOTE
    argv = ['ssh', '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=yes',
            '-o', 'ConnectTimeout=8', '-o', 'ConnectionAttempts=1',
            '-J', 'mondo-thor', 'unitree@192.168.103.74', '/usr/bin/python3 -I -B -']
    p = subprocess.run(argv, input=program, capture_output=True, text=True, timeout=45)
    (out / 'stage.stdout').write_text(p.stdout)
    (out / 'stage.stderr').write_text(p.stderr)
    print(p.stdout, end='')
    print(p.stderr, end='', file=sys.stderr)
    if p.stdout.strip():
        result = json.loads(p.stdout)
        (out / 'robot-deployment-receipt.json').write_text(json.dumps(result, indent=2) + '\n')
    sys.exit(p.returncode)


if __name__ == '__main__':
    sys.exit(main())
