"""Read-only predictor interception, including realistic predict/decode failures."""
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest


SCRIPT = Path(__file__).resolve().parents[2] / 'scripts' / 'md_wla_canonical_diagnostics.py'
SPEC = importlib.util.spec_from_file_location('md_wla_canonical_diagnostics', SCRIPT)
diagnostics = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(diagnostics)


def action_masks():
    dimensions = np.zeros((50, 128), dtype=bool)
    dimensions[:30, :64] = True
    dimensions[:30, 65:71] = True
    dimensions[:30, 72:78] = True
    times = np.arange(50) < 30
    return dimensions, times


def predict_action(model, observation, *, contract, fixed_noise, timing):
    model.calls += 1
    assert observation is model.observation
    assert contract is model.contract
    assert fixed_noise is model.noise
    timing['model_ns'] = 7
    if model.failure is not None:
        raise model.failure
    return model.raw


def decode_action(raw):
    if raw.shape != (50, 128) or not np.isfinite(raw).all():
        raise ValueError('invalid Action128')
    # Revo2 source order and fixed hand scaling; body slots are never decoded.
    return {
        'motion': raw[:30, :64].copy().tolist(),
        'left_radians': np.clip((raw[:30, 65:71] + 1) / 2, 0, 1).tolist(),
        'right_radians': np.clip((raw[:30, 72:78] + 1) / 2, 0, 1).tolist(),
    }


class ServingPolicy:
    """Match the installed policy's predictor constructor and handle/decode order."""
    def __init__(self, loaded, *, predictor=predict_action):
        self.loaded = loaded
        self.predictor = predictor
        self.seen_requests = set()

    def receipt(self):
        return {'bundle_id': 'selected-bundle', 'robot_command_sockets': 0}

    def handle(self, request):
        try:
            if request['request_id'] in self.seen_requests:
                raise ValueError('duplicate request')
            if request.get('warming_up'):
                return {'status': 'warming_up', 'reason': 'history not ready'}
            timing = {}
            raw = self.predictor(
                self.loaded, self.loaded.observation, contract=self.loaded.contract,
                fixed_noise=self.loaded.noise, timing=timing)
            assert raw is self.loaded.raw
            plan = decode_action(raw)
            self.seen_requests.add(request['request_id'])
            return {'status': 'ok', **plan, 'receipt': self.receipt(), 'timing_ns': timing}
        except (ValueError, KeyError) as error:
            return {'status': 'rejected', 'reason': str(error)}
        except RuntimeError as error:
            return {'status': 'inference_error', 'reason': str(error)}


def make_loaded():
    return SimpleNamespace(
        raw=np.linspace(-3, 4, 50 * 128, dtype=np.float32).reshape(50, 128),
        calls=0, failure=None, observation=object(), contract=object(), noise=object())


def make_policy(loaded, *, masks=action_masks, policy_type=ServingPolicy):
    return diagnostics.diagnostic_policy_class(policy_type, action_masks=masks)(loaded)


def test_explicit_opt_in_and_invalid_setting():
    assert diagnostics.diagnostics_enabled({}) is False
    assert diagnostics.diagnostics_enabled({diagnostics.ENABLE_ENVIRONMENT: '0'}) is False
    assert diagnostics.diagnostics_enabled({diagnostics.ENABLE_ENVIRONMENT: '1'}) is True
    with pytest.raises(ValueError, match='must be 0 or 1'):
        diagnostics.diagnostics_enabled({diagnostics.ENABLE_ENVIRONMENT: 'true'})


def test_real_raw_values_and_masks_without_action_changes_or_second_inference():
    loaded = make_loaded()
    original_raw = loaded.raw.copy()
    baseline = ServingPolicy(loaded).handle({'request_id': 'baseline'})
    policy = make_policy(loaded)
    result = policy.handle({'request_id': 'diagnostic'})
    body = result.pop('canonical_body')
    assert result == baseline
    assert loaded.calls == 2  # One baseline inference and one diagnostic inference.
    np.testing.assert_array_equal(loaded.raw, original_raw)
    assert policy.receipt() == baseline['receipt']
    assert body['raw_values'] == original_raw[:, 78:107].tolist()
    assert len(body['raw_values']) == 50
    assert all(len(row) == 29 for row in body['raw_values'])
    assert not np.asarray(body['active_mask']).any()
    assert body['time_mask'] == [True] * 30 + [False] * 20
    assert body['canonical_slice'] == [78, 107]
    assert body['source_shape'] == [50, 128]
    assert body['normalization'] == body['units'] == body['joint_order'] == 'unknown'
    assert 'not_joint_positions' in body['interpretation']
    json.dumps(body, allow_nan=False)
    loaded.raw[:, 78:107] = 42
    assert body['raw_values'] == original_raw[:, 78:107].tolist()
    assert policy._canonical_capture.get() is None


