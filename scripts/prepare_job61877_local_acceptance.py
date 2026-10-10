#!/usr/bin/env python3
"""Write fixed local selection and pre-result acceptance gates, using stdlib only."""
import datetime
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUN = ROOT / 'experiments/job61877-d2-local-20261009-r1'
SOURCE = '95cfdf86194a148684fb8971d4c12a112b26c655'


def read(path):
    return json.loads(path.read_text())


def write(path, value):
    with path.open('x') as handle:
        json.dump(value, handle, indent=2, sort_keys=True)
        handle.write('\n')


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    inputs = RUN / 'inputs'
    inventory = inputs / 'checkpoint_inventory-attempt2.json'
    transfer = inputs / 'dcp/step-55000.transfer.json'
    assert read(inventory)['passed'] is True
    assert read(transfer)['all_files_match_pinned_hashes'] is True
    cp = inputs / 'dcp/step-55000'
    assert read(cp / 'checkpoint.json')['metadata']['global_step'] == 55000
    provenance = read(inputs / 'source_verification.json')
    assert provenance['commit'] == SOURCE and provenance['authenticated_source_provenance_verified'] is True
    now = datetime.datetime.now(datetime.timezone.utc).isoformat()
    write(inputs / 'selection.json', {
        'schema': 'wla.deploy.checkpoint_selection.v1', 'recorded_at': now,
        'job_id': 61877, 'task_id': 73099, 'owner': 'allen.he', 'step': 55000,
        'weights': 'raw', 'training_source': SOURCE,
        'selection_observed_at': '2026-10-09T09:58:45.559318Z',
        'selection_policy': 'latest_published_candidate_at_fixed_original_observation; never_follow_new_steps',
        'later_copied_run_manifest_latest_step': read(inputs / 'copied/inputs/run_manifest.json')['latest_step'],
        'later_steps_not_selected': True,
        'local_checkpoint': str(cp), 'inventory': str(inventory),
        'inventory_sha256': digest(inventory), 'local_transfer_receipt': str(transfer),
        'local_transfer_receipt_sha256': digest(transfer),
        'metadata_sha256': digest(cp / '.metadata'),
        'checkpoint_manifest_sha256': digest(cp / 'checkpoint.json'),
        'checkpoint_publisher_independently_authenticated': False,
        'final_deployment_device': 'Thor', 'current_execution_device': 'local_cuda',
        'authorization': {'local_export_and_cuda_inference': True, 'loopback_http': True,
                          'no_robot': True, 'actuation': False, 'thor_connection': False,
                          'cluster_gpu_job_submission': False}})
    write(RUN / 'acceptance_protocol.json', {
        'schema': 'wla.deploy.local_acceptance_protocol.v1', 'fixed_at': now,
        'scope': 'local engineering smoke; neither Thor acceptance nor task benchmark',
        'same_device': {'processor_tensors': 'exact equality',
                        'normalized_state': {'rtol': 0, 'atol': 1e-6},
                        'raw_and_decoded_action_groups': {'max_abs': 0},
                        'comparisons': ['DCP_to_bundle', 'dataset_to_target_free', 'repeat', 'direct_to_HTTP'],
                        'reference_checkpoint_required_status': 'compared'},
        'inputs': {'split': 'holdout', 'seed': 20261001, 'minimum_anchors': 8,
                   'selection': 'first eligible anchor and midpoint in first holdout episode per task12,13,14,15',
                   'noise': 'fixed FP32; preserve capture-generated values'},
        'warm_http': {'minimum_requests': 20, 'validate_every_response': True,
                      'required': ['status=ok', 'bundle_id', 'receipt identity', 'session and reset',
                                   'plan/sequence', 'anchor/history/expiry', 'finite shapes', 'timing']},
        'cross_device': {'thor_status': 'pending', 'tolerances': None,
                         'rule': 'agree and freeze before Thor predictions; never relax same-device gates'},
        'latency': {'report': ['cold_start', 'p50', 'p95', 'p99', 'memory'],
                    'control_cycle_budget': None, 'control_cycle_acceptance_claimed': False},
        'never_bypass': ['fast_kernel_preflight', 'strict_weight_loading', 'training_source_check',
                         'original_checkpoint_comparison', 'processor_equality']})
    write(RUN / 'inference_contract.json', {
        'schema': 'wla.deploy.inference_contract.v1', 'recorded_at': now,
        'checkpoint_step': 55000, 'training_source': SOURCE, 'weights': 'raw',
        'mode': 'brainco-action', 'belief': 'baseline',
        'backbone': {'model': 'Qwen/Qwen3.5-4B', 'revision': '851bf6e806efd8d0a36b00ddf55e13ccb7b8cd0a',
                     'independent_upstream_provenance_verified': False},
        'action_architecture': 'n17-v2-pi05-16', 'prompt_format': 'task-v1',
        'prompt_evidence': 'checkpoint config omits field; authenticated cli/train.py default task-v1',
        'thinking': 'preserve authenticated video preparation default True',
        'task_text': 'pinned split manifest text, whitespace normalized, terminal punctuation added',
        'history': {'frames': 4, 'seconds': [-1.5, -1, -0.5, 0], 'order': 'oldest-first',
                    'selection': 'nearest observed timestamps at/before anchor; ties lower row index',
                    'rgb_state_synchronized': True, 'reject_incomplete': True},
        'rgb_max_long_edge': 640, 'raw_state_shape': [4, 43], 'normalized_state_shape': [4, 64],
        'action_codec': 'brainco-psi-sonic10-action128-v1', 'action_width': 128,
        'action_valid_steps': 30, 'action_padded_steps': 50, 'native_action_hz': 30,
        'valid_slots': [[0, 64], [65, 71], [72, 78]],
        'precision': {'parameters': 'BF16', 'raw_state': 'FP32', 'fixed_noise': 'FP32',
                      'reductions': 'FP32', 'outer_autocast': False},
        'sampler': {'method': 'Euler', 'steps': 4},
        'architecture_environment': read(inputs / 'copied/inputs/run_manifest.json')['architecture_environment'],
        'complete_training_behavior_environment_verified': False,
        'extra_environment_limit': 'five architecture flags recorded; additional diagnostic overrides not fully archived',
        'source_external_refs_verified': False,
        'inference_acceptance_status': 'pending'})
    base = str(inputs / 'replay-data')
    dataset = base + '/hf-e78fb93cc28912a3031a10b8656d32d7f0a2b867/datasets'
    # Schema name is preserved from the authenticated parser; physical paths are local.
    profile = {
        'schema_version': 'brainco-sonic10-h100-v1',
        'source_roots': {'train': dataset + '/unifolm_sonic_lerobot_train',
                         'original_val': dataset + '/unifolm_sonic_lerobot_val'},
        'manifest_path': base + '/derived/brainco-sonic10-v1/brainco-sonic10-v1-manifest.json',
        'normalization_path': base + '/derived/brainco-sonic10-v1/brainco-sonic10-v1-normalization.json',
        'model_path': str(inputs / 'backbone'), 'run_root': str(RUN),
        'decoder_path': str(inputs / 'NOT_INSTALLED_decoder.onnx'),
        'initial_checkpoint': str(cp)}
    write(RUN / 'local-data-profile.json', profile)
    print(json.dumps({'selection': str(inputs / 'selection.json'), 'protocol': str(RUN / 'acceptance_protocol.json')}))


if __name__ == '__main__':
    main()
