"""Static geometry tables for glove forward kinematics."""
from __future__ import annotations

from typing import Dict, List, Tuple


Vec3 = Tuple[float, float, float]

# Legacy simple model (kept for the bone_len API / fallback)
REST_DIR: Vec3 = (1.0, 0.0, 0.0)
DEFAULT_BONE_LEN = 0.03  # meters

# Real per-bone rest offsets in the PARENT local frame, captured from a flat
# open right hand on this glove (capture_rest.py). Index = child node.
REST_OFFSETS: Dict[int, Vec3] = {
    1:  (0.03127, 0.03920, 0.00238),
    2:  (0.03286, 0.03257, -0.00005),
    3:  (0.02286, 0.02259, 0.00003),
    4:  (0.04049, 0.02485, 0.00638),
    5:  (0.06559, 0.01255, -0.00115),
    6:  (0.04541, 0.00008, -0.00221),
    7:  (0.02572, -0.00001, -0.00160),
    8:  (0.04250, 0.00951, 0.00649),
    9:  (0.06499, 0.00395, -0.00105),
    10: (0.04950, -0.00013, -0.00337),
    11: (0.03100, 0.00008, -0.00240),
    12: (0.04227, -0.00163, 0.00680),
    13: (0.05826, -0.00603, -0.00028),
    14: (0.04305, 0.00012, -0.00405),
    15: (0.02988, -0.00014, -0.00260),
    16: (0.03972, -0.01509, 0.00589),
    17: (0.05200, -0.01369, -0.00033),
    18: (0.03458, -0.00016, -0.00189),
    19: (0.02182, 0.00008, -0.00165),
}

# These are the per-CHILD rest bone vectors in the hand's canonical frame.
REST_BONE_DIRS: Dict[int, Vec3] = dict(REST_OFFSETS)

# mHand Studio parent chain. 0 = Hand root; 1-3 Thumb; 4-7 Index;
# 8-11 Middle; 12-15 Ring; 16-19 Pinky.
PARENT_CHAIN: List[int] = [
    -1, 0, 1, 2, 0, 4, 5, 6, 0, 8, 9, 10, 0, 12, 13, 14, 0, 16, 17, 18
]

# restLocalOffset[i] (meters), RIGHT hand, expressed in the PARENT node's frame.
REST_LOCAL_OFFSETS_R: Dict[int, Vec3] = {
    0:  (0.125, 0.0, 0.0),
    1:  (0.047973, 0.0, 0.034803),
    2:  (0.032771, 0.0, 0.032607),
    3:  (0.025816, 0.0, 0.025948),
    4:  (0.03, 0.0, 0.01),
    5:  (0.084672, 0.0, 0.015165),
    6:  (0.043266, 0.0, -0.000114),
    7:  (0.031882, 0.0, 0.000102),
    8:  (0.032, 0.0, 0.0),
    9:  (0.083397, 0.0, 0.001676),
    10: (0.045226, 0.0, -0.000145),
    11: (0.031431, 0.0, 0.000132),
    12: (0.028474, 0.0, -0.01),
    13: (0.084424, 0.0, -0.009677),
    14: (0.043619, 0.0, 0.000021),
    15: (0.030518, 0.0, 0.000018),
    16: (0.02, 0.0, -0.02),
    17: (0.081491, 0.0, -0.020477),
    18: (0.031522, 0.0, 0.000098),
    19: (0.028917, 0.0, -0.000109),
}

# LEFT hand = RIGHT hand with X negated for every offset (incl. the root).
REST_LOCAL_OFFSETS_L: Dict[int, Vec3] = {
    i: (-x, y, z) for i, (x, y, z) in REST_LOCAL_OFFSETS_R.items()
}

# Fingertip End offsets (in the last segment's frame), parent node -> offset.
# RIGHT hand; LEFT hand negates X.
END_OFFSETS_R: Dict[int, Vec3] = {
    3:  (0.019427, 0.0, 0.01954),    # Thumb tip
    7:  (0.021793, 0.0, 0.00009),    # Index tip
    11: (0.025504, 0.0, 0.00023),    # Middle tip
    15: (0.022444, 0.0, 0.000016),   # Ring tip
    19: (0.020894, 0.0, -0.000096),  # Pinky tip
}

END_OFFSETS_L: Dict[int, Vec3] = {
    i: (-x, y, z) for i, (x, y, z) in END_OFFSETS_R.items()
}

# Thumb point-line placement intentionally follows the Studio spatial chain.
# A previous shortcut drove node 1 from downstream node 2 to improve one scalar
# bend correlation, but live SDK position captures showed that it doubled the
# thumb spatial error and made the root/base move for the wrong reason.
_POINTLINE_THUMB_DRIVERS = {
    1: 0,  # wrist -> ThumbFinger
    2: 1,  # ThumbFinger -> ThumbFinger1
    3: 2,  # ThumbFinger1 -> ThumbFinger2
}