def test_selected_training_mask_is_used_instead_of_assuming_body_is_active():
    def selected_masks():
        dimensions, times = action_masks()
        dimensions[2, 80] = True
        return dimensions, times

    body = make_policy(make_loaded(), masks=selected_masks).handle(
        {'request_id': 'mask'})['canonical_body']
    assert body['active_mask'][2][2] is True
    assert np.asarray(body['active_mask']).sum() == 1


@pytest.mark.parametrize('failure', [ValueError('predict rejected'), RuntimeError('model failed')])
def test_predictor_errors_and_following_request_are_unchanged(failure):
    loaded = make_loaded()
    loaded.failure = failure
    policy = make_policy(loaded)
    assert policy.handle({'request_id': 'failed'}) == ServingPolicy(loaded).handle(
        {'request_id': 'failed'})
    assert policy._canonical_capture.get() is None
    loaded.failure = None
    assert policy.handle({'request_id': 'next'})['canonical_body']['status'] == 'ok'


def test_decode_rejection_duplicate_and_warmup_never_reuse_previous_capture():
    loaded = make_loaded()
    policy = make_policy(loaded)
    assert policy.handle({'request_id': 'first'})['canonical_body']['status'] == 'ok'
    assert policy.handle({'request_id': 'first'}) == {
        'status': 'rejected', 'reason': 'duplicate request'}
    assert loaded.calls == 1
    assert policy.handle({'request_id': 'warm', 'warming_up': True}) == {
        'status': 'warming_up', 'reason': 'history not ready'}
    loaded.raw[0, 78] = np.nan
    assert policy.handle({'request_id': 'bad'}) == ServingPolicy(loaded).handle(
        {'request_id': 'bad'}) == {'status': 'rejected', 'reason': 'invalid Action128'}
    assert policy._canonical_capture.get() is None


def test_extraction_error_cannot_change_successful_actions():
    def broken_masks():
        raise RuntimeError('diagnostic mask unavailable')

    loaded = make_loaded()
    baseline = ServingPolicy(loaded).handle({'request_id': 'baseline'})
    result = make_policy(loaded, masks=broken_masks).handle({'request_id': 'diagnostic'})
    assert result.pop('canonical_body') == {
        'schema': diagnostics.SCHEMA, 'status': 'unavailable',
        'reason': 'canonical_body_extraction_failed'}
    assert result == baseline


def test_exception_escaping_handle_keeps_identity_and_clears_capture():
    failure = LookupError('uncaught policy failure')

    class RaisingPolicy(ServingPolicy):
        def handle(self, request):
            super().handle(request)
            raise failure

    policy = make_policy(make_loaded(), policy_type=RaisingPolicy)
    with pytest.raises(LookupError) as caught:
        policy.handle({'request_id': 'uncaught'})
    assert caught.value is failure
    assert policy._canonical_capture.get() is None


def test_no_capture_is_retained_for_predictor_calls_outside_handle():
    loaded = make_loaded()
    policy = make_policy(loaded)
    raw = policy.predictor(loaded, loaded.observation, contract=loaded.contract,
                           fixed_noise=loaded.noise, timing={})
    assert raw is loaded.raw
    assert policy._canonical_capture.get() is None


def test_unsupported_extension_is_refused_not_fabricated():
    class UnsupportedPolicy:
        def __init__(self, loaded):
            self.loaded = loaded

    with pytest.raises(ValueError, match='no supported default predictor'):
        diagnostics.diagnostic_policy_class(UnsupportedPolicy, action_masks=action_masks)


def test_bounded_shape_refusal():
    with pytest.raises(ValueError, match=r'\[50,128\]'):
        diagnostics.extract_canonical_body(np.zeros((500, 128)), action_masks)


