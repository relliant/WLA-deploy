"""Point-line glove skeleton rendering and FK helpers for glove_viz."""

import numpy as np

import pyqtgraph.opengl as gl

from revo2_control.glove_skeleton import SKELETON_EDGES
from revo2_control.glove_landmarks import (
    SOURCE_AUTO,
    SOURCE_SDK_POSITION,
    SOURCE_STUDIO_POINTLINE,
    landmarks_from_frame,
    sdk_position_nodes_from_frame,
)
from revo2_control.glove_fk import (
    studio_fk_exact,
    studio_fk_exact_tips,
)
from revo2_control.glove_fk import (
    studio_bone_fk_articulated,
    studio_bone_fk_articulated_tips,
)
from revo2_control.quat import normalize, conjugate, multiply
from revo2_control.virdyn import NODES_HAND


try:
    from revo2_control.glove_fk import studio_fk_spread
    _HAVE_SPREAD = True
except ImportError:  # pragma: no cover - fall back to exact FK
    studio_fk_spread = None
    _HAVE_SPREAD = False

try:
    from revo2_control.glove_fk import palm_frame, apply_palm_frame
    _HAVE_FLATTEN = True
except ImportError:  # pragma: no cover - fall back to un-flattened FK
    palm_frame = apply_palm_frame = None
    _HAVE_FLATTEN = False

try:
    from revo2_control.glove_fk import studio_fk_spread_tips
except ImportError:  # pragma: no cover
    studio_fk_spread_tips = None
try:
    from revo2_control.glove_fk import studio_fk_exact_tips
except ImportError:  # pragma: no cover - tips are optional
    studio_fk_exact_tips = None


SENSOR_COLOR = {
    1: (0.2, 1.0, 0.2, 1.0),
    4: (1.0, 0.85, 0.1, 1.0),
}
DEFAULT_COLOR = (0.6, 0.6, 0.6, 1.0)
TIP_COLOR = (0.9, 0.4, 0.9, 0.9)
VIEW_SCALE = 4.0
HAND_GAP = 0.75

CAM_DEFAULT = dict(distance=4.5, elevation=90, azimuth=0)
CAM_DIST_MIN, CAM_DIST_MAX = 0.4, 8.0
CAM_FOV = 40.0
CAM_STUDIO = dict(distance=4.5, elevation=45, azimuth=90)
STUDIO_C = np.array([[1.0, 0.0, 0.0],
                     [0.0, 0.0, -1.0],
                     [0.0, 1.0, 0.0]])
CAM_FLAT = dict(distance=4.5, elevation=90, azimuth=0)
FOV_STUDIO = 60.0
FOV_FLAT = 40.0
STUDIO_SCALE, STUDIO_GAP = 6.0, 1.4
FLAT_SCALE, FLAT_GAP = 4.0, 0.75

ORIENT_R = np.diag([-1.0, -1.0, 1.0])
ORIENT_L = np.diag([-1.0, 1.0, 1.0])


def _face_forward_quats(quats_wxyz):
    """Express every node quaternion in the wrist-local frame."""
    qw_inv = conjugate(normalize(quats_wxyz[0]))
    return [multiply(qw_inv, q) for q in quats_wxyz]


def fk_nodes(quats_wxyz, hand, face_forward):
    """20 raw FK node positions, with optional wrist-local frame handling."""
    if _HAVE_SPREAD:
        return studio_fk_spread(quats_wxyz, hand, face_forward=face_forward)
    quats = _face_forward_quats(quats_wxyz) if face_forward else quats_wxyz
    return studio_fk_exact(quats, hand)


def fk_tips(quats_wxyz, hand, face_forward):
    """The 5 raw fingertip End points, matching fk_nodes' frame handling."""
    if _HAVE_SPREAD and studio_fk_spread_tips is not None:
        return studio_fk_spread_tips(quats_wxyz, hand,
                                     face_forward=face_forward)
    if studio_fk_exact_tips is None:
        return None
    quats = _face_forward_quats(quats_wxyz) if face_forward else quats_wxyz
    return studio_fk_exact_tips(quats, hand)


def fk_hand(quats_wxyz, hand, flatten):
    """Return ``(nodes_20x3, tips_5x3_or_None)`` ready for the view."""
    ff = True if flatten else False
    nodes = fk_nodes(quats_wxyz, hand, face_forward=ff)
    tips = fk_tips(quats_wxyz, hand, face_forward=ff)
    if flatten and _HAVE_FLATTEN:
        centroid, R = palm_frame(nodes)
        nodes = apply_palm_frame(nodes, centroid, R)
        if tips is not None:
            tips = apply_palm_frame(tips, centroid, R)
    return nodes, tips


