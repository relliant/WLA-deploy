"""Map Revo2 touch/load observations into visual force cues.

The GUI layer should not decide how raw touch, pressure, ArrayPressure, and
current readings become "force is obvious on screen". This module produces a
small, Qt-free visual model that tests can cover without pyqtgraph.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

from .hand import HandObservation


FINGER_VISUAL_ORDER = ("Thumb", "Index", "Middle", "Ring", "Pinky", "Palm")
FINGER_LABEL_ZH = {
    "Thumb": "拇指",
    "Index": "食指",
    "Middle": "中指",
    "Ring": "无名指",
    "Pinky": "小指",
    "Palm": "掌心",
}

_CURRENT_BY_NAME = {
    "Thumb": (0, 1),
    "Index": (2,),
    "Middle": (3,),
    "Ring": (4,),
    "Pinky": (5,),
}


@dataclass(frozen=True)
class ForceVisual:
    """One finger/palm visual cue for the Revo2 force overlay."""

    name: str
    intensity: float
    rgba: Tuple[float, float, float, float]
    size_px: float
    has_contact: bool
    force_vector: Optional[Tuple[float, float, float]] = None


def _clamp01(value: float) -> float:
    if value < 0.0:
        return 0.0
    if value > 1.0:
        return 1.0
    return float(value)


def _blend(a, b, t: float):
    return tuple(a[i] * (1.0 - t) + b[i] * t for i in range(len(a)))


def _heat_color(intensity: float) -> Tuple[float, float, float, float]:
    t = _clamp01(intensity)
    cyan = (0.0, 0.85, 1.0)
    yellow = (1.0, 0.92, 0.05)
    red = (1.0, 0.12, 0.02)
    if t < 0.5:
        rgb = _blend(cyan, yellow, t / 0.5)
    else:
        rgb = _blend(yellow, red, (t - 0.5) / 0.5)
    return (float(rgb[0]), float(rgb[1]), float(rgb[2]), 0.22 + 0.78 * t)


def _size_px(intensity: float) -> float:
    return 6.0 + 32.0 * math.sqrt(_clamp01(intensity))


def _touch_scores(obs: HandObservation) -> Dict[str, float]:
    out: Dict[str, float] = {}
    if obs.touch is None:
        return out
    for finger in obs.touch.fingers:
        raw = finger.normal_total + finger.tangential_total
        raw += finger.proximity_max * 0.15
        out[finger.name] = _clamp01(raw / 1200.0)
    return out


def _pressure_scores(obs: HandObservation) -> Dict[str, float]:
    out: Dict[str, float] = {}
    if obs.pressure_touch is None:
        return out
    for part in obs.pressure_touch.parts:
        out[part.name] = _clamp01(abs(float(part.summary_mn)) / 2000.0)
    return out


def _array_scores(obs: HandObservation):
    scores: Dict[str, float] = {}
    vectors: Dict[str, Tuple[float, float, float]] = {}
    if obs.array_pressure is None:
        return scores, vectors
    for finger in obs.array_pressure.fingers:
        vec = (float(finger.fx_n), float(finger.fy_n), float(finger.fz_n))
        mag = math.sqrt(vec[0] * vec[0] + vec[1] * vec[1] + vec[2] * vec[2])
        scores[finger.name] = _clamp01(mag / 8.0)
        if mag > 0.05:
            vectors[finger.name] = vec
    return scores, vectors


def _current_scores(obs: HandObservation) -> Dict[str, float]:
    out: Dict[str, float] = {}
    if obs.state is None:
        return out
    currents = list(obs.state.currents)
    for name, indexes in _CURRENT_BY_NAME.items():
        vals = [abs(float(currents[i])) for i in indexes if i < len(currents)]
        if vals:
            out[name] = _clamp01(max(vals) / 600.0)
    return out


def force_visuals_from_observation(
        obs: Optional[HandObservation]) -> List[ForceVisual]:
    """Return one force visual per finger/palm with normalized intensity.

    Intensity is the strongest available evidence from current, capacitive
    touch, pressure summary, or ArrayPressure magnitude. The visual layer uses
    this to draw heat points and tint meshes.
    """
    if obs is None:
        return []
    touch = _touch_scores(obs)
    pressure = _pressure_scores(obs)
    array_scores, vectors = _array_scores(obs)
    current = _current_scores(obs)
    visuals: List[ForceVisual] = []
    for name in FINGER_VISUAL_ORDER:
        intensity = max(
            touch.get(name, 0.0),
            pressure.get(name, 0.0),
            array_scores.get(name, 0.0),
            current.get(name, 0.0),
        )
        visuals.append(ForceVisual(
            name=name,
            intensity=intensity,
            rgba=_heat_color(intensity),
            size_px=_size_px(intensity),
            has_contact=intensity >= 0.04,
            force_vector=vectors.get(name),
        ))
    return visuals


def format_force_visual_status(obs: Optional[HandObservation]) -> str:
    """Short word-based HUD status for the visual force layer."""
    visuals = [v for v in force_visuals_from_observation(obs) if v.has_contact]
    if not visuals:
        return "力可视化: 无接触 | 热点=接触 颜色=蓝/黄/红 箭头=方向"
    visuals.sort(key=lambda v: v.intensity, reverse=True)
    top = visuals[0]
    if top.intensity >= 0.75:
        level = "重压"
    elif top.intensity >= 0.35:
        level = "受力"
    else:
        level = "轻触"
    names = " ".join(FINGER_LABEL_ZH.get(v.name, v.name) for v in visuals[:3])
    arrow = " | 3D力箭头" if any(v.force_vector is not None for v in visuals) else ""
    return "力可视化: {} {}".format(level, names) + arrow
