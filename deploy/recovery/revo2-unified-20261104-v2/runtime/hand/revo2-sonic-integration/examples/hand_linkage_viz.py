"""Glove -> Revo2 machine-hand LINKAGE visualization (Phase 3).

Shows, side by side in ONE GLViewWidget:
  * LEFT  : the live GLOVE skeleton (right hand), drawn from the SDK's own
            position[20][3] world coords + SKELETON_EDGES, exactly like
            examples/glove_viz.py (recenter on wrist + scale).
  * RIGHT : a minimal stylized Revo2 HAND schematic (palm base + 5 finger
            chains) whose 6 DOF are driven LIVE by the glove -> Revo2 mapping
            (revo2_control.virdyn.glove_frame_to_revo2_positions). 0 = open/
            straight; all six SDK normalized channels use 1000 as full scale.
            The thumb uses BOTH channels:
            ch0 curl + ch1 opposition (rotates the thumb base sideways).

The HUD shows the 6 mapped values (0..1000) live, in Revo2 channel order
[Thumb, ThumbAux, Index, Middle, Ring, Pinky].

VISUALIZATION ONLY -- this NEVER imports Revo2Hand and NEVER opens a serial
port. It only reads the glove and renders a cartoon hand. The schematic is a
clean articulated 6-DOF stand-in; we do NOT load the URDF/STL meshes (too heavy).

Calibration note: we use a default/identity FlexCalibration per channel
(open = 0 rad, closed = CLOSED_RAD ~ 1.7 rad), so it works with NO calibration
file. Real per-user calibration (teleop.GloveCalibrator) would refine the
open/closed raw bend angles; this default is good enough for a live linkage
demo.

Run on the Orin desktop (window appears on the attached monitor):
    DISPLAY=:1 QT_QPA_PLATFORM=xcb \
        ~/workspace/revo2/.venv/bin/python examples/hand_linkage_viz.py
"""
from __future__ import annotations

import sys
import math
from typing import List, Tuple

import numpy as np

import pyqtgraph as pg
from pyqtgraph.Qt import QtCore, QtWidgets
import pyqtgraph.opengl as gl

from revo2_control.glove_stream import GloveStreamReader
from revo2_control.glove_skeleton import SKELETON_EDGES, validate_skeleton
from revo2_control.glove_fk import rotate_vec
from revo2_control.quat import conjugate, normalize
from revo2_control.virdyn import NODES_HAND, glove_frame_to_revo2_positions
from revo2_control.teleop import FlexCalibration
from revo2_control.safety import NUM_FINGERS, POS_MAX, THUMB_MAX

SO = "third_party/mhandpro_linux_sdk/lib/arm64/libVDMocapSDK_mHandProArm64.so"

# --- glove skeleton view tuning (same spirit as glove_viz.py) ---------------
SENSOR_COLOR = {
    1: (0.2, 1.0, 0.2, 1.0),   # Well   green
    4: (1.0, 0.85, 0.1, 1.0),  # BadMag yellow
}
DEFAULT_COLOR = (0.6, 0.6, 0.6, 1.0)
VIEW_SCALE = 3.0          # blow up the ~0.15m glove hand for the view
GLOVE_X = -0.55           # glove sits on the LEFT
REVO2_X = +0.45           # Revo2 schematic sits on the RIGHT

# --- Revo2 schematic geometry (arbitrary "nice looking" units) --------------
# A schematic right hand laid out in the XY plane (palm facing +Z), fingers
# pointing +Y, thumb off to one side. Curl bends each segment progressively
# about the local X axis (toward -Z, i.e. fingers fold toward the palm/camera).
CLOSED_RAD = 1.7          # default "fully closed" total curl per finger (radians)
PALM_W = 0.30             # palm half-width-ish
PALM_H = 0.16             # palm height (wrist -> knuckle row)
SEG_LEN = 0.085           # length of each finger segment
N_SEG = 3                 # segments per finger (gives a 3-joint curl look)
THUMB_SEG_LEN = 0.075
THUMB_N_SEG = 2
OPP_MAX_RAD = math.radians(55)   # max sideways swing of the thumb base (opposition)

