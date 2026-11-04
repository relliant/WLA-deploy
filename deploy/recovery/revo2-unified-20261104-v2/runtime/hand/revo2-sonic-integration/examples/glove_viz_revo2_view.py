"""Revo2 URDF mesh preview for the glove visualization."""

import numpy as np

from pyqtgraph.Qt import QtGui
import pyqtgraph.opengl as gl
import pyqtgraph.opengl.shaders as _gl_shaders

from revo2_control import revo2_urdf
from revo2_control.force_viz import force_visuals_from_observation
from revo2_control.hand_calibration_model import HandCalibration
from revo2_control.hand_calibration_thumb_task import thumb_task_opposition_ratio
from revo2_control.revo2_sdk_position import revo2_joint_angles_from_sdk_positions
from revo2_control.revo2_urdf_mesh import (
    default_urdf_path,
    load_binary_stl,
    revo2_link_meshes,
)
from glove_viz_force_overlay import ForceOverlay
from glove_viz_revo2_sources import (
    REVO2_SOLVE_SOURCES,
    REVO2_SOURCE_QUAT,
    REVO2_SOURCE_SDK_POSITION,
    revo2_source_label as _revo2_source_label,
)

# Source labels live in glove_viz_revo2_sources.py: "四元数映射" / "SDK position映射".


def revo2_source_label(source):
    return _revo2_source_label(source)

# BOTH-HANDS MESH tab: tab 2 renders the real URDF visual STL meshes for both
# hands. The palmar camera looks at the broad palm face, and the hands are
# shifted apart along world Y so they sit side by side.
REVO2_HAND_OFFSET_AXIS = 1
REVO2_HAND_XOFFSET = 0.085
CAM_REVO2_CENTER = (0.0, 0.0, 0.085)
CAM_REVO2 = dict(distance=0.55, elevation=0, azimuth=0)
REVO2_MESH_COLOR = {
    "right": (0.55, 0.72, 0.95, 1.0),
    "left": (0.96, 0.80, 0.52, 1.0),
}


# Brighter two-sided shader for the Revo2 meshes.
if not any(getattr(_s, "name", None) == "revo2_bright"
           for _s in _gl_shaders.Shaders):
    _gl_shaders.Shaders.append(_gl_shaders.ShaderProgram("revo2_bright", [
        _gl_shaders.VertexShader("""
            uniform mat4 u_mvp; uniform mat3 u_normal;
            attribute vec4 a_position; attribute vec3 a_normal; attribute vec4 a_color;
            varying vec4 v_color; varying vec3 v_normal;
            void main() {
                v_normal = normalize(u_normal * a_normal);
                v_color = a_color;
                gl_Position = u_mvp * a_position;
            }
        """),
        _gl_shaders.FragmentShader("""
            #ifdef GL_ES
            precision mediump float;
            #endif
            varying vec4 v_color; varying vec3 v_normal;
            void main() {
                vec3 n = normalize(v_normal);
                float l1 = abs(dot(n, normalize(vec3(0.3, 0.4, 1.0))));
                float l2 = abs(dot(n, normalize(vec3(-0.5, -0.3, 0.6)))) * 0.5;
                float shade = 0.45 + 0.55 * min(1.0, l1 + l2);
                gl_FragColor = vec4(v_color.rgb * shade, v_color.a);
            }
        """),
    ]))


