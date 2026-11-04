"""Canonical glove hand landmarks.

This module is the single geometry boundary between raw Virdyn/mHand glove
frames and downstream visualization/retargeting code.  It keeps the complete
3D hand shape as landmarks and vectors; it deliberately does not collapse the
thumb into Revo2's low-DoF ``Thumb``/``ThumbAux`` channels.
"""
from __future__ import annotations

import math
import statistics
from dataclasses import dataclass
from typing import Dict, Iterable, Mapping, Optional, Sequence, Tuple

from .glove_fk import studio_fk_pointline, studio_fk_pointline_tips
from .glove_fk_model import END_OFFSETS_R, REST_LOCAL_OFFSETS_R
from .virdyn import HN, NODES_HAND, _all_node_quats


Vec3 = Tuple[float, float, float]
Quat = Tuple[float, float, float, float]

TIP_NAMES = ("thumb", "index", "middle", "ring", "pinky")
SOURCE_AUTO = "auto"
SOURCE_SDK_POSITION = "sdk-position"
SOURCE_STUDIO_POINTLINE = "studio-pointline"
PALM_BASIS_SOURCE_CANONICAL = "canonical-landmarks"

_PALM_KNUCKLES = (
    HN["IndexFinger"],
    HN["MiddleFinger"],
    HN["RingFinger"],
    HN["PinkyFinger"],
)
_TIP_NODE_IDS = (
    HN["ThumbFinger2"],
    HN["IndexFinger3"],
    HN["MiddleFinger3"],
    HN["RingFinger3"],
    HN["PinkyFinger3"],
)
_HAND_CHAINS = (
    (HN["Hand"], HN["ThumbFinger"], HN["ThumbFinger1"], HN["ThumbFinger2"]),
    (HN["Hand"], HN["IndexFinger"], HN["IndexFinger1"], HN["IndexFinger2"], HN["IndexFinger3"]),
    (HN["Hand"], HN["MiddleFinger"], HN["MiddleFinger1"], HN["MiddleFinger2"], HN["MiddleFinger3"]),
    (HN["Hand"], HN["RingFinger"], HN["RingFinger1"], HN["RingFinger2"], HN["RingFinger3"]),
    (HN["Hand"], HN["PinkyFinger"], HN["PinkyFinger1"], HN["PinkyFinger2"], HN["PinkyFinger3"]),
)
_SDK_MIN_CHAIN_SEGMENT_M = 0.005
# The mHand SDK terminal node is a fitted landmark, not the physical fingertip.
# Real captures can legitimately compress its final segment below 5 mm (most
# often pinky nodes 18 -> 19).  Keep a smaller non-zero guard here so collapsed
# startup buffers are still rejected without turning a normal curl into a
# source outage.
_SDK_MIN_TERMINAL_SEGMENT_M = 0.001


@dataclass(frozen=True)
class PalmFrame:
    """Palm coordinate frame derived only from wrist + four long-finger roots."""

    origin: Vec3
    up: Vec3
    lateral: Vec3
    normal: Vec3
    rms_coplanarity_err: float


@dataclass(frozen=True)
class GloveLandmarks:
    """One canonical human-hand landmark snapshot."""

    side: str
    source: str
    nodes_world: Tuple[Vec3, ...]
    tips_world: Tuple[Vec3, ...]
    palm: PalmFrame
    nodes_palm: Tuple[Vec3, ...]
    tips_palm: Tuple[Vec3, ...]
    hand_scale_m: float
    joints: Mapping[str, Vec3]
    vectors: Mapping[str, Vec3]
    distances: Mapping[str, float]
    quality: Mapping[str, object]


def _as_vec3(v: Iterable[float]) -> Vec3:
    x, y, z = v
    return (float(x), float(y), float(z))


def _sub(a: Vec3, b: Vec3) -> Vec3:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _dot(a: Vec3, b: Vec3) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _cross(a: Vec3, b: Vec3) -> Vec3:
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def _norm(v: Vec3) -> float:
    return math.sqrt(_dot(v, v))


def _unit(v: Vec3, fallback: Vec3) -> Vec3:
    n = _norm(v)
    if n < 1e-12:
        return fallback
    return (v[0] / n, v[1] / n, v[2] / n)


def _distance(a: Vec3, b: Vec3) -> float:
    return _norm(_sub(a, b))


