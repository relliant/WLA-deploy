"""Optional diagnostic data; never consulted by an action or interlock path."""
from collections.abc import Mapping
import math

BODY_WIDTH = 29
TARGET_SCHEMA = 'md_wla.body_targets.v1'
TARGET_MAX_AGE_NS = 500_000_000


def finite_vector(values, width=BODY_WIDTH):
    if not isinstance(values, (list, tuple)) or len(values) != width:
        return None
    try:
        if any(type(value) not in (float, int) or not math.isfinite(value) for value in values):
            return None
        return [float(value) for value in values]
    except OverflowError:
        return None


def accepted_body_targets(raw, joint_names, received_ns, map_timestamp):
    """Validate optional telemetry without relaxing the measured-body contract.

    Timestamps belong to the original inference/write, not the newer observation
    envelope. Malformed diagnostics are dropped, not promoted to control faults.
    """
    if not isinstance(raw, Mapping):
        return None
    if (raw.get('schema') != TARGET_SCHEMA or raw.get('joint_names') != joint_names
            or raw.get('unit') != 'radian'
            or raw.get('timestamp_semantics') != 'robot_monotonic_control'
            or raw.get('command_acknowledgement') != 'dds_write_accepted_not_actuator_ack'):
        return None
    result = {'decoded': None, 'commanded': None,
              'command_acknowledgement': 'dds_write_accepted_not_actuator_ack'}
    for name in ('decoded', 'commanded'):
        sample = raw.get(name)
        if not isinstance(sample, Mapping):
            continue
        positions = finite_vector(sample.get('q'))
        source_stamp = sample.get('source_monotonic_ns')
        sequence = sample.get('index')
        source = sample.get('source')
        if name == 'commanded' and source is None:
            source = 'unknown'
        if (positions is None or type(source_stamp) is not int or source_stamp <= 0
                or type(sequence) is not int or sequence < 0
                or source not in ('thor_token', 'local_reference', 'startup', 'stop', 'unknown')):
            continue
        try:
            stamp = map_timestamp(source_stamp, received_ns, 'body_targets')
        except Exception:
            continue
        if type(stamp) is not int or not 0 <= received_ns - stamp < TARGET_MAX_AGE_NS:
            continue
        result[name] = {'q': positions, 'stamp_ns': stamp,
                        'index': sequence, 'source': source}
    return result


def canonical_body_row(response, now_ns, row=None, *, contract=None):
    """Select the current row of an accepted plan's optional raw diagnostic.

    This never changes BoundPlan or the binary control packet. No payload, an
    expired plan, or a failed extraction stays visibly unavailable. ``contract``
    supplies the plan's row count and rate; a contract whose action layout does not
    occupy the canonical body slice reports the diagnostic as unsupported instead
    of reading slots that belong to something else.
    """
    steps = getattr(contract, 'valid_steps', 30)
    hz = getattr(contract, 'control_hz', 30)
    unavailable = {'reason': 'model service did not provide canonical body'}
    # The diagnostic slice is the native layout's body block. A codec that places
    # its hands elsewhere leaves [78,107] masked zero, so those values would be
    # padding rather than a body pose.
    if getattr(contract, 'codec', '') == 'g1-revo2-motion64-hands12-tail-v1':
        return {'reason': 'canonical body diagnostics are unavailable for this contract'}
    if not isinstance(response, Mapping):
        return unavailable
    diagnostic = response.get('canonical_body')
    if not isinstance(diagnostic, Mapping):
        return unavailable
    if diagnostic.get('status') != 'ok':
        return {'reason': str(diagnostic.get('reason') or 'canonical extraction unavailable')}
    anchor = response.get('anchor_ns')
    deadline = response.get('valid_until_ns')
    if (type(anchor) is not int or type(deadline) is not int
            or not anchor <= now_ns < deadline):
        return {'reason': 'canonical plan expired or not yet current'}
    index = (now_ns - anchor) * hz // 1_000_000_000
    if row is not None:
        if row.get('plan_id') != response.get('plan_id'):
            return {'reason': 'canonical plan does not match the emitted token'}
        index = row.get('index')
    if (type(index) is not int or not 0 <= index < steps
            or diagnostic.get('schema') != 'md_wla.canonical_body.diagnostic.v1'
            or diagnostic.get('canonical_slice') != [78, 107]
            or diagnostic.get('representation') != 'raw_canonical_model_output_before_decode'):
        return {'reason': 'unsupported canonical diagnostic contract'}
    values = diagnostic.get('raw_values')
    masks = diagnostic.get('active_mask')
    time_mask = diagnostic.get('time_mask')
    if (not isinstance(values, list) or len(values) != 50
            or not isinstance(masks, list) or len(masks) != 50
            or not isinstance(time_mask, list) or len(time_mask) != 50
            or any(type(valid) is not bool for valid in time_mask)):
        return {'reason': 'malformed canonical diagnostic horizon'}
    selected = finite_vector(values[index])
    mask = masks[index]
    if (selected is None or not isinstance(mask, list) or len(mask) != BODY_WIDTH
            or any(type(active) is not bool for active in mask)):
        return {'reason': 'invalid canonical body row or mask'}
    return {'values': selected, 'active_mask': list(mask), 'frame_index': index,
            'time_valid': time_mask[index], 'age_ms': (now_ns - anchor) / 1e6,
            'plan_id': response.get('plan_id'), 'anchor_ns': anchor,
            'valid_until_ns': deadline}


def body_target_fields(sensors, now_ns):
    """Expire targets independently even when no new observation is accepted."""
    targets = getattr(sensors, 'viewer_body_targets', None) or {}
    result = {}
    for name, prefix in (('decoded', 'body_model'), ('commanded', 'body_commanded')):
        sample = targets.get(name)
        if not sample or not 0 <= now_ns - sample['stamp_ns'] < TARGET_MAX_AGE_NS:
            continue
        result[prefix + '_q'] = list(sample['q'])
        result[prefix + '_sample_ns'] = sample['stamp_ns']
        result[prefix + '_age_ms'] = (now_ns - sample['stamp_ns']) / 1e6
        result[prefix + '_source'] = sample['source']
        result[prefix + '_index'] = sample['index']
    return result
