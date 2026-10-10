#!/usr/bin/env python3
"""Explicit experiment-only owned loopback service acceptance, never robot control.

This is not the production `wla-deploy serve` capability. Full local experiment
inputs and strict numerical evidence are required, with declared provenance
limitations preserved. The worker is stopped after ready is recorded.
"""
import argparse
import json
import math
from pathlib import Path
import socket
import threading
import time
import uuid

from md_wla_deploy.adapters.brainco import inspect_bundle, server_argv, validate_receipt
from md_wla_deploy.io import atomic_json, read_json, sha256
from md_wla_deploy.process import serve, status, stop
from md_wla_deploy.protocol import recorded_smoke, recorded_warm_smoke

ROOT = Path(__file__).resolve().parents[1]
RUN = ROOT / 'experiments/job61877-d2-local-20261009-r1'


def verify_backbone():
    receipt = read_json(RUN / 'inputs/backbone.transfer.json')
    if receipt.get('all_files_match_pinned_hashes') is not True:
        raise ValueError('Passing pinned backbone transfer required')
    base = RUN / 'inputs/backbone'
    proof = read_json(RUN / 'inputs/backbone-upstream-attempt1/receipt.json')
    tree = base / '.cache/huggingface/trees/851bf6e806efd8d0a36b00ddf55e13ccb7b8cd0a.json'
    if (proof.get('passed') is not True or proof.get('repository') != 'Qwen/Qwen3.5-4B'
            or proof.get('revision') != '851bf6e806efd8d0a36b00ddf55e13ccb7b8cd0a'
            or proof.get('runtime_tree') != str(tree) or tree.is_symlink()
            or sha256(tree) != proof.get('runtime_tree_sha256')
            or proof.get('transfer_receipt_sha256') != sha256(RUN / 'inputs/backbone.transfer.json')
            or set(proof.get('files', {})) != set(receipt['files'])):
        raise ValueError('Authenticated upstream backbone proof changed or missing')
    for relative, record in receipt['files'].items():
        path = base / relative
        if path.is_symlink() or not path.is_file() or path.stat().st_size != record['bytes'] or sha256(path) != record['sha256']:
            raise ValueError(f'Backbone changed: {relative}')