def _studio_terminal_ratio(last_node: int) -> float:
    segment = _norm(_as_vec3(REST_LOCAL_OFFSETS_R[last_node]))
    terminal = _norm(_as_vec3(END_OFFSETS_R[last_node]))
    if segment <= 1e-12:
        raise ValueError(f"invalid Studio terminal segment for node {last_node}")
    return terminal / segment


# SDK position[20][3] exposes the 20 bone nodes but not Studio's five End
# landmarks.  Estimate the skin-side tip by extending the observed final bone
# direction with ratios derived from the authoritative Studio prefab.  Norms
# are mirror invariant, so the same tuple applies to both hands.
SDK_TIP_EXTRAPOLATION_RATIOS = tuple(
    _studio_terminal_ratio(last) for last in _TIP_NODE_IDS
)


def extrapolated_sdk_tips(
    nodes: Sequence[Sequence[float]],
    *,
    ratios: Sequence[float] = SDK_TIP_EXTRAPOLATION_RATIOS,
) -> Tuple[Vec3, ...]:
    """Estimate five SDK skin tips from terminal bone directions.

    A degenerate terminal segment is returned unchanged instead of producing a
    NaN.  Normal landmark construction rejects such SDK geometry and falls back
    to quaternion FK; the no-op branch keeps this standalone diagnostic helper
    finite and deterministic.
    """
    if len(nodes) != NODES_HAND:
        raise ValueError(f"expected {NODES_HAND} SDK nodes, got {len(nodes)}")
    if len(ratios) != len(_TIP_NODE_IDS):
        raise ValueError(f"expected {len(_TIP_NODE_IDS)} tip ratios")

    points = tuple(_as_vec3(p) for p in nodes)
    if not all(math.isfinite(value) for point in points for value in point):
        raise ValueError("SDK tip extrapolation requires finite nodes")
    ratio_values = tuple(float(ratio) for ratio in ratios)
    if not all(math.isfinite(ratio) and ratio >= 0.0
               for ratio in ratio_values):
        raise ValueError("SDK tip extrapolation requires finite nonnegative ratios")
    tips = []
    for last, r in zip(_TIP_NODE_IDS, ratio_values):
        previous = last - 1
        direction = _sub(points[last], points[previous])
        if _norm(direction) <= 1e-12:
            tips.append(points[last])
            continue
        tips.append((
            points[last][0] + r * direction[0],
            points[last][1] + r * direction[1],
            points[last][2] + r * direction[2],
        ))
    return tuple(tips)


def hand_scale_m(
    nodes: Sequence[Sequence[float]],
    tips: Sequence[Sequence[float]],
) -> float:
    """Stable hand scale: median wrist-to-skin-tip long-finger chain length."""
    if len(nodes) != NODES_HAND or len(tips) != len(TIP_NAMES):
        raise ValueError("hand scale requires nodes[20] and tips[5]")
    node_points = tuple(_as_vec3(p) for p in nodes)
    tip_points = tuple(_as_vec3(p) for p in tips)
    lengths = []
    for tip_index, chain in enumerate(_HAND_CHAINS[1:], start=1):
        length = sum(
            _distance(node_points[parent], node_points[child])
            for parent, child in zip(chain, chain[1:])
        )
        length += _distance(node_points[chain[-1]], tip_points[tip_index])
        if not math.isfinite(length) or length <= 1e-12:
            raise ValueError("invalid long-finger chain length")
        lengths.append(length)
    return float(statistics.median(lengths))


def normalized_tip_delta(landmarks: GloveLandmarks, finger: str) -> Vec3:
    """Palm-frame ``thumb -> finger`` skin-tip vector divided by hand scale."""
    if finger not in TIP_NAMES[1:]:
        raise ValueError(
            f"finger must be one of {TIP_NAMES[1:]}, got {finger!r}")
    scale = float(landmarks.hand_scale_m)
    if not math.isfinite(scale) or scale <= 1e-12:
        raise ValueError("landmark hand scale is invalid")
    index = TIP_NAMES.index(finger)
    delta = _sub(landmarks.tips_palm[index], landmarks.tips_palm[0])
    return (delta[0] / scale, delta[1] / scale, delta[2] / scale)