# Knuckle (finger base) X positions across the palm, Index..Pinky, plus thumb.
# (right hand: index on the +X side near the thumb)
_FINGER_BASE_X = {
    "Index":  0.11,
    "Middle": 0.04,
    "Ring":  -0.04,
    "Pinky": -0.11,
}
_FINGER_LEN_SCALE = {  # rough relative finger lengths
    "Index": 1.0, "Middle": 1.1, "Ring": 1.0, "Pinky": 0.8,
}


def default_calibrations() -> List[FlexCalibration]:
    """Identity / default calibration: open = 0 rad, closed = CLOSED_RAD per
    channel. Works with no calibration file; real calibration would refine the
    per-channel open/closed raw bend angles."""
    return [FlexCalibration(0.0, CLOSED_RAD) for _ in range(NUM_FINGERS)]


def revo2_value_to_curl_rad(value: float, total_curl: float = CLOSED_RAD,
                            full_scale: float = POS_MAX) -> float:
    """Map a Revo2 finger position to a TOTAL curl angle (radians).

    0 -> 0 (straight/open), ``full_scale`` -> total_curl (fully curled). All
    six SDK normalized position channels use 1000.
    """
    frac = max(0.0, min(1.0, value / float(full_scale)))
    return frac * total_curl


def _curl_chain_points(base: Tuple[float, float, float],
                       direction_deg: float,
                       seg_len: float,
                       n_seg: int,
                       total_curl: float,
                       opp_rad: float = 0.0) -> np.ndarray:
    """Build (n_seg+1) 3D points of a finger chain starting at `base`.

    The chain initially points +Y (rotated in-plane by `direction_deg` about Z
    for finger fan-out and, for the thumb, by `opp_rad` opposition). Each of the
    `n_seg` segments adds `total_curl/n_seg` of curl about the local X axis so
    the chain folds toward -Z (toward the palm), giving a believable curl.
    """
    pts = [np.array(base, dtype=float)]
    per_joint = total_curl / max(1, n_seg)
    # base in-plane heading: rotate the +Y forward vector about Z by
    # (direction_deg + opposition). Opposition swings the whole chain sideways.
    head = math.radians(direction_deg) + opp_rad
    # cumulative curl pitches the segment down toward -Z
    cur = pts[0].copy()
    for k in range(n_seg):
        pitch = (k + 1) * per_joint          # curl grows along the chain
        # forward vector: start +Y, yaw by head (about Z), pitch by curl (about X)
        # +Y rotated about Z by head:
        fx = -math.sin(head) * math.cos(pitch)
        fy = math.cos(head) * math.cos(pitch)
        fz = -math.sin(pitch)                 # fold toward palm (-Z)
        seg = np.array([fx, fy, fz]) * seg_len
        cur = cur + seg
        pts.append(cur.copy())
    return np.array(pts)


class GloveSkeletonView:
    """The live glove skeleton (SDK position[]), recentered + scaled + shifted.

    Mirrors examples/glove_viz.py HandSkeleton (right hand only here)."""

    def __init__(self, view, x_shift, line_color):
        self._xshift = x_shift
        self._line_color = line_color
        self.scatter = gl.GLScatterPlotItem(pos=np.zeros((NODES_HAND, 3)), size=11, pxMode=True)
        view.addItem(self.scatter)
        self.bones = []
        for _ in SKELETON_EDGES:
            ln = gl.GLLinePlotItem(width=2.5, antialias=True)
            view.addItem(ln)
            self.bones.append(ln)

    def update(self, frame, face_forward=False):
        if frame is None:
            return
        pos = np.array(frame.positions, dtype=float)
        pos = pos - pos[0]                      # recenter on wrist (node 0)
        if face_forward:
            inv = conjugate(normalize(frame.quaternions[0]))
            pos = np.array([rotate_vec(inv, tuple(p)) for p in pos], dtype=float)
        pos = pos * VIEW_SCALE
        pos[:, 0] += self._xshift
        colors = np.array([SENSOR_COLOR.get(s, DEFAULT_COLOR) for s in frame.sensor_states])
        self.scatter.setData(pos=pos, color=colors, size=11)
        for ln, (a, b) in zip(self.bones, SKELETON_EDGES):
            ln.setData(pos=np.array([pos[a], pos[b]]), color=self._line_color)


