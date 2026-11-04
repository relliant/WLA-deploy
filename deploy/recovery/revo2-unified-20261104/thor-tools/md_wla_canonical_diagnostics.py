"""Opt-in, read-only capture at the training policy's predictor extension point.

The captured values are the predictor's real Action128 output, before decoding.
In particular, inactive [78:107] values are NOT measured or commanded radians.
No training modules, model methods, tensors, or global functions are patched.
"""
from __future__ import annotations

from contextvars import ContextVar
import inspect
import math


SCHEMA = 'md_wla.canonical_body.diagnostic.v1'
ENABLE_ENVIRONMENT = 'MD_WLA_CANONICAL_BODY_DIAGNOSTICS'
CANONICAL_START = 78
CANONICAL_STOP = 107
SOURCE_SHAPE = (50, 128)


def diagnostics_enabled(environment):
    """Keep diagnostics off unless explicitly enabled, without architecture overrides."""
    setting = environment.get(ENABLE_ENVIRONMENT, '0')
    if setting not in ('0', '1'):
        raise ValueError(ENABLE_ENVIRONMENT + ' must be 0 or 1')
    return setting == '1'


def extract_canonical_body(raw, action_masks):
    """Copy only the bounded body slice; never normalize or modify model output."""
    if tuple(raw.shape) != SOURCE_SHAPE:
        raise ValueError('canonical diagnostics require predictor output [50,128]')
    dimensions, times = action_masks()
    if tuple(dimensions.shape) != SOURCE_SHAPE or tuple(times.shape) != (50,):
        raise ValueError('canonical diagnostics require training masks [50,128] and [50]')
    values = raw[:, CANONICAL_START:CANONICAL_STOP].copy().tolist()
    if not all(type(value) in (int, float) and math.isfinite(value)
               for row in values for value in row):
        raise ValueError('canonical body contains nonfinite or unsupported values')
    return {
        'schema': SCHEMA,
        'status': 'ok',
        'canonical_slice': [CANONICAL_START, CANONICAL_STOP],
        'source_shape': list(SOURCE_SHAPE),
        'raw_values': values,
        'active_mask': dimensions[:, CANONICAL_START:CANONICAL_STOP].astype(bool).tolist(),
        'time_mask': times.astype(bool).tolist(),
        'representation': 'raw_canonical_model_output_before_decode',
        'normalization': 'unknown',
        'units': 'unknown',
        'joint_order': 'unknown',
        'interpretation': 'diagnostic_only_not_joint_positions_or_control_targets',
        'mask_source': 'selected_training_contract.action_masks',
    }


def diagnostic_policy_class(policy_type, *, action_masks):
    """Subclass a supported policy, wrapping its existing predictor exactly once.

    The installed BrainCo/Revo2 policy constructors support ``predictor=`` and
    their handles call it before decode_action. Context-local storage is cleared
    even when validation, inference, or decoding fails; nothing survives a handle.
    """
    parameter = inspect.signature(policy_type).parameters.get('predictor')
    if (parameter is None or parameter.default is inspect.Parameter.empty
            or not callable(parameter.default)):
        raise ValueError('Selected policy has no supported default predictor extension')
    original_predictor = parameter.default

    class CanonicalDiagnosticPolicy(policy_type):
        def __init__(self, loaded):
            self._canonical_capture = ContextVar('canonical_body_capture', default=None)
            super().__init__(loaded, predictor=self._predict_with_capture)

        def _predict_with_capture(self, *arguments, **keywords):
            raw = original_predictor(*arguments, **keywords)
            capture = self._canonical_capture.get()
            if capture is not None:
                capture['calls'] += 1
                if capture['calls'] == 1:
                    try:
                        capture['body'] = extract_canonical_body(raw, action_masks)
                    except Exception:
                        # Diagnostic failures must not become inference failures.
                        capture['body'] = {
                            'schema': SCHEMA, 'status': 'unavailable',
                            'reason': 'canonical_body_extraction_failed',
                        }
                else:
                    capture['body'] = {
                        'schema': SCHEMA, 'status': 'unavailable',
                        'reason': 'multiple_predictor_calls_in_handle',
                    }
            return raw

        def handle(self, request):
            capture = {'calls': 0, 'body': None}
            token = self._canonical_capture.set(capture)
            try:
                result = super().handle(request)
                if isinstance(result, dict) and result.get('status') == 'ok':
                    body = capture['body'] or {
                        'schema': SCHEMA, 'status': 'unavailable',
                        'reason': 'predictor_not_called_in_handle',
                    }
                    return {**result, 'canonical_body': body}
                return result
            finally:
                self._canonical_capture.reset(token)

    return CanonicalDiagnosticPolicy