def _coplanarity_rms(points: Sequence[Vec3], normal: Vec3) -> float:
    cx = sum(p[0] for p in points) / len(points)
    cy = sum(p[1] for p in points) / len(points)
    cz = sum(p[2] for p in points) / len(points)
    center = (cx, cy, cz)
    err2 = 0.0
    for p in points:
        d = _dot(_sub(p, center), normal)
        err2 += d * d
    return math.sqrt(err2 / len(points))


def _palm_frame(nodes_world: Sequence[Vec3], side: str) -> PalmFrame:
    wrist = nodes_world[HN["Hand"]]
    knuckles = [nodes_world[i] for i in _PALM_KNUCKLES]

    mean = (
        sum(p[0] for p in knuckles) / len(knuckles),
        sum(p[1] for p in knuckles) / len(knuckles),
        sum(p[2] for p in knuckles) / len(knuckles),
    )
    up = _unit(_sub(mean, wrist), (1.0, 0.0, 0.0))

    lateral_raw = _sub(nodes_world[HN["PinkyFinger"]],
                       nodes_world[HN["IndexFinger"]])
    lateral_proj = (
        lateral_raw[0] - _dot(lateral_raw, up) * up[0],
        lateral_raw[1] - _dot(lateral_raw, up) * up[1],
        lateral_raw[2] - _dot(lateral_raw, up) * up[2],
    )
    lateral = _unit(lateral_proj, (0.0, 1.0, 0.0))

    normal = _unit(_cross(up, lateral), (0.0, 0.0, 1.0))
    if side == "left":
        normal = (-normal[0], -normal[1], -normal[2])

    return PalmFrame(
        origin=wrist,
        up=up,
        lateral=lateral,
        normal=normal,
        rms_coplanarity_err=float(_coplanarity_rms([wrist] + knuckles, normal)),
    )


def _to_palm(point: Vec3, palm: PalmFrame) -> Vec3:
    v = _sub(point, palm.origin)
    return (_dot(v, palm.up), _dot(v, palm.lateral), _dot(v, palm.normal))


def _sensor_states_from_frame(frame) -> Optional[Tuple[int, ...]]:
    raw = getattr(frame, "sensorState", None)
    if raw is not None:
        return tuple(int(raw[i]) for i in range(NODES_HAND))
    states = getattr(frame, "sensor_states", None)
    if states is not None:
        return tuple(int(v) for v in states)
    return None


def _raw_sdk_positions_from_frame(frame):
    positions = getattr(frame, "positions", None)
    if positions is None:
        positions = getattr(frame, "position", None)
    return positions


def _coerce_sdk_position_nodes(positions) -> Optional[Tuple[Vec3, ...]]:
    if positions is None:
        return None
    try:
        if len(positions) != NODES_HAND:
            return None
    except TypeError:
        return None
    nodes = []
    try:
        for p in positions:
            x, y, z = p
            v = (float(x), float(y), float(z))
            if not all(math.isfinite(c) for c in v):
                return None
            nodes.append(v)
    except (TypeError, ValueError):
        return None
    out = tuple(nodes)
    if not _sdk_position_hand_geometry_ok(out):
        return None
    return out


def _sdk_position_hand_geometry_ok(nodes: Sequence[Vec3]) -> bool:
    for chain in _HAND_CHAINS:
        for parent, child in zip(chain, chain[1:]):
            minimum = (
                _SDK_MIN_TERMINAL_SEGMENT_M
                if child in _TIP_NODE_IDS
                else _SDK_MIN_CHAIN_SEGMENT_M
            )
            if _distance(nodes[parent], nodes[child]) <= minimum:
                return False
    return True


def sdk_position_nodes_from_frame(frame) -> Optional[Tuple[Vec3, ...]]:
    """Return valid SDK position[20][3] nodes from a frame, else ``None``.

    Replay frames store six Revo2 command positions in ``.positions``; degenerate
    all-zero SDK buffers are also possible during startup. Both are rejected here
    so ``auto`` can safely fall back to quaternion FK.
    """
    return _coerce_sdk_position_nodes(_raw_sdk_positions_from_frame(frame))


def _normalize_quats(quats: Sequence[Sequence[float]]) -> Tuple[Quat, ...]:
    if len(quats) != NODES_HAND:
        raise ValueError(f"expected {NODES_HAND} glove quaternions, got {len(quats)}")
    return tuple(
        (float(q[0]), float(q[1]), float(q[2]), float(q[3]))
        for q in quats
    )


