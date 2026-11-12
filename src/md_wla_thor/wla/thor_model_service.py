#!/usr/bin/env python3
"""Thin foreground owner for the installed md_wla serving loader and HTTP server.

Internal launcher entry: explicit bundle/backbone, loopback:18077, no robot. The
training contract (BrainCo psi/sonic10 or Revo2 native) is selected from the bundle
manifest through md_wla.deploy.serving, so this owner hardcodes neither.
No imports from the removed md_wla_deploy package and no source-tree recovery.
Model loading/interface readiness and recorded inference are separate facts.
"""
import argparse
import json
import os
from pathlib import Path
import signal
import sys
import threading

sys.path.append(str(Path(__file__).resolve().parent))
from md_wla_thor.wla.wla_model_selection import load_selection
from md_wla_thor.launch_thor_model_service import (
    AUTHORIZATION, HOST, PORT, SCHEMA, construction_for, architecture_environment,
    check_port_available, open_directory, process_identity, publish, read_regular,
    torch_num_threads,
)


class PendingPolicy:
    """Bind the real HTTP listener before loading; never serve until assigned."""
    target = None

    def receipt(self):
        if self.target is None:
            raise RuntimeError('Model has not loaded')
        return self.target.receipt()

    def handle(self, request):
        if self.target is None:
            raise RuntimeError('Model has not loaded')
        return self.target.handle(request)


def load_runtime(bundle_dir):
    import torch
    torch.set_num_threads(torch_num_threads(os.environ))
    from md_wla_thor.wla.md_wla_revo2_compat import (
        enable_dirty_revo2_source, enable_legacy_revo2_normalization,
    )
    enable_dirty_revo2_source()
    enable_legacy_revo2_normalization()
    # Bundle environment is applied BEFORE these model imports. The installed
    # loader rehashes the complete bundle, strictly loads raw model weights,
    # builds checkpoint-owned config/processor, and uses BF16/no-autocast.
    # The contract is read from the bundle manifest, never assumed.
    from md_wla.deploy.serving import make_http_server, serving_contract
    from md_wla_thor.wla.md_wla_canonical_diagnostics import diagnostics_enabled, diagnostic_policy_class

    serving = serving_contract(bundle_dir)
    policy_type = serving.policy_server_class
    if serving.name == 'revo2':
        from md_wla_thor.wla.md_wla_revo2_prompt import (
            prompt_header_for_bundle, training_prompt_policy_class,
        )
        # The header belongs to the checkpoint's codec: the native recipe uses the
        # installed collator, the tail-hands recipe its own declared header.
        policy_type = training_prompt_policy_class(
            policy_type, header=prompt_header_for_bundle(bundle_dir))
    if diagnostics_enabled(os.environ):
        policy_type = diagnostic_policy_class(
            policy_type, action_masks=serving.contract_module.action_masks)

    def server_factory(policy, host, port):
        return make_http_server(policy, serving, host=host, port=port)

    return serving.model_loader, policy_type, server_factory


def require_runtime(record):
    if (not sys.flags.isolated or not sys.dont_write_bytecode
            or os.path.abspath(sys.executable) != record['python']):
        raise ValueError('Use the selected interpreter with -I -B through the launcher')


def validate_launch(root, output, bundle, construction_mode, model_path, lock_fd):
    if not output.is_absolute() or output.parent != root / 'experiments/service':
        raise ValueError('Run output must be directly under ROOT/experiments/service')
    # No-follow reads also reject symlink ancestors.
    record = json.loads(read_regular(output / 'launch.json'))
    pointer = json.loads(read_regular(root / 'service/current-run.json'))
    if (record != pointer or record.get('schema') != SCHEMA
            or record.get('output') != str(output) or record.get('run_id') != output.name
            or record.get('host') != HOST or type(record.get('port')) is not int
            or record['port'] != PORT or record.get('authorization') != AUTHORIZATION
            or any(record['authorization'].get(k) is not v for k, v in AUTHORIZATION.items())
            or record.get('bundle') != str(bundle)
            or record.get('construction_mode') != construction_mode
            or (record.get('model_path') if model_path is not None else 'model_path' in record)
               != (str(model_path) if model_path is not None else False)
            or record.get('process') != process_identity(os.getpid())):
        raise ValueError('Launch record does not match this owned process or selection')
    info = os.fstat(lock_fd)
    path_info = os.stat(root / 'service/launcher.lock', follow_symlinks=False)
    if (info.st_ino, info.st_dev) != (path_info.st_ino, path_info.st_dev):
        raise ValueError('Missing inherited service lock')
    # Prove a separately opened descriptor cannot acquire our lifetime lock.
    import fcntl
    fd = os.open(root / 'service/launcher.lock', os.O_RDWR | os.O_NOFOLLOW)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            pass
        else:
            raise ValueError('Inherited descriptor does not own the service lock')
    finally:
        os.close(fd)
    require_runtime(record)
    return record


def install_signals(stop):
    previous = {sig: signal.getsignal(sig) for sig in (signal.SIGTERM, signal.SIGINT)}
    for sig in previous:
        signal.signal(sig, lambda _sig, _frame: stop.set())
    return previous


