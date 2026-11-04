"""Shared Virdyn glove node indices used by Revo2 mapping code."""

# Glove HandNode indices (mirror of revo2_control.virdyn.HN). Hand=0; then each
# finger is a contiguous run of nodes base..base+3 (base, base+1, base+2 used).
_GLOVE_HAND = 0
_GLOVE_THUMB_BASE = 1     # ThumbFinger, ThumbFinger1, ThumbFinger2
_GLOVE_FINGER_BASE = {    # base node of each long finger's bone chain
    "index": 4,           # IndexFinger, IndexFinger1, IndexFinger2 (.. 3)
    "middle": 8,
    "ring": 12,
    "pinky": 16,
}