def _quality(nodes_world: Sequence[Vec3],
             tips_world: Sequence[Vec3],
             sensor_states: Optional[Sequence[int]],
             *,
             tips_estimated: bool,
             scale_m: float) -> Dict[str, object]:
    thumb_segments = (
        _distance(nodes_world[HN["Hand"]], nodes_world[HN["ThumbFinger"]]),
        _distance(nodes_world[HN["ThumbFinger"]],
                  nodes_world[HN["ThumbFinger1"]]),
        _distance(nodes_world[HN["ThumbFinger1"]],
                  nodes_world[HN["ThumbFinger2"]]),
        _distance(nodes_world[HN["ThumbFinger2"]], tips_world[0]),
    )
    finite = all(math.isfinite(v) for seg in thumb_segments for v in (seg,))
    chain_segments = thumb_segments[:3]
    tip_segment = thumb_segments[3]
    thumb_chain_ok = (
        finite
        and all(seg > 0.005 for seg in chain_segments)
        and tip_segment > 0.005
    )

    thumb_base_state = None
    thumb_base_reliable = None
    if sensor_states is not None and len(sensor_states) > HN["ThumbFinger"]:
        thumb_base_state = int(sensor_states[HN["ThumbFinger"]])
        thumb_base_reliable = thumb_base_state != 0

    return {
        "source_ok": True,
        "thumb_chain_ok": bool(thumb_chain_ok),
        "thumb_segment_lengths_m": thumb_segments,
        "thumb_base_sensor_state": thumb_base_state,
        "thumb_base_sensor_reliable": thumb_base_reliable,
        "tips_estimated": bool(tips_estimated),
        "tip_model": (
            "studio-terminal-ratio-v1" if tips_estimated
            else "studio-end-offset"),
        "hand_scale_m": float(scale_m),
    }


def _build_landmarks(
    nodes: Sequence[Vec3],
    tips: Sequence[Vec3],
    *,
    side: str,
    source: str,
    sensor_states: Optional[Sequence[int]] = None,
) -> GloveLandmarks:
    palm = _palm_frame(nodes, side)
    nodes_palm = tuple(_to_palm(p, palm) for p in nodes)
    tips_palm = tuple(_to_palm(p, palm) for p in tips)
    scale_m = hand_scale_m(nodes, tips)

    return GloveLandmarks(
        side=side,
        source=source,
        nodes_world=tuple(nodes),
        tips_world=tuple(tips),
        palm=palm,
        nodes_palm=nodes_palm,
        tips_palm=tips_palm,
        hand_scale_m=scale_m,
        joints=_joints(nodes, tips),
        vectors=_vectors(nodes, tips, palm),
        distances=_distances(nodes, tips),
        quality=_quality(
            nodes, tips, sensor_states,
            tips_estimated=(source == SOURCE_SDK_POSITION),
            scale_m=scale_m),
    )


def _joints(nodes_world: Sequence[Vec3], tips_world: Sequence[Vec3]) -> Dict[str, Vec3]:
    return {
        "wrist": nodes_world[HN["Hand"]],
        "thumb_mcp": nodes_world[HN["ThumbFinger"]],
        "thumb_pip": nodes_world[HN["ThumbFinger1"]],
        "thumb_dip": nodes_world[HN["ThumbFinger2"]],
        "thumb_tip": tips_world[0],
        "index_mcp": nodes_world[HN["IndexFinger"]],
        "index_pip": nodes_world[HN["IndexFinger1"]],
        "index_dip": nodes_world[HN["IndexFinger2"]],
        "index_tip": tips_world[1],
        "middle_mcp": nodes_world[HN["MiddleFinger"]],
        "middle_pip": nodes_world[HN["MiddleFinger1"]],
        "middle_dip": nodes_world[HN["MiddleFinger2"]],
        "middle_tip": tips_world[2],
        "ring_mcp": nodes_world[HN["RingFinger"]],
        "ring_pip": nodes_world[HN["RingFinger1"]],
        "ring_dip": nodes_world[HN["RingFinger2"]],
        "ring_tip": tips_world[3],
        "pinky_mcp": nodes_world[HN["PinkyFinger"]],
        "pinky_pip": nodes_world[HN["PinkyFinger1"]],
        "pinky_dip": nodes_world[HN["PinkyFinger2"]],
        "pinky_tip": tips_world[4],
    }


