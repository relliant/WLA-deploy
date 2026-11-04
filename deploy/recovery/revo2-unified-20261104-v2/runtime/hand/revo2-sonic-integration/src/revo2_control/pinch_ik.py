"""Pinch IK: make the robot thumb tip reach the index/middle fingertips in the
preview by matching RELATIVE tip vectors (thumb->index, thumb->middle) to the
glove's, over 4 robot DOF, via numeric-Jacobian Gauss-Newton.

WHY relative vectors, not absolute positions (see spec 2026-07-02-pinch-ik):
Revo2's index/middle have 1 DOF each (tip locked to a 1-D curve), thumb 2 DOF,
so arbitrary 3D tip IK is unsolvable. Matching the thumb->finger VECTOR only
constrains relative closure, which the combined DOF can satisfy — and it's
exactly what "pinch" needs. Regularized toward the existing per-joint solve and
soft-blended by glove fingertip distance so an open hand is untouched.

Pure geometry + numpy; no SDK/serial. The solver re-inits from q_curl each
frame (warm-start deferred -- see pinch_blend, final-review Issue 3).
"""
from __future__ import annotations

from typing import Dict, Tuple

import numpy as np

from .glove_fk import studio_bone_fk_tips
from .hand_calibration_pinch import default_pinch_scale
from .revo2_urdf import revo2_fk
from .virdyn import _all_node_quats

# distal mimic multipliers from the URDF <mimic multiplier=...>
_THUMB_DISTAL_MULT = 1.0
_FINGER_DISTAL_MULT = 1.155


def SOLVED_JOINTS(side: str) -> Tuple[str, str, str, str]:
    return (
        f"{side}_thumb_metacarpal_joint",
        f"{side}_thumb_proximal_joint",
        f"{side}_index_proximal_joint",
        f"{side}_middle_proximal_joint",
    )


def _angle_dict(q4: np.ndarray, side: str) -> Dict[str, float]:
    """Full joint-angle dict for revo2_fk from the 4 solved angles, including
    the mimic'd distal joints (revo2_fk does NOT apply mimic itself)."""
    mc, tp, ip, mp = (float(q4[0]), float(q4[1]), float(q4[2]), float(q4[3]))
    return {
        f"{side}_thumb_metacarpal_joint": mc,
        f"{side}_thumb_proximal_joint": tp,
        f"{side}_thumb_distal_joint": tp * _THUMB_DISTAL_MULT,
        f"{side}_index_proximal_joint": ip,
        f"{side}_index_distal_joint": ip * _FINGER_DISTAL_MULT,
        f"{side}_middle_proximal_joint": mp,
        f"{side}_middle_distal_joint": mp * _FINGER_DISTAL_MULT,
    }


def robot_pinch_vectors(tree, q4: np.ndarray, side: str
                        ) -> Tuple[np.ndarray, np.ndarray]:
    """(v_TI, v_TM) = (index_tip - thumb_tip, middle_tip - thumb_tip) in the
    robot base frame, for the 4 solved angles q4 (SOLVED_JOINTS order)."""
    fk = revo2_fk(tree, _angle_dict(q4, side))
    thumb = np.asarray(fk[f"{side}_thumb_tip_link"][0], dtype=float)
    index = np.asarray(fk[f"{side}_index_tip_link"][0], dtype=float)
    middle = np.asarray(fk[f"{side}_middle_tip_link"][0], dtype=float)
    return index - thumb, middle - thumb


def _residual(tree, q, target_TI, target_TM, q_curl, side, sqrt_lam):
    v_TI, v_TM = robot_pinch_vectors(tree, q, side)
    return np.concatenate([
        v_TI - target_TI,
        v_TM - target_TM,
        sqrt_lam * (q - q_curl),
    ])


def solve_pinch_ik(tree, target_TI, target_TM, q_curl, side,
                   n_iter: int = 15, lam: float = 1e-3, limits=None) -> np.ndarray:
    """Gauss-Newton solve for the 4 pinch joints. Returns clamped q (4-vector,
    SOLVED_JOINTS order). q_curl is init + regularization target.

    Defaults n_iter=15, lam=1e-3 are prototype-verified on the real URDF: the
    metacarpal (opposition) axis has a shallow gradient and needs the extra
    iterations + lighter regularization to actually engage."""
    target_TI = np.asarray(target_TI, dtype=float)
    target_TM = np.asarray(target_TM, dtype=float)
    q_curl = np.asarray(q_curl, dtype=float)
    if limits is None:
        names = SOLVED_JOINTS(side)
        lo = np.array([tree.joints[n].lower for n in names], dtype=float)
        hi = np.array([tree.joints[n].upper for n in names], dtype=float)
    else:
        lo, hi = np.asarray(limits[0], float), np.asarray(limits[1], float)
    sqrt_lam = float(np.sqrt(max(lam, 0.0)))
    eps, mu = 1e-4, 1e-6

    q = np.clip(q_curl.copy(), lo, hi)
    best_q = q.copy()
    best_cost = float(np.sum(_residual(tree, q, target_TI, target_TM, q_curl, side, sqrt_lam) ** 2))
    for _ in range(int(n_iter)):
        r = _residual(tree, q, target_TI, target_TM, q_curl, side, sqrt_lam)
        J = np.empty((r.shape[0], 4))
        for k in range(4):
            dq = np.zeros(4); dq[k] = eps
            r_k = _residual(tree, np.clip(q + dq, lo, hi), target_TI, target_TM, q_curl, side, sqrt_lam)
            J[:, k] = (r_k - r) / eps
        H = J.T @ J + mu * np.eye(4)
        try:
            step = np.linalg.solve(H, -J.T @ r)
        except np.linalg.LinAlgError:
            break
        q = np.clip(q + step, lo, hi)
        cost = float(np.sum(_residual(tree, q, target_TI, target_TM, q_curl, side, sqrt_lam) ** 2))
        if cost < best_cost:
            best_cost, best_q = cost, q.copy()
    return best_q


