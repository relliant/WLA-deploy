"""Read additive hand capabilities with older installed feedback contracts.

Only the known diagnostic extension is adapted. Command contracts, installed
packet types and substantive feedback validation remain owned by revo2_control.
"""
from __future__ import annotations

from collections.abc import Mapping


_LEGACY_CAPABILITIES_ERROR = "feedback fields invalid: unknown=['capabilities']"


def _validated_feedback(raw, **kwargs):
    """Return the parsed packet and the envelope accepted by the installed core."""
    from revo2_control.sonic_contract import ContractError, validate_feedback as validate_core

    has_capabilities = isinstance(raw, Mapping) and 'capabilities' in raw
    if has_capabilities:
        capabilities = raw['capabilities']
        if (not isinstance(capabilities, Mapping)
                or any(not isinstance(key, str) or not key or type(value) is not bool
                       for key, value in capabilities.items())):
            raise ContractError('feedback capabilities must map nonempty names to booleans')
    try:
        return validate_core(raw, **kwargs), raw
    except ContractError as error:
        if not has_capabilities or str(error) != _LEGACY_CAPABILITIES_ERROR:
            raise
    envelope = dict(raw)
    del envelope['capabilities']
    return validate_core(envelope, **kwargs), envelope


def validate_feedback(raw, **kwargs):
    return _validated_feedback(raw, **kwargs)[0]


class _FeedbackSubscriber:
    """Adapt only feedback; delegate timestamps, liveness and close to the owner."""
    def __init__(self, subscriber):
        self._subscriber = subscriber

    def __getattr__(self, name):
        return getattr(self._subscriber, name)

    def poll(self):
        raw = self._subscriber.poll()
        if raw is None:
            return None
        return _validated_feedback(raw)[1]


def make_compatible_live_sensors(profile, mapping):
    """Keep the installed unbound sensor loop, including all its admission rules."""
    from md_wla.deploy.brainco.live import LiveSensors

    class CompatibleLiveSensors(LiveSensors):
        def start(self):
            result = super().start()
            self.subscribers['feedback'] = _FeedbackSubscriber(self.subscribers['feedback'])
            return result

    return CompatibleLiveSensors(profile, mapping)