def _vectors(nodes_world: Sequence[Vec3],
             tips_world: Sequence[Vec3],
             palm: PalmFrame) -> Dict[str, Vec3]:
    wrist = nodes_world[HN["Hand"]]
    thumb_tip = tips_world[0]
    out = {
        "thumb_tip_from_wrist_world": _sub(thumb_tip, wrist),
        "thumb_tip_from_wrist_palm": _to_palm(thumb_tip, palm),
    }
    thumb_palm = _to_palm(thumb_tip, palm)
    for index, finger in enumerate(TIP_NAMES[1:], start=1):
        tip = tips_world[index]
        tip_palm = _to_palm(tip, palm)
        out[f"thumb_{finger}_tip_delta_world"] = _sub(tip, thumb_tip)
        out[f"thumb_{finger}_tip_delta_palm"] = _sub(tip_palm, thumb_palm)
        out[f"{finger}_tip_from_wrist_palm"] = tip_palm
    return out


def _distances(nodes_world: Sequence[Vec3],
               tips_world: Sequence[Vec3]) -> Dict[str, float]:
    wrist = nodes_world[HN["Hand"]]
    return {
        "thumb_wrist_tip_m": _distance(tips_world[0], wrist),
        "thumb_index_tip_m": _distance(tips_world[0], tips_world[1]),
        "thumb_middle_tip_m": _distance(tips_world[0], tips_world[2]),
        "thumb_ring_tip_m": _distance(tips_world[0], tips_world[3]),
        "thumb_pinky_tip_m": _distance(tips_world[0], tips_world[4]),
    }


def landmarks_from_quats(
    quats: Sequence[Sequence[float]],
    *,
    side: str = "right",
    sensor_states: Optional[Sequence[int]] = None,
    source: str = SOURCE_STUDIO_POINTLINE,
) -> GloveLandmarks:
    """Build canonical landmarks from one 20-quaternion glove sample."""
    if source != SOURCE_STUDIO_POINTLINE:
        raise ValueError(f"unsupported landmark source {source!r}")
    if side not in ("right", "left"):
        raise ValueError(f"side must be 'right' or 'left', got {side!r}")

    q = _normalize_quats(quats)
    nodes = tuple(_as_vec3(p) for p in studio_fk_pointline(q, side))
    tips = tuple(_as_vec3(p) for p in studio_fk_pointline_tips(q, side))
    return _build_landmarks(
        nodes, tips, side=side, source=source,
        sensor_states=sensor_states,
    )


def landmarks_from_sdk_positions(
    positions: Sequence[Sequence[float]],
    *,
    side: str = "right",
    sensor_states: Optional[Sequence[int]] = None,
) -> GloveLandmarks:
    """Build canonical landmarks directly from SDK position[20][3] nodes."""
    if side not in ("right", "left"):
        raise ValueError(f"side must be 'right' or 'left', got {side!r}")
    nodes = _coerce_sdk_position_nodes(positions)
    if nodes is None:
        raise ValueError("SDK position source requires valid position[20][3]")
    tips = extrapolated_sdk_tips(nodes)
    return _build_landmarks(
        nodes, tips, side=side, source=SOURCE_SDK_POSITION,
        sensor_states=sensor_states,
    )


def landmarks_from_frame(
    frame,
    *,
    side: str = "right",
    source: str = SOURCE_AUTO,
) -> GloveLandmarks:
    """Build canonical landmarks from a GloveFrame or raw GloveMocapData."""
    sensor_states = _sensor_states_from_frame(frame)
    if source == SOURCE_AUTO:
        nodes = sdk_position_nodes_from_frame(frame)
        if nodes is not None:
            return landmarks_from_sdk_positions(
                nodes, side=side, sensor_states=sensor_states)
        source = SOURCE_STUDIO_POINTLINE
    if source == SOURCE_SDK_POSITION:
        return landmarks_from_sdk_positions(
            _raw_sdk_positions_from_frame(frame),
            side=side,
            sensor_states=sensor_states,
        )
    return landmarks_from_quats(
        _all_node_quats(frame),
        side=side,
        sensor_states=sensor_states,
        source=source,
    )
