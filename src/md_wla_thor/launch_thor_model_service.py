#!/usr/bin/env python3
"""Launch a selected BrainCo model in the existing isolated runtime, foreground.

Example (self-contained Revo2 v2 bundle):
  python tools/launch_thor_model_service.py --root /deployment \
    --bundle /models/A/bundle \
    --python /deployment/.venv-md_wla-thor/bin/python
For a legacy v1 bundle, also pass its explicit external --model-path.
Then use md_wla_thor_ops.py status/stop --root /deployment --bundle /models/A/bundle.
No robot transports, service installation, historical evidence or parity gates.
"""
import argparse
import datetime
import fcntl
import json
import os
from pathlib import Path
import socket
import stat
import sys
import uuid

# -I excludes the script directory. Only our explicitly located sibling scripts
# are added; installed md_wla remains the sole source of model implementation.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from md_wla_thor.wla.wla_model_selection import load_selection
from md_wla_common.md_wla_site import tool_path

HOST = '127.0.0.1'
PORT = 18077
SCHEMA = 'wla.deploy.thor_model_service_launch.v2'
LEGACY_SCHEMA = 'wla.deploy.thor_model_service_launch.v1'
AUTHORIZATION = {'no_robot': True, 'actuation': False, 'stop_other_services': False}


def open_directory(path):
    """Walk absolute directory ancestors without following symlinks."""
    path = Path(path)
    if not path.is_absolute() or '..' in path.parts or path != Path(os.path.normpath(path)):
        raise ValueError('Expected an absolute directory without traversal')
    fd = os.open('/', os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        for part in path.parts[1:]:
            next_fd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC,
                              dir_fd=fd)
            os.close(fd)
            fd = next_fd
        return fd
    except BaseException:
        os.close(fd)
        raise


def read_regular(path):
    path = Path(path)
    parent = open_directory(path.parent)
    fd = None
    try:
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
                     dir_fd=parent)
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError('Expected regular file: ' + str(path))
        with os.fdopen(fd, 'rb') as stream:
            fd = None
            return stream.read()
    finally:
        if fd is not None:
            os.close(fd)
        os.close(parent)


def ensure_directory(path):
    path = Path(path)
    parent = open_directory(path.parent)
    try:
        try:
            os.mkdir(path.name, mode=0o700, dir_fd=parent)
        except FileExistsError:
            pass
        fd = os.open(path.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC,
                     dir_fd=parent)
        info = os.fstat(fd)
        if info.st_uid != os.geteuid() or info.st_mode & 0o022:
            os.close(fd)
            raise ValueError('Directory must be owned by this user and not writable by others')
        return fd
    finally:
        os.close(parent)


def service_directory(root):
    return ensure_directory(Path(root) / 'service')


def run_root(root):
    """Create and validate ROOT/experiments/service for this launch.

    Only the directory that holds this launch's receipts must be private: the
    deployment root's own experiments/ directory is group-writable on the Thor
    hosts, and refusing it would block every launch. The leaf is still required to
    be this user's, non-symlinked and not writable by anyone else.
    """
    path = Path(root) / 'experiments' / 'service'
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = os.lstat(path)
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        raise ValueError('Run directory must be a real directory: ' + str(path))
    if info.st_uid != os.geteuid() or info.st_mode & 0o022:
        raise ValueError('Run directory must be owned by this user and not writable by others: ' + str(path))
    return path


def acquire_lock(service_fd):
    fd = os.open('launcher.lock', os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK,
                 0o600, dir_fd=service_fd)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or info.st_uid != os.geteuid() or info.st_mode & 0o022):
            raise ValueError('Unsafe service lock file')
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError('Service launcher is already owned by a running process') from exc
        os.set_inheritable(fd, True)
        return fd
    except BaseException:
        os.close(fd)
        raise


def publish(directory_fd, name, record, *, replace=False):
    """Atomic fsynced JSON; immutable records refuse replacement."""
    temp = '.publish-' + uuid.uuid4().hex
    payload = (json.dumps(record, indent=2, sort_keys=True, allow_nan=False) + '\n').encode()
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                 0o600, dir_fd=directory_fd)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        if replace:
            try:
                info = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
            except FileNotFoundError:
                pass
            else:
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise ValueError('Unsafe current-run or state pointer')
            os.replace(temp, name, src_dir_fd=directory_fd, dst_dir_fd=directory_fd)
        else:
            os.link(temp, name, src_dir_fd=directory_fd, dst_dir_fd=directory_fd,
                    follow_symlinks=False)
        os.fsync(directory_fd)
    finally:
        try:
            os.unlink(temp, dir_fd=directory_fd)
        except FileNotFoundError:
            pass


