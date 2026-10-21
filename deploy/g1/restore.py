"""Restore this archive to a NEW compatible G1 directory; never start devices/services.

This chain deliberately does not compare digests: the deployment decision is that
runtime and restore perform structural checks only. What remains verified is that
every expected payload is present, is a regular file or directory, does not
escape the archive, and that the platform matches. That is not proof of
byte-identity; keep the archive itself under your own control.
"""
import argparse
import json
import platform
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tools'))
import portable_deployment as portable

# Payloads this archive must contain for a deployment to be possible at all.
REQUIRED = (
    'assets/native-controller/g1_deploy_onnx_ref',
    'assets/native-controller/manifest.json',
    'assets/sonic/model_encoder.onnx',
    'assets/sonic/model_decoder.onnx',
    'assets/sonic/observation_config.yaml',
    'tools/md_wla_robot_session.py',
    'tools/md_wla_controller.py',
    'deploy/site.json',
    'components/robot-runtime.tar.gz',
    'components/revo2-source.bundle',
)


def check_archive(root=ROOT):
    """Structural check of the archive; no digest comparison."""
    missing = []
    for name in REQUIRED:
        path = root / name
        try:
            path.resolve().relative_to(root.resolve())
        except ValueError:
            raise ValueError('archive entry escapes the archive: ' + name)
        if path.is_symlink() or not path.exists():
            missing.append(name)
    if missing:
        raise ValueError('incomplete archive; missing: ' + ', '.join(sorted(missing)))
    binary = root / 'assets/native-controller/g1_deploy_onnx_ref'
    if not binary.is_file():
        raise ValueError('controller payload is not a regular file')
    return len(REQUIRED)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--destination', type=Path, required=True)
    parser.add_argument('--site', type=Path, help='target robot site.json; default copies the archived robot settings')
    parser.add_argument('--camera-python', type=Path, default=Path('/usr/bin/python3'))
    parser.add_argument('--check-engines', action='store_true', help='load/rebuild TRT caches without DDS or device control')
    args = parser.parse_args()
    checked = check_archive(ROOT)
    print('ARCHIVE_CHECKED structural_entries=' + str(checked) + ' digests=not_compared')
    if platform.machine() != 'aarch64':
        parser.error('restore requires a compatible aarch64 G1; the structural check works on any host')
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
        manifest['engine_cache_checked_on_target'] = True
        manifest_path.write_text(json.dumps(manifest, indent=2) + '\n')
    print('RESTORED ' + str(target) + '; edit deploy/site.json before hardware use. No service/controller/hand agent started.')


if __name__ == '__main__':
    main()
