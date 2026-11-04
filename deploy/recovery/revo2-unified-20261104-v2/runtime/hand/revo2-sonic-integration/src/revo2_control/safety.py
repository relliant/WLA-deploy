"""Pure command-sanitization for the Revo2 hand. No SDK or hardware imports.

This is the safety boundary: every motion command passes through here before
reaching the device, so that out-of-range / malformed inputs can never be sent
to the hand. Kept dependency-free so it is trivially unit-testable.

Finger order (Revo2 positions[] channel order, from the BrainCo FingerId enum):
    [Thumb(flex), ThumbAux(opposition), Index, Middle, Ring, Pinky].
The two thumb channels are adjacent at slots 0 and 1. The BrainCo SDK normalized
position API exposes the same 0..1000 range for all six channels. A vendor
trajectory example using 500 is a motion target, not a Thumb hardware maximum.
Revo2 has no finger abduction/spread DOF.
"""
from __future__ import annotations

import math
from typing import List, Sequence

NUM_FINGERS = 6
POS_MIN = 0
POS_MAX = 1000
THUMB_INDEX = 0
THUMB_MAX = POS_MAX
COMMAND_MAX = (POS_MAX,) * NUM_FINGERS
# bc-stark-sdk 2.0.2 declares 1..2000 ms for Revo2 duration commands.  Preserve
# the library's conservative 200 ms default while allowing a caller to select a
# shorter vendor-supported bound explicitly.
SDK_MOVE_DURATION_MIN_MS = 1
MOVE_DURATION_MIN_MS = 200
MOVE_DURATION_MAX_MS = 2000


class SafetyError(ValueError):
    """Raised when a command is structurally invalid and cannot be made safe."""


def _check_finite_numeric(values: Sequence, what: str) -> None:
    if len(values) != NUM_FINGERS:
        raise SafetyError(f"{what} must have {NUM_FINGERS} elements, got {len(values)}")
    for i, v in enumerate(values):
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise SafetyError(f"{what}[{i}] must be numeric, got {type(v).__name__}")
        if isinstance(v, float) and not math.isfinite(v):
            raise SafetyError(f"{what}[{i}] is not finite: {v}")


def clamp_positions(positions: Sequence[float]) -> List[int]:
    """Validate and clamp a 6-vector of finger positions to safe integer range.

    - rejects wrong length / non-numeric / non-finite values
    - clamps each value to [POS_MIN, POS_MAX]
    - keeps the named THUMB_MAX boundary explicit; it is the same 1000 SDK
      normalized maximum as the other five channels.
    """
    _check_finite_numeric(positions, "positions")
    out: List[int] = []
    for i, v in enumerate(positions):
        hi = THUMB_MAX if i == THUMB_INDEX else POS_MAX
        out.append(int(max(POS_MIN, min(hi, v))))
    return out


def clamp_durations(
    durations: Sequence[float],
    min_ms: int = MOVE_DURATION_MIN_MS,
    max_ms: int = MOVE_DURATION_MAX_MS,
) -> List[int]:
    """Validate and clamp a 6-vector of move durations (ms) to [min_ms, max_ms].

    The caller may narrow the vendor-supported bounds but cannot exceed the SDK
    ceiling.
    """
    if (
        type(min_ms) is not int
        or type(max_ms) is not int
        or min_ms < SDK_MOVE_DURATION_MIN_MS
        or min_ms > max_ms
    ):
        raise SafetyError(
            "duration bounds must be built-in ints with "
            f"{SDK_MOVE_DURATION_MIN_MS} <= min_ms <= max_ms"
        )
    if max_ms > MOVE_DURATION_MAX_MS:
        raise SafetyError(
            f"max_ms cannot exceed the SDK limit {MOVE_DURATION_MAX_MS}"
        )
    _check_finite_numeric(durations, "durations")
    return [int(max(min_ms, min(max_ms, v))) for v in durations]


def build_single_finger_target(current: Sequence[float], finger: int,
                               value: float) -> List[int]:
    """Build a 6-vector that moves ONE finger and holds all others at `current`.

    Repays the earlier regression where commanding an absolute vector with other
    fingers = 0 moved a finger that was resting at a nonzero position. Here every
    other finger keeps its present (current) position; only `finger` is set to
    `value`. The whole result is passed through clamp_positions, so held values
    and the new value are both range/thumb clamped.
    """
    if len(current) != NUM_FINGERS:
        raise SafetyError(f"current must have {NUM_FINGERS} elements, got {len(current)}")
    if not isinstance(finger, int) or not (0 <= finger < NUM_FINGERS):
        raise SafetyError(f"finger must be in 0..{NUM_FINGERS - 1}, got {finger}")
    target = list(current)
    target[finger] = value
    return clamp_positions(target)
