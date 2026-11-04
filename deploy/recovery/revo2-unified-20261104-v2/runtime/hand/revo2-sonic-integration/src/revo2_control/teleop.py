"""Glove -> Revo2 hand mapping (pure logic, no SDK or hardware imports).

This is the heart of teleoperation: convert one frame of 6 glove flex (bend)
readings into 6 normalized Revo2 hand commands. All six BrainCo normalized
position channels use 0..1000.

Per-channel calibration captures each channel's "open" and "closed" raw values
(which vary per finger / per user / per glove), so a raw reading maps linearly:

    norm = (raw - open) / (closed - open)   clamped to [0, 1]
    position[i] = round(norm * COMMAND_MAX[i])

Polarity-agnostic: closed_value may be greater or less than open_value.
Glove channel order need not equal the hand's finger order, so channel_order
remaps glove channels -> finger slots. The final vector is routed through
safety.clamp_positions so teleop can never command an unsafe pose.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import List, Sequence

from .safety import COMMAND_MAX, clamp_positions, NUM_FINGERS

# Default glove-channel -> finger-slot mapping (identity). The real order must be
# confirmed on the bench during calibration; override via channel_order.
DEFAULT_CHANNEL_ORDER: List[int] = list(range(NUM_FINGERS))


@dataclass
class FlexCalibration:
    """Raw flex values corresponding to a fully-open and fully-closed finger."""
    open_value: float
    closed_value: float

    @classmethod
    def from_samples(cls, open_samples: Sequence[float],
                     closed_samples: Sequence[float]) -> "FlexCalibration":
        """Build a calibration from collected open/closed sample batches (mean)."""
        if not open_samples or not closed_samples:
            raise ValueError("open_samples and closed_samples must be non-empty")
        return cls(
            open_value=sum(open_samples) / len(open_samples),
            closed_value=sum(closed_samples) / len(closed_samples),
        )

    def normalize(self, raw: float) -> float:
        """Map a raw flex reading to [0, 1] (0 = open, 1 = closed)."""
        span = self.closed_value - self.open_value
        if span == 0:
            return 0.0  # degenerate calibration -> no movement
        norm = (raw - self.open_value) / span
        return max(0.0, min(1.0, norm))


def map_flex_to_positions(flex: Sequence[float],
                          calibrations: Sequence[FlexCalibration],
                          channel_order: Sequence[int] = DEFAULT_CHANNEL_ORDER
                          ) -> List[int]:
    """Map one glove frame (6 flex channels) to 6 safe finger positions.

    Args:
        flex: 6 raw glove flex readings.
        calibrations: 6 FlexCalibration, indexed by GLOVE channel.
        channel_order: length-6; finger slot i is driven by glove channel
            channel_order[i].
    Returns:
        6 finger positions already passed through the per-channel safety clamp:
        all channels are 0..1000.
    """
    if len(flex) != NUM_FINGERS:
        raise ValueError(f"flex must have {NUM_FINGERS} channels, got {len(flex)}")
    if len(calibrations) != NUM_FINGERS:
        raise ValueError(f"calibrations must have {NUM_FINGERS} entries, got {len(calibrations)}")
    if len(channel_order) != NUM_FINGERS:
        raise ValueError(f"channel_order must have {NUM_FINGERS} entries, got {len(channel_order)}")

    positions: List[float] = []
    for finger_slot in range(NUM_FINGERS):
        ch = channel_order[finger_slot]
        norm = calibrations[ch].normalize(flex[ch])
        positions.append(norm * COMMAND_MAX[finger_slot])

    # safety.clamp_positions remains the final validation and integer boundary.
    return clamp_positions(positions)


def quats_to_positions(pairs, calibrations, channel_order=DEFAULT_CHANNEL_ORDER):
    """IMU-glove pipeline: 6 (parent, child) quaternion pairs -> 6 finger positions.

    For Virdyn/mHand-style gloves that stream per-bone orientation quaternions.
    Each pair yields a scalar bend angle (radians); that angle is treated as the
    raw value for FlexCalibration (so calibration captures open-angle/closed-angle
    per joint). Reuses map_flex_to_positions for normalization + safety clamp.

    Args:
        pairs: 6 (parent_quat, child_quat) tuples, indexed by GLOVE channel.
        calibrations: 6 FlexCalibration whose open/closed are bend ANGLES (rad).
        channel_order: length-6 glove-channel -> finger-slot mapping.
    """
    from .quat import quats_to_bend_angles
    angles = quats_to_bend_angles(pairs)
    return map_flex_to_positions(angles, calibrations, channel_order=channel_order)


class GloveCalibrator:
    """Collect per-finger bend-angle samples for open + closed poses, then build
    6 FlexCalibration (open_value, closed_value) for quats_to_positions.

    Workflow: during an "open hand" phase call add_open(bend6) repeatedly; during
    a "closed fist" phase call add_closed(bend6); then build() averages each phase.
    """

    def __init__(self):
        self._open: List[List[float]] = [[] for _ in range(NUM_FINGERS)]
        self._closed: List[List[float]] = [[] for _ in range(NUM_FINGERS)]

    def _add(self, target, bends: Sequence[float]) -> None:
        if len(bends) != NUM_FINGERS:
            raise ValueError(f"expected {NUM_FINGERS} bend values, got {len(bends)}")
        for i, b in enumerate(bends):
            target[i].append(float(b))

    def add_open(self, bends: Sequence[float]) -> None:
        self._add(self._open, bends)

    def add_closed(self, bends: Sequence[float]) -> None:
        self._add(self._closed, bends)

    def is_ready(self) -> bool:
        return all(self._open[i] and self._closed[i] for i in range(NUM_FINGERS))

    def build(self) -> List[FlexCalibration]:
        if not self.is_ready():
            raise RuntimeError("calibrator needs both open and closed samples for all fingers")
        out = []
        for i in range(NUM_FINGERS):
            o = sum(self._open[i]) / len(self._open[i])
            c = sum(self._closed[i]) / len(self._closed[i])
            out.append(FlexCalibration(o, c))
        return out

    @staticmethod
    def calibrations_to_list(calib: Sequence[FlexCalibration]) -> List[dict]:
        return [{"open": c.open_value, "closed": c.closed_value} for c in calib]

    @staticmethod
    def calibrations_from_list(items: Sequence[dict]) -> List[FlexCalibration]:
        return [FlexCalibration(d["open"], d["closed"]) for d in items]