def run(root, bundle, model_path, output, lock_fd, *, runtime_loader=None):
    root, output = Path(root).absolute(), Path(output).absolute()
    selection = load_selection(bundle)
    construction_mode, model_path = construction_for(selection, model_path)
    state = validate_launch(root, output, selection.bundle_path, construction_mode, model_path, lock_fd)
    # Only the launcher-to-owner exec needs inheritance. Runtime/compiler
    # children must never extend this service's lifetime lock accidentally.
    os.set_inheritable(lock_fd, False)
    if (state.get('bundle_id') != selection.bundle_id
            or state.get('training_source') != selection.training_source
            or state.get('selection') != selection.as_record()):
        raise ValueError('Selection changed since launch')
    directory_fd = open_directory(output)
    stop = threading.Event()
    previous = install_signals(stop)
    server = None
    worker = None
    errors = []

    def update(**fields):
        state.update(fields)
        publish(directory_fd, 'state.json', state, replace=True)
        print(json.dumps({'state': state['state'], 'output': str(output),
                          'bundle_id': selection.bundle_id}), flush=True)

    try:
        update(state='loading', model_loaded=False, interface_ready=False,
               stop_requested=False, recorded_inference_checked=False)
        environment = architecture_environment(selection, os.environ)
        os.environ.update(environment)
        check_port_available()
        loader, policy_type, server_factory = (runtime_loader or load_runtime)(selection.bundle_path)
        if runtime_loader is None:
            import torch
            state['torch_num_threads'] = torch.get_num_threads()
        if stop.is_set():
            update(state='stopped', stop_requested=True)
            return 0
        pending = PendingPolicy()
        # The real final bind happens BEFORE expensive model loading. Failure
        # never kills the listener that won a check/bind race.
        server = server_factory(pending, HOST, PORT)
        if stop.is_set():
            update(state='stopped', stop_requested=True)
            return 0
        load_arguments = {'device': 'cuda'}
        if model_path is not None:
            load_arguments['model_path'] = model_path
        loaded = loader(selection.bundle_path, **load_arguments)
        # Match both loaded contract identity and the unchanged on-disk manifest
        # against the immutable selected manifest; identity is not inferred from
        # the requested directory name or from an old receipt.
        if (loaded.contract.bundle_id != selection.bundle_id
                or loaded.contract.training_source != selection.training_source
                or load_selection(selection.bundle_path).manifest != selection.manifest):
            raise ValueError('Loaded model contract or manifest differs from selection')
        policy = policy_type(loaded)
        receipt = policy.receipt()
        selection.validate_receipt(receipt)
        pending.target = policy
        if stop.is_set():
            update(state='stopped', model_loaded=True, receipt=receipt, stop_requested=True)
            return 0

        def serve():
            try:
                server.serve_forever(poll_interval=0.2)
            except BaseException as exc:
                errors.append(f'{type(exc).__name__}: {exc}')
            finally:
                stop.set()

        worker = threading.Thread(target=serve, name='model-http', daemon=True)
        worker.start()
        update(state='model_loaded', model_loaded=True, interface_ready=True,
               receipt=receipt, integrity_verification='installed_load_model_full_bundle',
               recorded_inference_checked=False, strict_numerical_parity_passed=False,
               physical_control_ready=False)
        stop.wait()
        update(state='stopping', interface_ready=False, stop_requested=True)
        # shutdown runs in the owning main thread, never the serve_forever
        # thread. Graceful completion waits for any in-flight inference.
        if worker.is_alive():
            server.shutdown()
        worker.join()
        if errors:
            raise RuntimeError('; '.join(errors))
        update(state='stopped', interface_ready=False, stop_requested=True)
        return 0
    except BaseException as exc:
        update(state='failed', interface_ready=False, stop_requested=stop.is_set(),
               error=f'{type(exc).__name__}: {exc}')
        return 1
    finally:
        if server is not None:
            if worker is not None and worker.is_alive():
                server.shutdown()
                worker.join()
            server.server_close()
        for sig, handler in previous.items():
            signal.signal(sig, handler)
        os.close(directory_fd)
        # The inherited descriptor belongs to this foreground owner only.
        os.close(lock_fd)


class Tee:
    def __init__(self, console, log):
        self.console, self.log = console, log

    def write(self, text):
        self.log.write(text)
        self.log.flush()
        return self.console.write(text)

    def flush(self):
        self.log.flush()
        self.console.flush()

    def __getattr__(self, name):
        return getattr(self.console, name)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('root', 'bundle', 'output'):
        parser.add_argument('--' + name, type=Path, required=True)
    parser.add_argument('--model-path', type=Path,
                        help='Explicit external backbone for legacy bundles only')
    parser.add_argument('--lock-fd', type=int, required=True)
    parser.add_argument('--no-robot', action='store_true', required=True)
    args = parser.parse_args(argv)
    if args.output.absolute().parent != args.root.absolute() / 'experiments/service':
        parser.error('--output must be directly under ROOT/experiments/service')
    # Logging is inside the exclusively created run, never a historical path.
    import contextlib
    directory_fd = open_directory(args.output)
    try:
        log_fd = os.open('service.log', os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                         0o600, dir_fd=directory_fd)
    finally:
        os.close(directory_fd)
    with os.fdopen(log_fd, 'w', buffering=1) as log:
        with contextlib.redirect_stdout(Tee(sys.stdout, log)), contextlib.redirect_stderr(Tee(sys.stderr, log)):
            try:
                return run(args.root, args.bundle, args.model_path, args.output, args.lock_fd)
            except (ValueError, OSError, RuntimeError) as exc:
                print('Service refused: ' + str(exc), file=sys.stderr, flush=True)
                return 1


if __name__ == '__main__':
    raise SystemExit(main())