def _tips(frame, side):
    quats = _all_node_quats(frame)
    tips = studio_bone_fk_tips(quats, side)
    T = np.asarray(tips[0], float); I = np.asarray(tips[1], float); M = np.asarray(tips[2], float)
    return T, I, M


def _radial_target(v: np.ndarray, scale: float, contact_d: float) -> np.ndarray:
    """AFFINE target: subtract the contact distance RADIALLY, then scale.

    target = scale * v * max(0, (|v| - contact_d)) / |v|

    At |v| == contact_d the target is 0 (robot tips should touch); for
    |v| > contact_d it points outward with the scaled residual gap. With
    contact_d == 0 (uncalibrated) this reduces to the old ``scale * v``.
    Without this the target magnitude at the calibrated pinch pose was a
    constant (scale * pinch_ref_d) that could never approach 0 -- the
    per-user pinch_ref_d cancelled out, so contact was mathematically
    unreachable (see final-review Issue 1)."""
    d = float(np.linalg.norm(v))
    if d <= 1e-9:
        return scale * v
    return scale * v * (max(0.0, d - contact_d) / d)


def glove_pinch_targets(frame, side, scale: float, contact_d: float = 0.0):
    T, I, M = _tips(frame, side)
    return (_radial_target(I - T, scale, contact_d),
            _radial_target(M - T, scale, contact_d))


def glove_pinch_distances(frame, side):
    T, I, M = _tips(frame, side)
    return float(np.linalg.norm(I - T)), float(np.linalg.norm(M - T))


def pinch_weight(d: float, d_near: float, d_far: float) -> float:
    if d_far <= d_near:
        return 1.0 if d <= d_near else 0.0
    t = (d_far - d) / (d_far - d_near)
    if t <= 0.0:
        return 0.0
    if t >= 1.0:
        return 1.0
    return float(t * t * (3.0 - 2.0 * t))


_PINCH_D_NEAR_DEFAULT = 0.03
_PINCH_D_BAND = 0.05
_TREE_CACHE: Dict[str, object] = {}


def _get_tree(tree, side):
    if tree is not None:
        return tree
    if side not in _TREE_CACHE:
        from .revo2_urdf import parse_revo2_urdf, default_urdf_path
        _TREE_CACHE[side] = parse_revo2_urdf(default_urdf_path(side), side)
    return _TREE_CACHE[side]


def pinch_blend(frame, tree, side, q_curl4, calibration=None,
                d_near=None, d_far=None):
    """Run pinch IK and blend with q_curl4 by glove fingertip distance.
    Returns (q_blended4, w_TI, w_TM).

    NOTE (final-review Issue 3): warm-start from the previous frame's solve
    was deferred -- the solver is re-initialised from q_curl4 each frame,
    which is smooth enough as an init. The dead ``prev_q``/``q_init`` plumbing
    was removed. Revisit if Task 7 shows jitter."""
    q_curl4 = np.asarray(q_curl4, float)
    tree = _get_tree(tree, side)
    _has_pinch = (calibration is not None
                  and getattr(calibration, "has_pinch", False)
                  and getattr(calibration, "pinch_ref_d", 0.0) > 1e-6)
    scale = calibration.pinch_scale() if (calibration is not None and hasattr(calibration, "pinch_scale")) else default_pinch_scale()
    # AFFINE mapping (Issue 1): when the user has calibrated a pinch, subtract
    # their contact distance so a real pinch drives the target toward 0
    # (contact). Uncalibrated -> contact_d=0 preserves the old scale*v target.
    contact_d = calibration.pinch_ref_d if _has_pinch else 0.0
    d_TI, d_TM = glove_pinch_distances(frame, side)
    if d_near is None:
        d_near = (calibration.pinch_ref_d if _has_pinch else _PINCH_D_NEAR_DEFAULT)
    if d_far is None:
        d_far = d_near + _PINCH_D_BAND
    w_TI = pinch_weight(d_TI, d_near, d_far)
    w_TM = pinch_weight(d_TM, d_near, d_far)
    if w_TI <= 0.0 and w_TM <= 0.0:
        return q_curl4.copy(), 0.0, 0.0
    tgt_TI, tgt_TM = glove_pinch_targets(frame, side, scale, contact_d=contact_d)
    q_ik = solve_pinch_ik(tree, tgt_TI, tgt_TM, q_curl4, side, n_iter=15)
    # per-joint blend: [thumb_mc, thumb_prox, index_prox, middle_prox]
    w_thumb = max(w_TI, w_TM)
    w = np.array([w_thumb, w_thumb, w_TI, w_TM])
    q_b = (1.0 - w) * q_curl4 + w * q_ik
    return q_b, w_TI, w_TM
