#!/usr/bin/env python3
"""Recheck saved HTTP evidence and publish an exclusive local engineering result.

No model import, CUDA, network, robot operation, or production serve enablement.
Large DCP/bundle/backbone payloads are covered by earlier explicit receipts;
this index hashes the saved test/source/environment/numerical/HTTP evidence.
"""
import argparse
import copy
import datetime
import json
import math
from pathlib import Path

from md_wla_deploy.io import atomic_json, read_json, sha256
from md_wla_deploy.process import status
from md_wla_deploy.protocol import validate_inference_response

ROOT = Path(__file__).resolve().parents[1]
RUN = ROOT / 'experiments/job61877-d2-local-20261009-r1'


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--service', type=Path, required=True)
    p.add_argument('--parity', type=Path, required=True)
    a = p.parse_args()
    service = a.service.resolve()
    parity = a.parity.resolve()
    outcome = read_json(service / 'acceptance-result.json')
    current = status(service)
    if not (outcome.get('passed') is True and current.get('state') == 'stopped'
            and current.get('process_alive') is False and outcome.get('robot_control') is False):
        p.error('Successful completed owned service acceptance required')
    attempt = Path(current['attempt_dir'])
    if not attempt.is_relative_to(service):
        p.error('Service attempt escapes run')
    snap = read_json(attempt / 'snapshot.json')
    original = read_json(RUN / 'replay-request.json')
    warm = read_json(attempt / 'warm-responses/report.json')
    protocol = read_json(attempt / 'protocol-smoke.json')
    report = read_json(parity / 'report.json')
    if not (warm.get('passed') is True and warm.get('completed_requests') == warm.get('request_count')
            and warm['request_count'] >= 20 and len(warm.get('responses', [])) == warm['request_count']
            and warm.get('input_sha256') == sha256(RUN / 'replay-request.json')
            and report.get('same_device_parity_passed') is True
            and report.get('reference_checkpoint', {}).get('status') == 'compared'
            and report.get('bundle_id') == outcome['bundle_id'] == snap['checkpoint']['bundle_id']
            and protocol.get('passed') is True and len(protocol.get('results', [])) == 6
            and all(row.get('passed') is True for row in protocol['results'])):
        p.error('Incomplete/changed acceptance evidence')
    sessions, requests, elapsed = set(), set(), []
    for index, row in enumerate(warm['responses']):
        response_path = attempt / 'warm-responses' / f'response-{index:03d}.json'
        if (row.get('index') != index or row.get('passed') is not True
                or sha256(response_path) != row.get('response_sha256')):
            p.error('Saved warm response changed')
        if row['session_id'] in sessions or row['request_id'] in requests:
            p.error('Repeated warm session/request identity')
        sessions.add(row['session_id'])
        requests.add(row['request_id'])
        packet = copy.deepcopy(original)
        packet.update(session_id=row['session_id'], request_id=row['request_id'], seq=0, reset=True)
        validate_inference_response(snap, packet, read_json(response_path))
        if type(row['elapsed_ns']) is not int or row['elapsed_ns'] < 0:
            p.error('Invalid HTTP elapsed time')
        elapsed.append(row['elapsed_ns'])
    ordered = sorted(elapsed)
    percentiles = {f'p{q}': ordered[math.ceil(len(ordered) * q / 100) - 1] for q in (50, 95, 99)}
    if percentiles != warm['latency_ns']:
        p.error('Saved HTTP percentile summary changed')
    evidence = [RUN / name for name in (
        'inputs/selection.json', 'acceptance_protocol.json', 'inference_contract.json',
        'inputs/source_verification.json', 'inputs/checkpoint_inventory-attempt2.json',
        'inputs/dcp/step-55000.transfer.json', 'inputs/backbone.transfer.json',
        'inputs/backbone-upstream-attempt1/receipt.json', 'inputs/backbone-upstream-attempt1/upstream-response.json',
        'public-dependencies/scipy-attempt13/fetch-receipt.json', 'runtime-probe-attempt6.json',
        'bundle-inspection.json', 'orchestrator-installation-r4.json', 'cpu-tests-r8.xml', 'replay-request.json')]
    evidence.extend(p for p in (RUN / 'trace').rglob('*') if p.is_file())
    evidence.extend(p for p in parity.rglob('*') if p.is_file())
    evidence.extend(p for p in service.rglob('*') if p.is_file() and not p.name.endswith('.lock'))
    index = {'schema': 'wla.deploy.local_evidence_index.v1', 'files': {
        str(path.relative_to(RUN)): {'bytes': path.stat().st_size, 'sha256': sha256(path)} for path in evidence},
        'scope': 'evidence_files_only; large_payload_verification_is_in_prior_receipts'}
    atomic_json(RUN / 'evidence-index.json', index, exclusive=True)
    result = {
        'schema': 'wla.deploy.local_validation_summary.v1', 'passed': True,
        'scope': 'fixed_checkpoint_local_recorded_no_robot_engineering_chain',
        'recorded_at': datetime.datetime.now(datetime.timezone.utc).isoformat(),
        'job': 61877, 'step': 55000, 'weights': 'raw', 'bundle_id': outcome['bundle_id'],
        'training_source': snap['checkpoint']['training_source'], 'anchors': report['samples'],
        'reference_checkpoint_status': report['reference_checkpoint']['status'],
        'same_device_strict_parity': True, 'independently_revalidated_warm_responses': len(ordered),
        'warm_session_policy': warm['session_policy'], 'latency_ns': percentiles,
        'percentile_method': 'nearest_rank', 'cold_receipt_seconds': read_json(attempt / 'cold-ready.json')['model_receipt_ready_seconds'],
        'comparison_peak_host_rss_bytes': report['peak_rss_bytes'],
        'comparison_peak_cuda_allocated_bytes': report['peak_cuda_allocated_bytes'],
        'service_state': current['state'], 'owned_process_alive': current['process_alive'],
        'protocol_negative_cases': [r['case'] for r in protocol['results'] if r['case'] != 'complete_infer'],
        'robot_control': False, 'thor_validated': False, 'formal_D2_complete': False,
        'production_unified_serve_implemented': False, 'task_efficacy_evaluated': False,
        'evidence_index_sha256': sha256(RUN / 'evidence-index.json'),
        'remaining': ['Thor_aarch64_environment_and_cross_device_acceptance', 'agreed_Thor_latency_budget',
                      'production_registry_profile_source_lock_and_unified_entry', 'original_training_environment_independent_reference',
                      'checkpoint_publisher_authentication', 'real_multi_checkpoint_switch_and_rollback'],
        'restrictions': 'No Thor connection or physical control authorized; local metrics are not Thor metrics'}
    atomic_json(RUN / 'local-validation-result.json', result, exclusive=True)
    print(json.dumps(result), flush=True)


if __name__ == '__main__':
    main()
