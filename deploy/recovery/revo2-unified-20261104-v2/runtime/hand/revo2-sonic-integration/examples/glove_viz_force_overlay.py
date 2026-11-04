"""OpenGL force overlay widgets for examples/glove_viz.py."""

import numpy as np
import pyqtgraph.opengl as gl

from revo2_control.force_viz import FINGER_VISUAL_ORDER


FORCE_VISUAL_LINKS = {
    "Thumb": "{side}_thumb_tip_link",
    "Index": "{side}_index_tip_link",
    "Middle": "{side}_middle_tip_link",
    "Ring": "{side}_ring_tip_link",
    "Pinky": "{side}_pinky_tip_link",
    "Palm": "{side}_base_link",
}

FORCE_VISUAL_OFFSET = {
    "Thumb": (0.0, 0.0, 0.0),
    "Index": (0.0, 0.0, 0.0),
    "Middle": (0.0, 0.0, 0.0),
    "Ring": (0.0, 0.0, 0.0),
    "Pinky": (0.0, 0.0, 0.0),
    "Palm": (0.0, 0.0, 0.04),
}


class ForceOverlay:
    """3D force layer for the Revo2 tab: heat dots + ArrayPressure arrows."""

    def __init__(self, view):
        self._heat = {}
        self._arrows = {}
        for side in ("right", "left"):
            heat = gl.GLScatterPlotItem(
                pos=np.zeros((0, 3)), color=np.zeros((0, 4)),
                size=np.zeros((0,)), pxMode=True)
            if hasattr(heat, "setGLOptions"):
                heat.setGLOptions("translucent")
            view.addItem(heat)
            self._heat[side] = heat
            for name in FINGER_VISUAL_ORDER:
                arrow = gl.GLLinePlotItem(width=5.0, antialias=True)
                arrow.setData(pos=np.zeros((2, 3)),
                              color=(0.0, 0.0, 0.0, 0.0))
                if hasattr(arrow, "setGLOptions"):
                    arrow.setGLOptions("translucent")
                view.addItem(arrow)
                self._arrows[(side, name)] = arrow

    def set_force_visuals(self, side, visuals, link_positions):
        points = []
        colors = []
        sizes = []
        visual_by_name = {v.name: v for v in visuals}
        for name in FINGER_VISUAL_ORDER:
            visual = visual_by_name.get(name)
            point = self._visual_point(side, name, link_positions)
            if visual is None or point is None or not visual.has_contact:
                self._clear_arrow(side, name)
                continue
            points.append(point)
            colors.append(visual.rgba)
            sizes.append(visual.size_px)
            self._update_arrow(side, name, point, visual)
        if points:
            self._heat[side].setData(
                pos=np.asarray(points, dtype=float),
                color=np.asarray(colors, dtype=float),
                size=np.asarray(sizes, dtype=float))
        else:
            self._heat[side].setData(
                pos=np.zeros((0, 3)), color=np.zeros((0, 4)),
                size=np.zeros((0,)))

    def clear(self, side):
        self.set_force_visuals(side, [], {})

    def _visual_point(self, side, name, link_positions):
        template = FORCE_VISUAL_LINKS.get(name)
        if template is None:
            return None
        point = link_positions.get(template.format(side=side))
        if point is None:
            return None
        offset = np.asarray(FORCE_VISUAL_OFFSET.get(name, (0.0, 0.0, 0.0)),
                            dtype=float)
        return np.asarray(point, dtype=float) + offset

    def _clear_arrow(self, side, name):
        self._arrows[(side, name)].setData(
            pos=np.zeros((2, 3)), color=(0.0, 0.0, 0.0, 0.0))

    def _update_arrow(self, side, name, point, visual):
        vec = visual.force_vector
        if vec is None:
            self._clear_arrow(side, name)
            return
        v = np.asarray(vec, dtype=float)
        mag = float(np.linalg.norm(v))
        if mag < 0.05:
            self._clear_arrow(side, name)
            return
        direction = v / mag
        length = 0.018 + 0.042 * min(1.0, mag / 8.0)
        end = np.asarray(point, dtype=float) + direction * length
        self._arrows[(side, name)].setData(
            pos=np.asarray([point, end], dtype=float), color=visual.rgba)