class HandSkeleton:
    """One hand's scatter + bone lines + fingertip points."""

    RENDER_MODE_AUTO = "auto"
    RENDER_MODE_SDK_POSITION = "sdk_position"
    RENDER_MODE_POINTLINE = "pointline"
    RENDER_MODE_ARTICULATED = "articulated"
    RENDER_MODES = (
        RENDER_MODE_AUTO,
        RENDER_MODE_SDK_POSITION,
        RENDER_MODE_POINTLINE,
        RENDER_MODE_ARTICULATED,
    )
    render_mode = RENDER_MODE_AUTO

    def __init__(self, view, hand, x_shift, line_color):
        self._hand = hand
        self._xshift = x_shift
        self._scale = VIEW_SCALE
        self._shift_axis = 1
        self._orient = ORIENT_R if hand == "right" else ORIENT_L
        self._line_color = line_color
        self.scatter = gl.GLScatterPlotItem(
            pos=np.zeros((NODES_HAND, 3)), size=12, pxMode=True)
        view.addItem(self.scatter)
        self.bones = []
        for _ in SKELETON_EDGES:
            ln = gl.GLLinePlotItem(width=2.5, antialias=True)
            view.addItem(ln)
            self.bones.append(ln)
        self.tips = None
        if studio_fk_exact_tips is not None:
            self.tips = gl.GLScatterPlotItem(
                pos=np.zeros((5, 3)), size=8, pxMode=True)
            view.addItem(self.tips)

    @staticmethod
    def _sdk_position_nodes(frame):
        nodes = sdk_position_nodes_from_frame(frame)
        if nodes is None:
            return None
        return np.asarray(nodes, dtype=float)

    @classmethod
    def cycle_render_mode(cls):
        idx = cls.RENDER_MODES.index(cls.render_mode)
        cls.render_mode = cls.RENDER_MODES[(idx + 1) % len(cls.RENDER_MODES)]
        return cls.render_mode

    @classmethod
    def render_mode_label(cls, frame=None):
        if cls.render_mode == cls.RENDER_MODE_AUTO:
            if frame is not None and cls._sdk_position_nodes(frame) is None:
                return "auto骨架(四元数FK fallback)"
            return "auto骨架(SDK position优先+估计指尖)"
        if cls.render_mode == cls.RENDER_MODE_SDK_POSITION:
            if frame is not None and cls._sdk_position_nodes(frame) is None:
                return "SDK position直连(不可用,用四元数FK)"
            return "SDK position直连+估计指尖"
        if cls.render_mode == cls.RENDER_MODE_ARTICULATED:
            return "articulated四元数FK"
        return "四元数FK(studio-pointline)"

    def _place(self, world_pos):
        pos = np.array(world_pos, dtype=float) * self._scale
        pos[:, self._shift_axis] += self._xshift
        return pos

    @staticmethod
    def _as_arrays(nodes, tips):
        nodes = np.asarray(nodes)
        if tips is not None:
            tips = np.asarray(tips)
        return nodes, tips

    def _sdk_position_world_nodes_and_tips(self, frame, flatten):
        try:
            return self._landmark_world_nodes_and_tips(
                frame, flatten, source=SOURCE_SDK_POSITION)
        except ValueError:
            return None

    def _landmark_world_nodes_and_tips(self, frame, flatten, source):
        lm = landmarks_from_frame(frame, side=self._hand, source=source)
        nodes, tip_world = self._as_arrays(lm.nodes_world, lm.tips_world)
        if flatten and _HAVE_FLATTEN:
            centroid, R = palm_frame(nodes)
            nodes = apply_palm_frame(nodes, centroid, R)
            tip_world = apply_palm_frame(tip_world, centroid, R)
        return nodes, tip_world

    def _quat_world_nodes_and_tips(self, frame, flatten):
        quats = frame.quaternions
        if not flatten:
            if HandSkeleton.render_mode == HandSkeleton.RENDER_MODE_ARTICULATED:
                nodes, _wr = studio_bone_fk_articulated(quats, self._hand)
                return self._as_arrays(
                    nodes, studio_bone_fk_articulated_tips(quats, self._hand))
            source = (
                SOURCE_STUDIO_POINTLINE
                if HandSkeleton.render_mode == HandSkeleton.RENDER_MODE_POINTLINE
                else SOURCE_AUTO
            )
            return self._landmark_world_nodes_and_tips(
                frame, flatten, source=source)
        if HandSkeleton.render_mode == HandSkeleton.RENDER_MODE_AUTO:
            return self._landmark_world_nodes_and_tips(
                frame, flatten, source=SOURCE_AUTO)
        if HandSkeleton.render_mode == HandSkeleton.RENDER_MODE_POINTLINE:
            return self._landmark_world_nodes_and_tips(
                frame, flatten, source=SOURCE_STUDIO_POINTLINE)
        return self._as_arrays(*fk_hand(quats, self._hand, flatten))

    def _world_nodes_and_tips(self, frame, flatten):
        if HandSkeleton.render_mode == HandSkeleton.RENDER_MODE_SDK_POSITION:
            sdk_nodes = self._sdk_position_world_nodes_and_tips(frame, flatten)
            if sdk_nodes is not None:
                return sdk_nodes
        return self._quat_world_nodes_and_tips(frame, flatten)

    def _apply_view_transform(self, nodes, tip_world, flatten):
        if flatten:
            nodes = nodes @ self._orient
            if tip_world is not None:
                tip_world = tip_world @ self._orient
        else:
            centroid = nodes.mean(axis=0)
            nodes = (nodes - centroid) @ STUDIO_C.T
            if tip_world is not None:
                tip_world = (tip_world - centroid) @ STUDIO_C.T
        return nodes, tip_world

    def _render_world_nodes(self, frame, nodes, tip_world):
        pos = self._place(nodes)
        colors = np.array([
            SENSOR_COLOR.get(s, DEFAULT_COLOR) for s in frame.sensor_states])
        self.scatter.setData(pos=pos, color=colors, size=12)
        for ln, (a, b) in zip(self.bones, SKELETON_EDGES):
            ln.setData(pos=np.array([pos[a], pos[b]]),
                       color=self._line_color)
        if self.tips is not None and tip_world is not None:
            self.tips.setData(pos=self._place(tip_world), color=TIP_COLOR,
                              size=8)

    def update(self, frame, flatten=True):
        if frame is None:
            return
        nodes, tip_world = self._world_nodes_and_tips(frame, flatten)
        nodes, tip_world = self._apply_view_transform(
            nodes, tip_world, flatten)
        self._render_world_nodes(frame, nodes, tip_world)
