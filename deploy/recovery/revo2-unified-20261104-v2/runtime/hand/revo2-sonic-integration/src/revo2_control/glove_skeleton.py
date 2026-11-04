"""Hand-skeleton bone connectivity for the 20-node Virdyn glove. Pure data.

Node indices (from VDMocapSDK_mHandPro_DataType.h _HandNodes_):
  0 Hand(wrist root)
  1-3   Thumb  (Thumb, Thumb1, Thumb2)
  4-7   Index  (Index, Index1, Index2, Index3)
  8-11  Middle
  12-15 Ring
  16-19 Pinky

SKELETON_EDGES is a tree rooted at the wrist: wrist -> each finger base, then
each finger is a chain. Used by the 3D viz to draw bones between node positions.
"""
from typing import List, Sequence, Tuple

from .virdyn import NODES_HAND, HN

NODE_NAMES = [
    "Hand",
    "Thumb", "Thumb1", "Thumb2",
    "Index", "Index1", "Index2", "Index3",
    "Middle", "Middle1", "Middle2", "Middle3",
    "Ring", "Ring1", "Ring2", "Ring3",
    "Pinky", "Pinky1", "Pinky2", "Pinky3",
]

# Finger chains as ordered node lists (base first); wrist connects to each base.
_FINGER_CHAINS = [
    [HN["ThumbFinger"], HN["ThumbFinger1"], HN["ThumbFinger2"]],
    [HN["IndexFinger"], HN["IndexFinger1"], HN["IndexFinger2"], HN["IndexFinger3"]],
    [HN["MiddleFinger"], HN["MiddleFinger1"], HN["MiddleFinger2"], HN["MiddleFinger3"]],
    [HN["RingFinger"], HN["RingFinger1"], HN["RingFinger2"], HN["RingFinger3"]],
    [HN["PinkyFinger"], HN["PinkyFinger1"], HN["PinkyFinger2"], HN["PinkyFinger3"]],
]


def _build_edges() -> List[Tuple[int, int]]:
    edges: List[Tuple[int, int]] = []
    wrist = HN["Hand"]
    for chain in _FINGER_CHAINS:
        edges.append((wrist, chain[0]))          # wrist -> finger base
        for a, b in zip(chain, chain[1:]):        # base -> ... -> tip
            edges.append((a, b))
    return edges


SKELETON_EDGES: List[Tuple[int, int]] = _build_edges()


def validate_skeleton(edges: Sequence[Tuple[int, int]]) -> None:
    """Raise ValueError unless `edges` is a tree spanning exactly nodes 0..N-1."""
    seen = set()
    for a, b in edges:
        if a == b:
            raise ValueError(f"self loop at {a}")
        if not (0 <= a < NODES_HAND and 0 <= b < NODES_HAND):
            raise ValueError(f"edge ({a},{b}) out of range")
        seen.add(a); seen.add(b)
    if seen != set(range(NODES_HAND)):
        raise ValueError(f"edges do not cover all {NODES_HAND} nodes (covered {len(seen)})")
    if len(edges) != NODES_HAND - 1:
        raise ValueError(f"a tree over {NODES_HAND} nodes needs {NODES_HAND - 1} edges, got {len(edges)}")
