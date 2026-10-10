"""Experiment gates with synthetic reports only; no model, network or CUDA."""
import copy
import importlib.util
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / 'scripts/accept_job61877_local_service.py'
spec = importlib.util.spec_from_file_location('job61877_local_acceptance', SCRIPT)
acceptance = importlib.util.module_from_spec(spec)
spec.loader.exec_module(acceptance)


def evidence():
    source = '1' * 40
    protocol = {'schema': 'wla.deploy.local_acceptance_protocol.v1', 'inputs': {'minimum_anchors': 8},
                'same_device': {'processor_tensors': 'exact equality',
                                'normalized_state': {'atol': 1e-6, 'rtol': 0},
                                'raw_and_decoded_action_groups': {'max_abs': 0},
                                'reference_checkpoint_required_status': 'compared'}}
    selection = {'step': 55000, 'weights': 'raw', 'training_source': source,
                 'authorization': {'no_robot': True, 'actuation': False}}
    probe = {'passed': True, 'builder_import': {'passed': True}, 'fast_kernels': {'ready': True},
             'installed_runtime_payload_hashes': {'md_wla/example.py': '2' * 64},
             'torch_version': 'test-torch', 'torch_cuda': 'test-cuda', 'device_name': 'test-device'}
    trace = {'schema': 'brainco.g1.trace.v1', 'bundle_id': '3' * 64, 'training_source': source,
             'input_parity_passed': True,
             'samples': [{'source_indices': {'frame_index': index},
                          'input_parity': {'passed': True, 'max_abs': 0}} for index in range(8)]}
    groups = {name: {'max_abs': 0} for name in ('motion', 'left', 'right')}
    rows = [{'source_indices': {'frame_index': index}, 'passed': True,
             'processor_inputs_equal': True, 'server_status': 'ok',
             **{name: copy.deepcopy(groups) for name in ('dcp_vs_bundle', 'dataset_call_vs_target_free',
                                                       'same_path_repeat', 'direct_vs_http')}} for index in range(8)]
    report = {'schema': 'brainco.g1.parity.v1', 'bundle_id': '3' * 64, 'trace_sha256': '4' * 64,
              'samples': 8, 'per_sample': rows, 'same_device_parity_passed': True, 'robot_command_sockets': 0,
              'reference_checkpoint': {'status': 'compared', 'training_source': source,
                                       'inference_source_verification': {'passed': True, 'files': [{'passed': True}],
                                           'builder_closures': {'cli/train.py': {'passed': True},
                                                                'training/brainco_action.py': {'passed': True}}}},
              'environment': {'torch': 'test-torch', 'cuda': 'test-cuda', 'device': 'test-device'},
              'warm_smoke': {'attempts': 20, 'successes': 20, 'failures': 0, 'errors': [],
                             'latencies_ns': [{} for _ in range(20)]}}
    return protocol, selection, probe, report, trace, '3' * 64, '4' * 64


def test_complete_synthetic_evidence_is_accepted():
    acceptance.validate_local_evidence(*evidence())


@pytest.mark.parametrize('part,path,value', [
    (0, ('schema',), 'unknown'),
    (0, ('inputs', 'minimum_anchors'), 0),
    (0, ('same_device', 'raw_and_decoded_action_groups', 'max_abs'), 1e-3),
    (0, ('same_device', 'normalized_state', 'atol'), 1e-3),
    (1, ('step',), 60000),
    (1, ('weights',), 'ema'),
    (1, ('authorization', 'actuation'), True),
    (2, ('builder_import', 'passed'), False),
    (2, ('installed_runtime_payload_hashes',), {}),
    (3, ('schema',), 'unknown'),
    (3, ('samples',), 9),
    (3, ('samples',), True),
    (3, ('bundle_id',), '5' * 64),
    (3, ('trace_sha256',), '5' * 64),
    (3, ('robot_command_sockets',), 1),
    (3, ('reference_checkpoint', 'status'), 'not_requested'),
    (3, ('reference_checkpoint', 'inference_source_verification', 'files'), []),
    (3, ('reference_checkpoint', 'inference_source_verification', 'builder_closures'), {}),
    (3, ('environment', 'device'), 'different-device'),
    (3, ('per_sample',), []),
    (3, ('warm_smoke', 'latencies_ns'), []),
    (3, ('warm_smoke', 'errors'), [{'reason': 'failure'}]),
    (4, ('input_parity_passed',), False),
    (4, ('training_source',), '5' * 40),
])
def test_inconsistent_or_weakened_gate_rejected(part, path, value):
    args = evidence()
    target = args[part]
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    with pytest.raises(ValueError):
        acceptance.validate_local_evidence(*args)


@pytest.mark.parametrize('comparison', ['dcp_vs_bundle', 'dataset_call_vs_target_free', 'same_path_repeat', 'direct_vs_http'])
@pytest.mark.parametrize('mutation', ['empty', 'missing_group', 'nonzero', 'nan', 'bool'])
def test_aggregate_true_cannot_hide_failed_action_group(comparison, mutation):
    args = evidence()
    groups = args[3]['per_sample'][7][comparison]
    if mutation == 'empty':
        groups.clear()
    elif mutation == 'missing_group':
        del groups['left']
    else:
        groups['left']['max_abs'] = {'nonzero': 1e-8, 'nan': float('nan'), 'bool': False}[mutation]
    with pytest.raises(ValueError):
        acceptance.validate_local_evidence(*args)


def test_anchor_source_and_state_must_match_capture():
    args = evidence()
    args[3]['per_sample'][7]['source_indices']['frame_index'] = 100
    with pytest.raises(ValueError):
        acceptance.validate_local_evidence(*args)
    args = evidence()
    args[4]['samples'][7]['input_parity']['max_abs'] = 2e-6
    with pytest.raises(ValueError):
        acceptance.validate_local_evidence(*args)