def process_identity(pid):
    # comm can contain spaces and parentheses; fields after its final ')' start
    # at stat field 3. starttime is field 22, not the process's wall-clock time.
    raw = Path('/proc/' + str(pid) + '/stat').read_text()
    fields = raw[raw.rfind(')') + 2:].split()
    if fields[0] == 'Z':
        raise ProcessLookupError('Process is a zombie')
    return {'pid': pid, 'start_ticks': int(fields[19]),
            'boot_id': Path('/proc/sys/kernel/random/boot_id').read_text().strip()}


def check_port_available():
    # A final real bind in the runner closes the check/bind race. This early
    # refusal avoids importing the GPU runtime when another listener is present.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind((HOST, PORT))
        except OSError as exc:
            raise ValueError('Port 127.0.0.1:18077 is busy; no process was stopped') from exc


def torch_num_threads(environment):
    value = environment.get('MD_WLA_TORCH_NUM_THREADS', '4')
    try:
        threads = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError('MD_WLA_TORCH_NUM_THREADS must be a positive integer') from exc
    if threads < 1:
        raise ValueError('MD_WLA_TORCH_NUM_THREADS must be a positive integer')
    return threads


def architecture_environment(selection, environment):
    environment = dict(environment)
    architecture = selection.manifest.get('architecture_environment')
    if not isinstance(architecture, dict) or not architecture:
        raise ValueError('Bundle must declare its architecture environment')
    undeclared = {key for key in environment if key.startswith('MD_WLA_DIAGNOSTIC_')} - set(architecture)
    if undeclared:
        raise ValueError('Undeclared model diagnostic overrides: ' + ', '.join(sorted(undeclared)))
    for key, value in architecture.items():
        if (not isinstance(key, str) or not key.startswith('MD_WLA_DIAGNOSTIC_')
                or not isinstance(value, str) or value not in ('0', '1')):
            raise ValueError('Invalid bundle architecture environment')
        if key in environment and environment[key] != value:
            raise ValueError('Conflicting architecture environment: ' + key)
        environment[key] = value
    # Preserve explicit accepted kernel/device configuration; require the normal
    # fast-kernel preflight by default, not a precision or model-route override.
    environment.setdefault('MD_WLA_REQUIRE_QWEN35_FAST_KERNELS', '1')
    if environment['MD_WLA_REQUIRE_QWEN35_FAST_KERNELS'] not in ('0', '1'):
        raise ValueError('MD_WLA_REQUIRE_QWEN35_FAST_KERNELS must be 0 or 1')
    # Bound the GPU service's CPU pool so observation/HTTP work has headroom.
    # This is configurable: latency must still be measured under live load.
    # Configure before importing torch; the owner also sets the intra-op pool.
    threads = str(torch_num_threads(environment))
    environment['MD_WLA_TORCH_NUM_THREADS'] = threads
    environment.setdefault('OMP_NUM_THREADS', threads)
    environment.setdefault('MKL_NUM_THREADS', threads)
    environment.update(HF_HUB_OFFLINE='1', TRANSFORMERS_OFFLINE='1',
                       PYTHONUNBUFFERED='1', PYTHONNOUSERSITE='1')
    return environment


def construction_for(selection, model_path):
    if selection.manifest['schema'] == 'g1.revo2.bundle.v2':
        if model_path is not None:
            raise ValueError('Revo2 v2 is self-contained and rejects external --model-path')
        return 'bundle', None
    if model_path is None:
        raise ValueError('Legacy bundle requires an explicit --model-path; migrate to Revo2 v2 for bundle-only loading')
    resolved = Path(model_path).resolve(strict=True)
    if not resolved.is_dir():
        raise ValueError('model-path must be a local backbone directory')
    return 'legacy_external', resolved


