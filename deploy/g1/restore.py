"""Restore this archive to a NEW compatible G1 directory; never start devices/services."""
import argparse
import hashlib
import json
import platform
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tools'))
from verify import verify
import portable_deployment as portable


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--destination', type=Path, required=True)
    parser.add_argument('--site', type=Path, help='target robot site.json; default copies the archived robot settings')
    parser.add_argument('--camera-python', type=Path, default=Path('/usr/bin/python3'))
    parser.add_argument('--check-engines', action='store_true', help='load/rebuild TRT caches without DDS or device control')
    args = parser.parse_args()
    verify(ROOT)
    if platform.machine() != 'aarch64':
        parser.error('restore requires a compatible aarch64 G1; archive verification works on any host')
    target = args.destination.resolve()
    if target.exists():
        parser.error('destination must not exist; existing deployments are never overwritten')
    target.mkdir(parents=True)
    for name in ('assets', 'tools', 'deploy'):
        shutil.copytree(ROOT / name, target / name)
    if args.site:
        json.loads(args.site.read_text())
        shutil.copy2(args.site, target / 'deploy/site.json')
    runtime = ROOT / 'components/robot-runtime.tar.gz'
    python_root = target / 'runtime/python'
    portable.extract_files(runtime, 'home/unitree/runtimes/cpython-3.10.20-linux-aarch64-gnu', str(python_root))
    hand = target / 'runtime/hand'
    hand.mkdir()
    checkout = hand / 'revo2-sonic-integration'
    subprocess.run(['git', 'clone', '--quiet', str(ROOT / 'components/revo2-source.bundle'), str(checkout)], check=True)
    head = subprocess.check_output(['git', '-C', str(checkout), 'rev-parse', 'HEAD'], text=True).strip()
    if head != '895d45a7f8945dc398b280cdee9ce4040f3bd8ff':
        raise ValueError('restored hand source identity mismatch')
    portable.restore_runtime(runtime, 'home/unitree/lsy/md_wla_deploy/runtime/hand/venv',
                             str(hand / 'venv'), str(python_root / 'bin/python3.10'), 'cpython-310')
    portable.restore_runtime(runtime, 'home/unitree/venvs/sonic-camera-native38-20261008',
                             str(target / 'runtime/camera/venv'), str(args.camera_python), 'cpython-38')
    if args.check_engines:
        binary = target / 'assets/native-controller/g1_deploy_onnx_ref'
        models = target / 'assets/sonic'
        subprocess.run([str(binary), '--local-policy-engine-check', str(models / 'model_decoder.onnx'),
                        str(models / 'model_encoder.onnx')], check=True)
        manifest_path = target / 'assets/native-controller/manifest.json'
        manifest = json.loads(manifest_path.read_text())
        for name in ('encoder_model_encoder.trt', 'policy_model_decoder.trt'):
            relative = 'assets/sonic/' + name
            manifest['runtime_sha256'][relative] = hashlib.sha256((target / relative).read_bytes()).hexdigest()
        manifest['engine_cache_checked_on_target'] = True
        manifest_path.write_text(json.dumps(manifest, indent=2) + '\n')
    print('RESTORED ' + str(target) + '; edit deploy/site.json before hardware use. No service/controller/hand agent started.')


if __name__ == '__main__':
    main()
