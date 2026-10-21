"""Configure the formal SONIC/Thor controller inside the shared foreground launcher."""
import hashlib
import json
import subprocess

import md_wla_robot_start as entry
from md_wla_site import ROOT, settings

def configure(enable_hands=False, *, target_entry=None):
    entry = target_entry or __import__('md_wla_robot_start')
    base_native_argv = entry.native_argv_base
    site = settings()
    entry.ROOT = ROOT
    entry.BINARY = ROOT / 'assets/native-controller/g1_deploy_onnx_ref'
    entry.DECODER = ROOT / 'assets/sonic'
    entry.MOTIONS = ROOT / 'assets/sonic/reference'
    entry.LOCK = ROOT / 'service/.md_wla-native-5557.lock'
    entry.KEYS = (
        '] starts continuous local SONIC standing. Confirm standing, then [ hands over to Thor.\n'
        'Thor uses direct v4 tokens with raw decoder action history; no Thor target blend.\n'
        'Ordinary Thor gaps return directly to SONIC feedback control; fresh actions resume automatically.\n'
        'No total duration limit. o/O stops motion; Ctrl+C exits.\n'
        'Hands: ' + ('opted in; type arm then enable on Thor after a current body command is written.' if enable_hands else 'disabled.')
    )

    def native_argv(session, out, body_control_run_id=None, initial_observation_wait_s=None, thor_address=None):
        if session is not None:
            raise ValueError('formal controller uses fixed endpoints')
        manifest = json.loads((ROOT / 'assets/native-controller/manifest.json').read_text())
        for relative, digest in manifest['runtime_sha256'].items():
            path = ROOT / relative
            try:
                path.resolve().relative_to(ROOT)
            except ValueError:
                raise ValueError('escaping controller asset: ' + str(path))
            if not path.is_file():
                raise ValueError('missing or escaping controller asset: ' + str(path))
            if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
                raise ValueError('controller asset changed: ' + str(path))
        argv = base_native_argv(None, out, body_control_run_id, initial_observation_wait_s,
                                thor_address or site.get('thor_address'))
        argv[1] = site.get('dds_interface', 'eth1')
        argv[argv.index('--input-type') + 1] = 'sonic_thor'
        argv += ['--encoder-file', str(entry.DECODER / 'model_encoder.onnx')]
        if enable_hands:
            argv.append('--enable-hands')
        result = subprocess.run(argv + ['--local-policy-validate-argv'], capture_output=True,
                                text=True, timeout=15, check=True)
        records = [json.loads(line) for line in result.stdout.splitlines() if line.startswith('{')]
        if not any(record.get('passed') and record.get('input_type') == 'sonic_thor'
                   and record.get('hardware_io') is False for record in records):
            raise ValueError('formal native argument validation failed')
        return argv

    entry.native_argv = native_argv
