"""revo2_control — thin, SDK-decoupled control layer for the BrainCo Revo2 hand,
plus glove->hand teleop mapping (flex gloves and IMU/quaternion gloves)."""
from .hand import (
    Revo2Hand,
    HandState,
    TouchFingerState,
    TouchState,
    PressurePartState,
    PressureTouchState,
    ArrayPressureFingerState,
    ArrayPressureState,
    HandObservation,
    format_hand_observation,
)
from .hand_observer import HandObserver
from .force_viz import (
    ForceVisual, force_visuals_from_observation, format_force_visual_status,
)
from .safety import (
    clamp_positions, clamp_durations, build_single_finger_target, SafetyError,
    NUM_FINGERS, POS_MIN, POS_MAX, THUMB_INDEX, THUMB_MAX, COMMAND_MAX,
)
from .teleop import (
    FlexCalibration, map_flex_to_positions, quats_to_positions,
    DEFAULT_CHANNEL_ORDER, GloveCalibrator,
)
from .virdyn import (
    GloveMocapData, VirdynGlove, glove_frame_to_positions, frame_to_bend_pairs,
    glove_frame_to_revo2_positions, glove_frame_to_revo2_raw,
    REVO2_CHANNEL_NAMES, FLEXION_CHAINS,
    HN, FINGER_BONE_PAIRS, NODES_HAND,
)
from . import quat

__all__ = [
    "Revo2Hand", "HandState", "TouchFingerState", "TouchState",
    "PressurePartState", "PressureTouchState", "ArrayPressureFingerState",
    "ArrayPressureState", "HandObservation", "format_hand_observation",
    "HandObserver", "ForceVisual", "force_visuals_from_observation",
    "format_force_visual_status",
    "clamp_positions", "clamp_durations", "build_single_finger_target", "SafetyError",
    "NUM_FINGERS", "POS_MIN", "POS_MAX", "THUMB_INDEX", "THUMB_MAX",
    "COMMAND_MAX",
    "FlexCalibration", "map_flex_to_positions", "quats_to_positions",
    "DEFAULT_CHANNEL_ORDER", "quat", "GloveCalibrator",
    "GloveMocapData", "VirdynGlove", "glove_frame_to_positions",
    "glove_frame_to_revo2_positions", "glove_frame_to_revo2_raw",
    "REVO2_CHANNEL_NAMES", "FLEXION_CHAINS",
    "frame_to_bend_pairs", "HN", "FINGER_BONE_PAIRS", "NODES_HAND",
]