def test_actual_revo2_handle_predict_decode_and_owner_opt_in(tmp_path, monkeypatch):
    """Runs in the training venv; ordinary lightweight environments skip it.

    Only backbone/model compute is substituted. The selected serving dispatch,
    request validation, observation codec, FP32 predictor copy, and action decoder
    are the real training implementation, with no monkeypatch of their globals.
    """
    serving_module = pytest.importorskip('md_wla.deploy.serving')
    import torch
    from md_wla.contracts.inference import ActionInferenceOutput
    from md_wla.deploy.brainco.wire import encode_frames

    (tmp_path / 'bundle.json').write_text(json.dumps({'schema': 'g1.revo2.bundle.v1'}))
    serving = serving_module.serving_contract(tmp_path)
    owner_spec = importlib.util.spec_from_file_location(
        'canonical_diagnostic_owner_test', SCRIPT.with_name('thor_model_service.py'))
    owner = importlib.util.module_from_spec(owner_spec)
    owner_spec.loader.exec_module(owner)
    monkeypatch.delenv(diagnostics.ENABLE_ENVIRONMENT, raising=False)
    loader, baseline_type, _factory = owner.load_runtime(tmp_path)
    assert issubclass(baseline_type, serving.policy_server_class)
    assert loader is serving.model_loader
    monkeypatch.setenv(diagnostics.ENABLE_ENVIRONMENT, '1')
    _, diagnostic_type, _factory = owner.load_runtime(tmp_path)
    assert issubclass(diagnostic_type, serving.policy_server_class)

    class Backbone:
        def prepare(self, prompts, videos):
            from md_wla_revo2_prompt import training_prompt_renderer
            assert len(prompts) == len(videos) == 1
            assert prompts[0] == training_prompt_renderer()('test.')
            assert len(videos[0]) == 4
            return {'prepared_test_inputs': torch.ones(1)}

    class Model:
        def __init__(self):
            self.backbone = Backbone()
            self.calls = 0
            self.failure = None
            self.predicted = torch.linspace(-2, 3, 50 * 128).reshape(1, 50, 128)

        def predict_action_step(self, batch):
            self.calls += 1
            assert batch.fixed_noise.shape == (1, 50, 128)
            assert not batch.action_dim_mask[:, :, 78:107].any()
            if self.failure is not None:
                raise self.failure
            return ActionInferenceOutput(self.predicted)

    model = Model()
    original_tensor = model.predicted.clone()
    contract = SimpleNamespace(
        bundle_id='a' * 64, training_source='b' * 40,
        normalization={'body_mean': [0.2] * 29, 'body_std': [1.2] * 29})
    loaded = SimpleNamespace(model=model, contract=contract, device=torch.device('cpu'))
    frames = np.zeros((4, 2, 2, 3), dtype=np.uint8)
    states = np.zeros((4, 41), dtype=np.float32)
    history_times = [0, 500_000_000, 1_000_000_000, 1_500_000_000]
    request = {
        'schema': serving.request_schema, 'bundle_id': contract.bundle_id,
        'session_id': 'cpu-test', 'request_id': 'first', 'seq': 0,
        'anchor_ns': history_times[-1], 'history_times_ns': history_times,
        'history_valid': [True] * 4,
        'history_id': serving.observation.history_identity(frames, states, history_times, 'test'),
        'frames_rgb': encode_frames(frames), 'raw_state41': states.tolist(),
        'description': 'test', 'fixed_noise': np.zeros((1, 50, 128)).tolist(),
    }
    baseline_policy = baseline_type(loaded)
    diagnostic_policy = diagnostic_type(loaded)
    baseline = baseline_policy.handle(request)
    result = diagnostic_policy.handle(request)
    assert baseline['status'] == result['status'] == 'ok'
    assert model.calls == 2
    body = result.pop('canonical_body')
    assert body['raw_values'] == original_tensor[0, :, 78:107].tolist()
    assert not np.asarray(body['active_mask']).any()
    for response in (baseline, result):
        response.pop('duration_ns')
        response.pop('timing_ns')
    assert result == baseline
    assert torch.equal(model.predicted, original_tensor)
    assert diagnostic_policy.receipt() == baseline_policy.receipt()
    assert diagnostic_policy.handle(request) == baseline_policy.handle(request)
    assert model.calls == 2

    next_request = {**request, 'request_id': 'second', 'seq': 1}
    model.failure = RuntimeError('model compute failed')
    assert diagnostic_policy.handle(next_request) == baseline_policy.handle(next_request) == {
        'status': 'inference_error', 'reason': 'RuntimeError: model compute failed'}
    model.failure = None
    assert diagnostic_policy.handle(next_request)['canonical_body']['status'] == 'ok'
    assert diagnostic_policy._canonical_capture.get() is None