class Revo2Schematic:
    """A stylized articulated Revo2 hand (palm + 5 finger chains) driven by the
    6 mapped values. Pure pyqtgraph.opengl, same visual style as the glove."""

    PALM_COLOR = (0.85, 0.85, 0.9, 1.0)
    FINGER_COLOR = (1.0, 0.55, 0.2, 0.95)   # warm orange, distinct from glove
    THUMB_COLOR = (1.0, 0.3, 0.3, 0.95)     # red thumb
    JOINT_COLOR = (1.0, 0.9, 0.5, 1.0)

    def __init__(self, view, x_shift):
        self._x = x_shift
        # palm outline (a simple quad loop) drawn as one closed line
        self.palm = gl.GLLinePlotItem(width=3.0, antialias=True, color=self.PALM_COLOR)
        view.addItem(self.palm)
        self._draw_palm()
        # 4 long fingers + thumb: one polyline + one joint scatter each
        self.finger_lines = {}
        self.finger_joints = {}
        for name in ("Index", "Middle", "Ring", "Pinky", "Thumb"):
            col = self.THUMB_COLOR if name == "Thumb" else self.FINGER_COLOR
            ln = gl.GLLinePlotItem(width=4.0, antialias=True, color=col)
            sc = gl.GLScatterPlotItem(size=8, pxMode=True, color=self.JOINT_COLOR)
            view.addItem(ln)
            view.addItem(sc)
            self.finger_lines[name] = ln
            self.finger_joints[name] = sc

    def _draw_palm(self):
        # rectangle in XY centered so wrist at bottom, knuckles at top
        x = self._x
        hw = PALM_W / 2.0
        pts = np.array([
            [x - hw, 0.0,     0.0],
            [x + hw, 0.0,     0.0],
            [x + hw, PALM_H,  0.0],
            [x - hw, PALM_H,  0.0],
            [x - hw, 0.0,     0.0],
        ])
        self.palm.setData(pos=pts)

    def update(self, positions: List[int]):
        """positions: 6 ints in Revo2 order [Thumb, ThumbAux, Index, Middle,
        Ring, Pinky]. Drives the schematic finger curls + thumb opposition."""
        if positions is None:
            return
        thumb_v, thumb_aux_v, index_v, middle_v, ring_v, pinky_v = positions

        # --- the 4 long fingers: knuckle row at top of palm, point +Y, curl ---
        for name, val in (("Index", index_v), ("Middle", middle_v),
                          ("Ring", ring_v), ("Pinky", pinky_v)):
            base = (self._x + _FINGER_BASE_X[name], PALM_H, 0.0)
            curl = revo2_value_to_curl_rad(val)
            pts = _curl_chain_points(
                base, direction_deg=0.0,
                seg_len=SEG_LEN * _FINGER_LEN_SCALE[name],
                n_seg=N_SEG, total_curl=curl)
            self.finger_lines[name].setData(pos=pts)
            self.finger_joints[name].setData(pos=pts)

        # --- thumb: base on the +X side of the palm, ch0 curl + ch1 opposition ---
        # thumb_v drives curl; thumb_aux_v drives the sideways opposition swing.
        thumb_curl = revo2_value_to_curl_rad(
            thumb_v, total_curl=CLOSED_RAD, full_scale=THUMB_MAX)
        opp_frac = max(0.0, min(1.0, thumb_aux_v / float(POS_MAX)))
        opp_rad = opp_frac * OPP_MAX_RAD
        thumb_base = (self._x + PALM_W / 2.0, PALM_H * 0.30, 0.0)
        # thumb rest heading points up-and-out (~ +60deg from +Y toward +X);
        # opposition swings it further across the palm (toward -X / smaller head).
        pts = _curl_chain_points(
            thumb_base,
            direction_deg=60.0,            # rest splay
            seg_len=THUMB_SEG_LEN,
            n_seg=THUMB_N_SEG,
            total_curl=thumb_curl,
            opp_rad=-opp_rad)              # opposition rotates thumb across palm
        self.finger_lines["Thumb"].setData(pos=pts)
        self.finger_joints["Thumb"].setData(pos=pts)


