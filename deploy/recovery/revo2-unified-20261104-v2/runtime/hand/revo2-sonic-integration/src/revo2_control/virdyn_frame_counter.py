"""Ordering helpers for the Virdyn glove's raw 8-bit frame counter.

The vendor ABI stores ``frameIndex`` in a C ``int``, but real mHand Pro
streams wrap the value from 255 to 0.  Keep that raw value in evidence while
using serial-number arithmetic to distinguish forward progress from duplicate,
ambiguous, or backward samples.
"""
from __future__ import annotations


VIRDYN_FRAME_INDEX_MODULUS = 256
VIRDYN_FRAME_INDEX_HALF_RANGE = VIRDYN_FRAME_INDEX_MODULUS // 2
VIRDYN_DUAL_PAIR_MAX_GAP_NS = 250_000_000


def validate_virdyn_frame_index(value: int, label: str = "frame_index") -> int:
    """Return one canonical raw frame index or raise ``ValueError``."""
    if type(value) is not int:
        raise ValueError(f"{label} must be a built-in int")
    if not 0 <= value < VIRDYN_FRAME_INDEX_MODULUS:
        raise ValueError(
            f"{label} must be in [0, {VIRDYN_FRAME_INDEX_MODULUS - 1}]")
    return value


def virdyn_frame_index_forward_delta(previous: int, current: int) -> int:
    """Return a safe forward modulo-256 delta.

    A zero delta is a duplicate.  Deltas in the lower half-range are forward
    (including 255 -> 0 and small skipped-frame gaps).  The exact half-range is
    ambiguous and the upper half-range represents backward movement, so both
    fail closed.
    """
    old = validate_virdyn_frame_index(previous, "previous frame_index")
    new = validate_virdyn_frame_index(current, "current frame_index")
    delta = (new - old) % VIRDYN_FRAME_INDEX_MODULUS
    if delta == 0:
        raise ValueError("frame_index is duplicate (modular delta=0)")
    if delta >= VIRDYN_FRAME_INDEX_HALF_RANGE:
        raise ValueError(
            "frame_index is backward or ambiguous "
            f"(modular delta={delta}, safe range=1.."
            f"{VIRDYN_FRAME_INDEX_HALF_RANGE - 1})")
    return delta


def validate_virdyn_dual_pair_gap(
        previous_callback_index: int,
        current_callback_index: int,
        previous_recv_monotonic_ns: int,
        current_recv_monotonic_ns: int,
) -> tuple[int, int]:
    """Prove two accepted pairs are close enough for raw8 ordering."""
    values = (
        ("previous callback index", previous_callback_index),
        ("current callback index", current_callback_index),
        ("previous receive timestamp", previous_recv_monotonic_ns),
        ("current receive timestamp", current_recv_monotonic_ns),
    )
    for label, value in values:
        if type(value) is not int or value < 0:
            raise ValueError(f"{label} must be a non-negative built-in int")
    callback_delta = current_callback_index - previous_callback_index
    if callback_delta <= 0:
        raise ValueError("callback_index must be strictly increasing")
    if callback_delta >= VIRDYN_FRAME_INDEX_HALF_RANGE:
        raise ValueError(
            "callback_index gap is too large for raw8 ordering "
            f"(delta={callback_delta}, maximum="
            f"{VIRDYN_FRAME_INDEX_HALF_RANGE - 1})")
    recv_delta = current_recv_monotonic_ns - previous_recv_monotonic_ns
    if recv_delta <= 0:
        raise ValueError(
            "receive timestamp (recv_monotonic_ns) must be strictly increasing")
    if recv_delta >= VIRDYN_DUAL_PAIR_MAX_GAP_NS:
        raise ValueError(
            "receive timestamp recv_monotonic_ns gap exceeds the dual-pair lease "
            f"(delta_ns={recv_delta}, maximum_exclusive_ns="
            f"{VIRDYN_DUAL_PAIR_MAX_GAP_NS})")
    return callback_delta, recv_delta
