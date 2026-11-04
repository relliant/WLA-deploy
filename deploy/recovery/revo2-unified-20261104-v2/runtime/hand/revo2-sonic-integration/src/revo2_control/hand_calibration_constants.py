"""Constants for per-user glove-to-Revo2 hand calibration."""
from __future__ import annotations

NUM_NODES = 20
_URDF_METACARPAL_UPPER = 1.5707963   # rad; revo2_*_thumb_metacarpal upper

_PINCH_REF_NOMINAL = 0.09   # nominal adult thumb-index tip span (m)
_MIN_THUMB_OPP_SWING_RAD = 0.02      # ~1 deg; reject only noise/accidental V
_MAX_THUMB_OPP_GAIN_ABS = 40.0       # guard forged / stale JSON gains
_MIN_THUMB_BEND_VEC_RAD = 0.10       # ~6 deg; reject noise
_MIN_THUMB_BEND_PROX_SPAN_RAD = 0.45 # ~26 deg; below this over-amplifies flex
_MIN_THUMB_TASK_BEND_SPAN_M = 0.002  # task-space thumb-tip span noise gate
_MIN_THUMB_VB_BASIS_SIN = 0.45       # ~26.7 deg; reject ambiguous V/B
_THUMB_TASK_FLEX_DEADZONE_RATIO = 0.35
_THUMB_TASK_BEND_AZ_SCORE_M_PER_RAD = 0.010

# Uncalibrated task-space opposition fallback.  The task-space signal is
# canonical palm-local geometry: an equivalent mirrored pose increases in the
# same direction on both hands.  Keep the mapping keyed by side for API and
# future hardware tuning, but never encode handedness a second time here.
_TS_OPP_REST_BY_SIDE = {"right": -0.910, "left": -0.910}
_TS_OPP_GAIN_BY_SIDE = {"right": 4.23, "left": 4.23}

# Signal version: bump when the underlying signal math changes in a way that
# makes prior captured rest_az / gain / etc. numbers nonsensical.
#   v1  legacy palm-plane azimuth for thumb opposition
#   v2  swing-twist about IDENTITY-RIG palm normal
#   v3  swing-twist about PER-USER palm normal captured at C
#   v4  TASK-SPACE opposition + PURE bone-angle thumb flexion
#   v5  directional projected thumb-flex signal
#   v6  task-space thumb-tip anchors for C/V/B
#   v7  canonical glove_landmarks point-line geometry anchors
#   v8  live calibration files must recapture C
#   v9  ThumbAux/Thumb flex split uses C/V/B relative-rotation vector basis
CURRENT_SIGNAL_VERSION = 9

# SDK ``position[20][3]`` geometry has its own compatibility boundary.  v2
# removes the left-only lateral-axis flip so equivalent mirrored poses share a
# canonical palm-local azimuth.  Keep this separate from CURRENT_SIGNAL_VERSION:
# quaternion/rest/finger calibration remains valid across this SDK-only change.
CURRENT_SDK_POSITION_SIGNAL_VERSION = 2

# Long-finger node bases mirroring revo2_urdf._GLOVE_FINGER_BASE.
_FINGER_NODE_BASES = {"index": 4, "middle": 8, "ring": 12, "pinky": 16}

# Thumb chain base: ThumbFinger, ThumbFinger1, ThumbFinger2.
_THUMB_NODE_BASE = 1