def launch(root, bundle, model_path=None, python=None):
    root = Path(root).absolute()
    root_fd = open_directory(root)
    os.close(root_fd)
    selection = load_selection(bundle)
    construction_mode, model_path = construction_for(selection, model_path)
    if python is None:
        candidates = (root / '.venv-md-wla-thor-bridge/bin/python',
                      root / '.venv-md_wla-thor/bin/python')
        python = next((candidate for candidate in candidates if candidate.is_file()), candidates[0])
    python = Path(python).absolute()
    python_parent = open_directory(python.parent)
    os.close(python_parent)
    if not python.is_file() or not os.access(python, os.X_OK):
        raise ValueError('Missing executable isolated runtime interpreter')
    runner = tool_path('thor_model_service.py', 'thor')
    read_regular(runner)
    environment = architecture_environment(selection, os.environ)
    service_fd = service_directory(root)
    lock_fd = None
    run_fd = None
    try:
        lock_fd = acquire_lock(service_fd)
        check_port_available()
        run_root(root)
        run_id = datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%S.%fZ') + '-' + uuid.uuid4().hex
        output = root / 'experiments/service' / run_id
        parent = open_directory(output.parent)
        try:
            os.mkdir(output.name, mode=0o700, dir_fd=parent)
        finally:
            os.close(parent)
        run_fd = open_directory(output)
        argv = [str(python), '-I', '-B', str(runner), '--root', str(root),
                '--bundle', str(selection.bundle_path),
                '--output', str(output), '--lock-fd', str(lock_fd), '--no-robot']
        if model_path is not None:
            argv[8:8] = ['--model-path', str(model_path)]
        record = {'schema': SCHEMA, 'run_id': run_id,
                  'created_at': datetime.datetime.now(datetime.timezone.utc).isoformat(),
                  'identity_path': str(output / 'launch.json'), 'output': str(output),
                  'selection': selection.as_record(), 'bundle': str(selection.bundle_path),
                  'bundle_id': selection.bundle_id, 'training_source': selection.training_source,
                  'construction_mode': construction_mode,
                  'python': str(python), 'argv': argv,
                  'torch_num_threads': torch_num_threads(environment),
                  'process': process_identity(os.getpid()), 'host': HOST, 'port': PORT,
                  'authorization': dict(AUTHORIZATION), 'state': 'launch_requested',
                  'model_loaded': False, 'interface_ready': False,
                  'recorded_inference_checked': False, 'strict_numerical_parity_passed': False,
                  'physical_control_ready': False}
        if model_path is not None:
            record['model_path'] = str(model_path)
        publish(run_fd, 'selection.json', selection.as_record())
        from md_wla_thor.wla.md_wla_revo2_compat import APPROVAL_ENVIRONMENT, SOURCE_APPROVAL_ENVIRONMENT
        overrides = {}
        if environment.get(APPROVAL_ENVIRONMENT):
            overrides['missing_revo2_episode_metadata_statistics_hash'] = (
                environment[APPROVAL_ENVIRONMENT])
        if environment.get(SOURCE_APPROVAL_ENVIRONMENT):
            # The approval is what made a dirty-source checkpoint selectable at all;
            # the receipt must not look like an ordinary clean-source launch.
            overrides['dirty_revo2_training_source_asset_identity'] = (
                environment[SOURCE_APPROVAL_ENVIRONMENT])
        if overrides:
            record['compatibility_overrides'] = overrides
        publish(run_fd, 'launch.json', record)
        publish(run_fd, 'state.json', record, replace=True)
        publish(service_fd, 'current-run.json', record, replace=True)
        print(json.dumps({'state': 'launch_requested', 'output': str(output),
                          'bundle_id': selection.bundle_id}), flush=True)
        # Same foreground PID and inherited lock, no detached child or shell.
        os.execve(str(python), argv, environment)
        raise RuntimeError('execve unexpectedly returned')
    except BaseException as exc:
        if run_fd is not None and 'record' in locals():
            record.update(state='failed', interface_ready=False, error=f'{type(exc).__name__}: {exc}')
            publish(run_fd, 'state.json', record, replace=True)
        raise
    finally:
        if run_fd is not None:
            os.close(run_fd)
        if lock_fd is not None:
            os.close(lock_fd)
        os.close(service_fd)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--bundle', type=Path, required=True)
    parser.add_argument('--model-path', type=Path,
                        help='Explicit external backbone for legacy bundles only; rejected by Revo2 v2')
    parser.add_argument('--python', type=Path, help='Existing runtime; default ROOT/.venv-md-wla-thor-bridge/bin/python (legacy name accepted)')
    args = parser.parse_args(argv)
    try:
        launch(args.root, args.bundle, args.model_path, args.python)
    except (ValueError, OSError, RuntimeError) as exc:
        parser.exit(1, 'Launcher refused: ' + str(exc) + '\n')


if __name__ == '__main__':
    main()
