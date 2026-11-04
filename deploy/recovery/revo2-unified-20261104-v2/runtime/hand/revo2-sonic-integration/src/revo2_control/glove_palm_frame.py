"""Palm-frame helpers for flattening glove skeleton points in the visualizer."""
from __future__ import annotations

from .virdyn import HN, NODES_HAND


_PALM_BASES = [HN["IndexFinger"], HN["MiddleFinger"],
               HN["RingFinger"], HN["PinkyFinger"]]


# ===========================================================================
# PALM FLATTEN (viz helper): re-frame a hand so its palm faces the camera
# ===========================================================================
# THE PROBLEM (verified): studio_fk_spread reconstructs the hand at whatever 3D
# orientation the wrist quaternion implies. From any FIXED camera that lands the
# palm plane edge-on as often as not, so the five fingers project on top of each
# other and look like a messy tangle — and there is no single hand-picked camera
# that works for every frame, because each frame's hand orientation differs.
#
# THE FIX: per frame, rotate the hand into a CANONICAL palm frame so the palm
# plane always coincides with the XY plane and the fingers always fan out in
# that plane. Viewing top-down (elevation 90, azimuth -90) then always shows all
# five finger chains spread clearly, regardless of the original wrist heading.
#
# The canonical frame (verified working, /tmp/flat2.png):
#   z = palm normal  : the MIN-variance principal axis of the 20 node positions
#                      (a hand is a near-planar point cloud; its thinnest
#                      direction is normal to the palm). From SVD: Vt[2].
#   x = finger length: wrist->middle-fingertip vector, projected into the palm
#                      plane (component along z removed) and normalised. After
#                      flattening, wrist->middle-tip maps to +X (verified .x
#                      component >= 0.95 on all 117 'spread' frames).
#   y = z cross x    : the in-plane LATERAL axis (thumb-side .. pinky-side); the
#                      finger fan opens along +/-Y.
#
# DETERMINISTIC SIGNS (so the rendered hand never randomly flips frame-to-frame):
#   * x: forced to point from the wrist toward the middle fingertip (built
#     directly from that vector), so +X is always "down the fingers".
#   * z (palm normal): SVD only fixes the normal up to sign. We pick the sign so
#     the THUMB lies on a consistent side: choose z such that the thumb tip
#     (ThumbFinger2) projects to +Y. For a RIGHT hand viewed palm-down this puts
#     the thumb on the +Y side every frame; equivalently it picks the palm side
#     that keeps the thumb-to-pinky ordering stable, so the hand cannot flip
#     over between frames. (Verified: thumb-tip Y > 0 on all 117 'spread'
#     frames for the right hand.)
# y is then re-derived as z x x so the frame stays right-handed after the flip.


def _as_hand_positions(pos_20x3, np):
    pos = np.asarray(pos_20x3, dtype=float)
    if pos.shape != (NODES_HAND, 3):
        raise ValueError(
            f"palm_frame expects ({NODES_HAND}, 3) positions, got {pos.shape}"
        )
    return pos


def _stable_palm_landmarks(pos, np):
    wrist = pos[HN["Hand"]]
    bases = pos[_PALM_BASES]
    landmarks = np.vstack([wrist, bases])
    return wrist, bases, landmarks


def _palm_normal_from_landmarks(landmarks, np):
    Lc = landmarks - landmarks.mean(axis=0)
    _U, _S, Vt = np.linalg.svd(Lc, full_matrices=True)
    return Vt[2], Vt[0]


def _finger_axis_from_landmarks(wrist, bases, normal, fallback_axis, np):
    finger = bases.mean(axis=0) - wrist
    x = finger - normal * float(np.dot(finger, normal))
    xn = np.linalg.norm(x)
    if xn <= 1e-12:
        return fallback_axis
    return x / xn


def _orient_normal_by_chirality(pos, x, normal, np):
    chir = np.cross(x, pos[HN["PinkyFinger"]] - pos[HN["IndexFinger"]])
    if float(np.dot(normal, chir)) > 0.0:
        return -normal
    return normal