class Revo2UrdfView:
    """Render both Revo2 hands as URDF visual meshes driven by glove solves.

    Construction happens once: each side's URDF tree and visual STL meshes are
    loaded into GLMeshItems. Per frame, update() solves joint angles from glove
    quaternions or SDK position landmarks, then only updates link transforms.
    This preview never opens the serial hand driver.
    """

    def __init__(self, view):
        self._view = view
        self._sides = {}
        self._link_positions = {"right": {}, "left": {}}
        self._force_link_group = {"right": {}, "left": {}}
        self._force_overlay = None
        self.last_angles = {}
        for side, xshift in (("right", +REVO2_HAND_XOFFSET),
                             ("left", -REVO2_HAND_XOFFSET)):
            tree = revo2_urdf.parse_revo2_urdf(default_urdf_path(side))
            visuals = revo2_link_meshes(side)
            color = REVO2_MESH_COLOR[side]
            items = {}
            for link, lv in visuals.items():
                verts, faces = load_binary_stl(lv.mesh_path)
                md = gl.MeshData(vertexes=np.asarray(verts, dtype=np.float32),
                                 faces=np.asarray(faces))
                item = gl.GLMeshItem(meshdata=md, smooth=True,
                                     shader="revo2_bright", color=color,
                                     drawEdges=False, glOptions="opaque")
                view.addItem(item)
                items[link] = item
                self._force_link_group[side][link] = self._force_name_for_link(
                    side, link)
            self._sides[side] = (tree, items, visuals, float(xshift))
        self._force_overlay = ForceOverlay(view)

    def update(self, frame_right, frame_left=None, opp_smoothers=None,
               calibrations=None, solve_source=REVO2_SOURCE_QUAT):
        """Drive both mesh hands from glove frames and return right-hand angles."""
        right_angles = None
        calibrations = calibrations or {}
        for side, frame in self._frames_to_update(frame_right, frame_left):
            tree, _items, _visuals, _xshift = self._sides[side]
            calibration = calibrations.get(side)
            angles = self._solve_frame_angles(
                side, frame, tree, calibration, solve_source)
            self._apply_thumb_opposition_smoothing(
                side, frame, tree, calibration, angles, opp_smoothers,
                solve_source)
            if side == "right":
                right_angles = self._record_right_angles(angles)
            self._render_side(side, angles)
        return right_angles

    def _frames_to_update(self, frame_right, frame_left):
        for side, frame in (("right", frame_right), ("left", frame_left)):
            if frame is not None:
                yield side, frame

    def _solve_frame_angles(self, side, frame, tree, calibration, solve_source):
        if solve_source == REVO2_SOURCE_SDK_POSITION:
            try:
                return revo2_joint_angles_from_sdk_positions(
                    frame, tree=tree, side=side, calibration=calibration)
            except ValueError:
                return revo2_urdf.revo2_joint_angles_from_glove(
                    frame, tree=tree, side=side, calibration=calibration)
        return revo2_urdf.revo2_joint_angles_from_glove(
            frame, tree=tree, side=side, calibration=calibration)

    def _apply_thumb_opposition_smoothing(self, side, frame, tree, calibration,
                                          angles, opp_smoothers, solve_source):
        if (solve_source == REVO2_SOURCE_SDK_POSITION
                or opp_smoothers is None or side not in opp_smoothers):
            return
        from revo2_control.thumb_task_space import thumb_opposition_azimuth
        palm_basis = (calibration.palm_basis
                      if (calibration is not None
                          and calibration.has_rest
                          and calibration.palm_basis is not None) else None)
        azimuth = thumb_opposition_azimuth(
            frame, side=side, palm_basis=palm_basis)
        joint_name = "{}_thumb_metacarpal_joint".format(side)
        if calibration is not None and calibration.has_rest:
            ratio = thumb_task_opposition_ratio(calibration, frame)
            if ratio is not None:
                ratio = opp_smoothers[side].update(ratio)
                upper = (tree.joints[joint_name].upper
                         if joint_name in tree.joints else 1.5707963)
                command = ratio * upper
            else:
                azimuth = opp_smoothers[side].update(azimuth)
                command = calibration.apply_thumb_opposition(azimuth)
        else:
            azimuth = opp_smoothers[side].update(azimuth)
            command = HandCalibration(side=side).apply_thumb_opposition(azimuth)
        if joint_name in tree.joints:
            command = min(command, tree.joints[joint_name].upper)
        angles[joint_name] = command

    def _record_right_angles(self, angles):
        self.last_angles = angles
        return angles

    def _render_side(self, side, angles):
        """Place every link mesh of ``side`` from solved joint angles."""
        tree, items, visuals, xshift = self._sides[side]
        poses = revo2_urdf.revo2_fk(tree, angles)
        display_positions = {}
        for link, item in items.items():
            lv = visuals[link]
            world_xyz, world_rot = poses[link]
            world_xyz = np.asarray(world_xyz, dtype=float)
            R = world_rot @ lv.origin_rot
            t = world_xyz + world_rot @ lv.origin_xyz
            t = t.copy()
            t[REVO2_HAND_OFFSET_AXIS] += xshift
            display_positions[link] = t.copy()
            m = QtGui.QMatrix4x4(
                R[0, 0], R[0, 1], R[0, 2], t[0],
                R[1, 0], R[1, 1], R[1, 2], t[1],
                R[2, 0], R[2, 1], R[2, 2], t[2],
                0.0, 0.0, 0.0, 1.0)
            item.setTransform(m)
        for link, (world_xyz, _world_rot) in poses.items():
            if link in display_positions:
                continue
            t = np.asarray(world_xyz, dtype=float).copy()
            t[REVO2_HAND_OFFSET_AXIS] += xshift
            display_positions[link] = t
        self._link_positions[side] = display_positions

    def update_from_positions(self, positions6, side="right"):
        """Render from the actual 6-vector command used by teleop."""
        tree, _items, _visuals, _xshift = self._sides[side]
        angles = revo2_urdf.revo2_joint_angles_from_positions(
            positions6, tree=tree, side=side)
        if side == "right":
            self.last_angles = angles
        self._render_side(side, angles)
        return angles

    def set_force_visuals(self, obs, side="right"):
        """Update heat points, arrows, and mesh tint from a hand observation."""
        visuals = force_visuals_from_observation(obs)
        self._force_overlay.set_force_visuals(
            side, visuals, self._link_positions.get(side, {}))
        self._tint_force_links(side, visuals)

    def clear_force_visuals(self, side="right"):
        self.set_force_visuals(None, side=side)

    @staticmethod
    def _force_name_for_link(side, link):
        prefix_to_name = {
            f"{side}_thumb_": "Thumb",
            f"{side}_index_": "Index",
            f"{side}_middle_": "Middle",
            f"{side}_ring_": "Ring",
            f"{side}_pinky_": "Pinky",
        }
        if link == f"{side}_base_link":
            return "Palm"
        for prefix, name in prefix_to_name.items():
            if link.startswith(prefix):
                return name
        return None

    def _tint_force_links(self, side, visuals):
        _tree, items, _visuals, _xshift = self._sides[side]
        by_name = {v.name: v for v in visuals}
        base = REVO2_MESH_COLOR[side]
        for link, item in items.items():
            name = self._force_link_group[side].get(link)
            visual = by_name.get(name)
            color = base
            if visual is not None and visual.has_contact:
                t = 0.25 + 0.60 * visual.intensity
                color = tuple(
                    base[i] * (1.0 - t) + visual.rgba[i] * t
                    for i in range(3)
                ) + (1.0,)
            if hasattr(item, "setColor"):
                item.setColor(color)