def validate_local_evidence(protocol, selection, probe, report, trace, bundle_id, trace_sha256):
    """Check every captured anchor; aggregate pass flags are not sufficient."""
    def check(condition, reason):
        if not condition:
            raise ValueError(reason)

    check(protocol.get('schema') == 'wla.deploy.local_acceptance_protocol.v1', 'Unknown acceptance protocol')
    same = protocol.get('same_device', {})
    check(same.get('processor_tensors') == 'exact equality'
          and same.get('normalized_state') == {'atol': 1e-6, 'rtol': 0}
          and same.get('raw_and_decoded_action_groups') == {'max_abs': 0}
          and same.get('reference_checkpoint_required_status') == 'compared', 'Strict protocol changed')
    minimum = protocol.get('inputs', {}).get('minimum_anchors')
    check(type(minimum) is int and minimum >= 8, 'Invalid anchor minimum')
    check(selection.get('step') == 55000 and selection.get('weights') == 'raw'
          and selection.get('authorization', {}).get('no_robot') is True
          and selection.get('authorization', {}).get('actuation') is False, 'Selection/authorization mismatch')
    check(probe.get('passed') is True and probe.get('builder_import', {}).get('passed') is True
          and probe.get('fast_kernels', {}).get('ready') is True
          and bool(probe.get('installed_runtime_payload_hashes')), 'Complete runtime preflight required')
    check(trace.get('schema') == 'brainco.g1.trace.v1' and trace.get('bundle_id') == bundle_id
          and trace.get('training_source') == selection['training_source']
          and trace.get('input_parity_passed') is True, 'Trace identity/input mismatch')
    samples = trace.get('samples', [])
    rows = report.get('per_sample', [])
    check(type(samples) is list and len(samples) >= minimum and len(rows) == len(samples)
          and type(report.get('samples')) is int and report['samples'] == len(samples), 'Incomplete anchor coverage')
    check(report.get('schema') == 'brainco.g1.parity.v1' and report.get('bundle_id') == bundle_id
          and report.get('trace_sha256') == trace_sha256
          and report.get('same_device_parity_passed') is True
          and report.get('robot_command_sockets') == 0, 'Parity report identity/scope mismatch')
    reference = report.get('reference_checkpoint', {})
    source = reference.get('inference_source_verification', {})
    check(reference.get('status') == 'compared' and reference.get('training_source') == selection['training_source']
          and source.get('passed') is True and bool(source.get('files'))
          and all(row.get('passed') is True for row in source['files'])
          and set(source.get('builder_closures', {})) == {'cli/train.py', 'training/brainco_action.py'}
          and all(row.get('passed') is True for row in source['builder_closures'].values()), 'Source/DCP comparison incomplete')
    environment = report.get('environment', {})
    check(environment.get('torch') == probe.get('torch_version')
          and environment.get('cuda') == probe.get('torch_cuda')
          and environment.get('device') == probe.get('device_name'), 'Parity/probe environment mismatch')
    for index, (sample, row) in enumerate(zip(samples, rows)):
        metrics = sample.get('input_parity', {})
        maximum = metrics.get('max_abs')
        check(metrics.get('passed') is True and type(maximum) in (int, float)
              and math.isfinite(maximum) and 0 <= maximum <= 1e-6, f'Invalid state parity at anchor {index}')
        check(row.get('source_indices') == sample.get('source_indices') and row.get('passed') is True
              and row.get('processor_inputs_equal') is True and row.get('server_status') == 'ok',
              f'Anchor {index} failed or differs from captured source')
        for comparison in ('dcp_vs_bundle', 'dataset_call_vs_target_free', 'same_path_repeat', 'direct_vs_http'):
            groups = row.get(comparison, {})
            check(type(groups) is dict and set(groups) == {'motion', 'left', 'right'},
                  f'Missing action groups: anchor {index}, {comparison}')
            for group in groups.values():
                value = group.get('max_abs')
                check(type(value) in (int, float) and math.isfinite(value) and value == 0,
                      f'Nonzero/invalid action difference: anchor {index}, {comparison}')
    warm = report.get('warm_smoke', {})
    count = warm.get('successes')
    check(type(count) is int and count >= 20 and warm.get('attempts') == count
          and warm.get('failures') == 0 and warm.get('errors') == []
          and len(warm.get('latencies_ns', [])) == count, 'Incomplete comparator warm smoke')
    # The comparator checks only warm status; this does not replace the separate
    # >=20 full per-response validation performed before this service reaches ready.


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--parity', type=Path, required=True)
    p.add_argument('--probe', type=Path, required=True)
    p.add_argument('--request', type=Path, required=True)
    p.add_argument('--output', type=Path, required=True)
    a = p.parse_args()
    if a.output.exists():
        p.error('output must be new')
    protocol = read_json(RUN / 'acceptance_protocol.json')
    selection = read_json(RUN / 'inputs/selection.json')
    probe = read_json(a.probe)
    report = read_json(a.parity / 'report.json')
    info = inspect_bundle(RUN / 'bundle', scope='full')
    cp = info['manifest']
    if cp['training_source'] != selection['training_source']:
        p.error('Bundle training source differs from selection')
    trace = read_json(RUN / 'trace/trace.json')
    try:
        validate_local_evidence(protocol, selection, probe, report, trace, info['bundle_id'],
                                sha256(RUN / 'trace/trace.json'))
    except (ValueError, TypeError, KeyError) as exc:
        p.error(str(exc))
    for index, sample in enumerate(trace['samples']):
        relative = Path(sample['file'])
        if relative.is_absolute() or len(relative.parts) != 1:
            p.error('Unsafe captured sample path')
        path = RUN / 'trace' / relative
        if path.is_symlink() or sha256(path) != sample['sha256']:
            p.error('Captured sample changed')
        for name in (f'sample-{index:03d}.npz', f'processor-{index:03d}.npz'):
            if not (a.parity / name).is_file() or (a.parity / name).is_symlink():
                p.error('Missing persisted numerical evidence')
    if sha256(RUN / 'runtime-build/md_wla-0.1.0-py3-none-any.whl') != probe['runtime_wheel_sha256']:
        p.error('Runtime wheel changed')
    module_root = ROOT / '.venv-job61877-reference/lib/python3.11/site-packages'
    for relative, expected in probe['installed_runtime_payload_hashes'].items():
        if sha256(module_root / relative) != expected:
            p.error('Installed runtime changed')
    verify_backbone()
    with socket.socket() as candidate:
        candidate.bind(('127.0.0.1', 0))
        port = candidate.getsockname()[1]
    paths = {'python': str(ROOT / '.venv-job61877-reference/bin/python'),
             'bundle': str(RUN / 'bundle'), 'model_path': str(RUN / 'inputs/backbone')}
    site = {'device': 'cuda', 'port': port}
    snapshot = {'run_id': str(uuid.uuid4()), 'host': '127.0.0.1', 'port': port,
                'mode': 'recorded_shadow', 'authorization': {'no_robot': True, 'actuation': False},
                'checkpoint': {'bundle_id': info['bundle_id'], 'training_source': cp['training_source']},
                'runtime': {'dependencies': {'torch': probe['torch_version']}},
                'paths': paths, 'argv': server_argv(paths, site),
                'env': {'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8', 'PYTHONNOUSERSITE': '1',
                        'PYTHONUNBUFFERED': '1', 'HF_HUB_OFFLINE': '1', 'TRANSFORMERS_OFFLINE': '1',
                        'HF_HOME': str(RUN / 'hf-cache'), 'TRITON_CACHE_DIR': str(RUN / 'triton-cache'),
                        'TORCHINDUCTOR_CACHE_DIR': str(RUN / 'torchinductor-cache'),
                        'MD_WLA_REQUIRE_QWEN35_FAST_KERNELS': '1', 'CUDA_VISIBLE_DEVICES': '0'}}
    a.output.mkdir(parents=True)
    atomic_json(a.output / 'acceptance-inputs.json', {
        'scope': 'local_experiment_no_robot_only', 'formal': False,
        'production_unified_serve_implemented': False, 'thor_validated': False,
        'source_provenance_limits': ['checkpoint_publisher', 'backbone_signed_publisher_attestation', 'external_refs', 'complete_training_environment'],
        'backbone_upstream_proof_sha256': sha256(RUN / 'inputs/backbone-upstream-attempt1/receipt.json'),
        'selection_sha256': sha256(RUN / 'inputs/selection.json'),
        'protocol_sha256': sha256(RUN / 'acceptance_protocol.json'),
        'parity_report_sha256': sha256(a.parity / 'report.json'),
        'probe_sha256': sha256(a.probe), 'request_sha256': sha256(a.request),
        'bundle_id': info['bundle_id']}, exclusive=True)
    start = time.monotonic()
    control_result = []
    done = threading.Event()

    def control():
        deadline = time.monotonic() + 1800
        try:
            while not done.wait(0.1):
                current = status(a.output)
                if current.get('ready'):
                    atomic_json(a.output / 'ready-observed.json',
                                {'state': current, 'startup_and_smoke_seconds': time.monotonic()-start}, exclusive=True)
                    control_result.append(stop(a.output, timeout=10))
                    return
                if current.get('state') == 'failed':
                    return
                if time.monotonic() >= deadline:
                    control_result.append({'error': 'acceptance_timeout'})
                    stop(a.output, timeout=10)
                    return
        except BaseException as exc:
            control_result.append({'error': f'{type(exc).__name__}: {exc}'})
            try:
                stop(a.output, timeout=10)
            except BaseException:
                pass

    smoke_one = recorded_smoke(a.request)

    def smoke(snap, attempt):
        atomic_json(attempt / 'cold-ready.json',
                    {'model_receipt_ready_seconds': time.monotonic() - start,
                     'scope': 'worker_start_to_validated_receipt_before_inference'}, exclusive=True)
        smoke_one(snap, attempt)
        recorded_warm_smoke(a.request, snap, attempt / 'warm-responses', requests=20)
        return {'passed': True}

    controller = threading.Thread(target=control, daemon=True)
    controller.start()
    outcome = {'passed': False, 'bundle_id': info['bundle_id'], 'robot_control': False, 'thor_validated': False}
    try:
        terminal = serve(a.output, snapshot, timeout=1700, validate_receipt=validate_receipt, smoke=smoke)
        outcome['terminal'] = terminal
    except BaseException as exc:
        outcome['error'] = f'{type(exc).__name__}: {exc}'
        raise
    finally:
        done.set()
        controller.join(timeout=15)
        final_state = status(a.output)
        outcome['passed'] = (not controller.is_alive() and 'error' not in outcome
                             and (a.output / 'ready-observed.json').is_file()
                             and outcome.get('terminal', {}).get('state') == 'stopped'
                             and final_state.get('state') == 'stopped'
                             and final_state.get('process_alive') is False
                             and len(control_result) == 1 and 'error' not in control_result[0])
        outcome.update(elapsed_seconds=time.monotonic()-start, controller=control_result,
                       final_state=final_state)
        atomic_json(a.output / 'acceptance-result.json', outcome, exclusive=True)
        print(json.dumps(outcome), flush=True)
    return 0 if outcome['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