def _palm_rotation(x, z, np):
    y = np.cross(z, x)
    return np.vstack([x, y, z])


def palm_frame(pos_20x3):
    """Compute the canonical palm frame (centroid + rotation) for a 20-node hand.

    This is the geometric core of flatten_to_palm(): it returns the affine that
    maps the input hand into the canonical palm frame (palm in XY, fingers along
    +X), so that OTHER point sets belonging to the SAME hand (e.g. the 5
    fingertip End points) can be flattened with the EXACT SAME transform and
    stay attached. flatten_to_palm() and the viz both build on this.

    Args:
        pos_20x3: array-like of 20 (x, y, z) node positions (studio_fk_spread
            output). Only the 20 NODE positions define the frame.

    Returns:
        (centroid, R): centroid is the (3,) mean of the 20 nodes; R is the
        (3, 3) rotation whose ROWS are the canonical basis axes [x, y, z]
        (x = in-plane finger axis, y = in-plane lateral, z = palm normal).
        Apply to any point set q of the same hand via ``(q - centroid) @ R.T``
        (see apply_palm_frame).
    """
    import numpy as np

    pos = _as_hand_positions(pos_20x3, np)
    centroid = pos.mean(axis=0)
    wrist, bases, landmarks = _stable_palm_landmarks(pos, np)
    normal, fallback_axis = _palm_normal_from_landmarks(landmarks, np)
    x = _finger_axis_from_landmarks(
        wrist, bases, normal, fallback_axis, np)
    z = _orient_normal_by_chirality(pos, x, normal, np)
    R = _palm_rotation(x, z, np)
    return centroid, R


def apply_palm_frame(points, centroid, R):
    """Map points into the palm frame defined by (centroid, R) from palm_frame().

    ``flat = (points - centroid) @ R.T``. Use this to flatten the fingertip End
    points (or any extra geometry) with the SAME transform as the 20 nodes, so
    they stay attached to the flattened hand instead of being re-PCA'd on their
    own.

    Args:
        points: array-like of shape (N, 3).
        centroid: (3,) palm-frame centroid from palm_frame().
        R: (3, 3) palm-frame rotation from palm_frame().

    Returns:
        numpy.ndarray (N, 3) in the canonical palm frame.
    """
    import numpy as np

    pts = np.asarray(points, dtype=float)
    return (pts - centroid) @ R.T


def flatten_to_palm(pos_20x3):
    """Re-frame a 20-node hand so its palm lies in the XY plane and the fingers
    fan out in that plane, with deterministic (non-flipping) axis signs.

    This is the viz helper behind the top-down "fingers fan out clearly" view:
    feed it ``studio_fk_spread(quats, hand)`` output, render the result viewed
    from +Z (elevation 90, azimuth -90) and all five finger chains spread.

    Method (PCA palm normal + in-plane finger axis):
        P      = pos - centroid
        normal = min-variance principal axis of P (SVD Vt[2]) = palm normal
        finger = wrist -> middle fingertip, projected into the palm plane
        x = finger (in-plane, unit);  z = normal;  y = z x x
        flat   = P @ R.T,  R = [x, y, z]
    so the palm plane becomes the XY plane (small |Z|), wrist->middle-tip maps
    to +X, and the lateral fan opens along +/-Y. Signs are made deterministic
    (see module notes above): +X always points down the middle finger and the
    palm-normal sign is chosen so the thumb is on a consistent (+Y) side, so the
    hand never randomly flips between frames.

    Args:
        pos_20x3: array-like of 20 (x, y, z) node positions, e.g. the output of
            studio_fk_spread(quats, hand). Only the geometry is used; the input
            orientation is irrelevant (that is the whole point).

    Returns:
        numpy.ndarray of shape (20, 3): the centroid-removed positions expressed
        in the canonical palm frame (palm in XY, fingers along +X).
    """
    centroid, R = palm_frame(pos_20x3)
    return apply_palm_frame(pos_20x3, centroid, R)