class HandLinkageViz(QtWidgets.QMainWindow):
    def __init__(self, reader):
        super().__init__()
        self.reader = reader
        self.calib = default_calibrations()   # default identity calibration
        self.setWindowTitle(
            "Glove -> Revo2 联动 (左:手套骨架  右:Revo2 示意手  只读不驱动真手)")
        self.resize(1280, 840)
        central = QtWidgets.QWidget(); self.setCentralWidget(central)
        layout = QtWidgets.QVBoxLayout(central)

        row = QtWidgets.QHBoxLayout()
        self.hud = QtWidgets.QLabel("connecting...")
        self.hud.setStyleSheet("font-family: monospace; font-size: 14px; padding: 6px;")
        row.addWidget(self.hud, 1)
        self.face_btn = QtWidgets.QPushButton("正视 / Face Forward")
        self.face_btn.setCheckable(True)
        self.face_btn.setStyleSheet("font-size: 13px; padding: 6px 12px;")
        row.addWidget(self.face_btn, 0)
        layout.addLayout(row)

        self.view = gl.GLViewWidget()
        self.view.setCameraPosition(distance=2.4, elevation=22, azimuth=-75)
        layout.addWidget(self.view, 1)

        validate_skeleton(SKELETON_EDGES)
        self.glove = GloveSkeletonView(self.view, GLOVE_X, (0.4, 0.8, 1.0, 0.95))  # cyan
        self.revo2 = Revo2Schematic(self.view, REVO2_X)

        # static labels over each hand
        try:
            self.view.addItem(gl.GLTextItem(
                pos=np.array([GLOVE_X, 0.0, 0.55]), text="GLOVE (right)",
                color=(0.4, 0.8, 1.0, 1.0)))
            self.view.addItem(gl.GLTextItem(
                pos=np.array([REVO2_X, 0.0, 0.55]), text="REVO2 (schematic)",
                color=(1.0, 0.55, 0.2, 1.0)))
        except Exception:
            pass  # GLTextItem optional; never let labels break the viz

        self.timer = QtCore.QTimer()
        self.timer.timeout.connect(self.tick)
        self.timer.start(33)  # ~30 fps

    def tick(self):
        face = self.face_btn.isChecked()
        fr = self.reader.latest()        # RIGHT glove drives the schematic
        self.glove.update(fr, face)
        if fr is None:
            self.hud.setText("等待手套数据... (frames={})".format(self.reader.frame_count))
            return
        positions = glove_frame_to_revo2_positions(fr, self.calib)
        self.revo2.update(positions)
        t, ta, i, m, r, p = positions
        self.hud.setText(
            "REVO2 mapped  Thumb={:4d}(<= {})  ThumbAux={:4d}  Index={:4d}  "
            "Middle={:4d}  Ring={:4d}  Pinky={:4d}   | frame={} freq={}Hz recv={}"
            .format(t, THUMB_MAX, ta, i, m, r, p,
                    fr.frame_index, fr.frequency, self.reader.frame_count))

    def closeEvent(self, ev):
        self.reader.stop()
        super().closeEvent(ev)


def main():
    reader = GloveStreamReader(SO)
    print("[linkage] connecting glove ...")
    print("[linkage] connect state =", reader.start(), "(1=R,2=L,3=both)")
    app = QtWidgets.QApplication(sys.argv)
    win = HandLinkageViz(reader); win.show()
    print("[linkage] window open on Orin display. Move your RIGHT hand!")
    print("[linkage] left = glove skeleton, right = Revo2 schematic (read-only).")
    try:
        sys.exit(app.exec())
    finally:
        reader.stop()


if __name__ == "__main__":
    main()
