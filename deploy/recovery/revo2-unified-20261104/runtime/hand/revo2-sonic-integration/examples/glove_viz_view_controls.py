"""Keyboard, camera, and overlay controls for glove_viz."""
from pyqtgraph.Qt import QtCore, QtGui

from glove_viz_hand_skeleton import (
    CAM_DIST_MAX,
    CAM_DIST_MIN,
    CAM_FLAT,
    CAM_STUDIO,
    FLAT_GAP,
    FLAT_SCALE,
    FOV_FLAT,
    FOV_STUDIO,
    HandSkeleton,
    STUDIO_GAP,
    STUDIO_SCALE,
)
from glove_viz_key_bindings import (
    DIRECT_KEY_ACTION_BINDINGS,
    RESET_CALIBRATION_BINDING,
)
from glove_viz_revo2_sources import REVO2_SOLVE_SOURCES, revo2_source_label
from glove_viz_text import HELP_TEXT as _HELP_TEXT


class GloveVizViewControlsMixin:
    """Application shortcuts, camera controls, and glove view overlay."""

    def _install_shortcuts(self):
        """Application-level key bindings that work regardless of child focus."""
        self._shortcuts = []

        def add(sequence, callback):
            shortcut = QtGui.QShortcut(QtGui.QKeySequence(sequence), self)
            shortcut.setContext(QtCore.Qt.ApplicationShortcut)
            shortcut.activated.connect(callback)
            self._shortcuts.append(shortcut)

        for binding in DIRECT_KEY_ACTION_BINDINGS + (
                RESET_CALIBRATION_BINDING,):
            add(binding.sequence, getattr(self, binding.handler_name))

    def _apply_mode(self):
        """Set the camera + per-hand scale/gap for the active mode and reset the
        camera to its preset (Studio front-perspective vs top-down flatten)."""
        if self.flatten:
            self.view.opts['fov'] = FOV_FLAT
            self.view.setCameraPosition(**CAM_FLAT)
            scale, gap = FLAT_SCALE, FLAT_GAP
        else:
            self.view.opts['fov'] = FOV_STUDIO
            self.view.setCameraPosition(**CAM_STUDIO)
            scale, gap = STUDIO_SCALE, STUDIO_GAP
        shift_axis = 1 if self.flatten else 0   # flatten: Y(az=0); Studio: X(az=90)
        # Right hand on screen-RIGHT, left hand on screen-LEFT (mirror layout,
        # like looking at your own raised hands). NOTE: in Studio mode the camera
        # is azimuth=90, where world +X maps to screen-LEFT (verified on the real
        # render: +X->screenX 242, -X->658), so the right hand must sit at
        # NEGATIVE world X to land on screen-right -> flip the sign. In flatten
        # mode (az=0) world +Y is screen-right, so the right hand keeps +gap.
        for hs, sign in ((self.right, +1.0), (self.left, -1.0)):
            hs._scale = scale
            hs._xshift = (sign if self.flatten else -sign) * gap
            hs._shift_axis = shift_axis
        self.view.update()

    def _refresh_overlay(self):
        self.overlay.setText(_HELP_TEXT if self.show_help else "")
        self.overlay.adjustSize()
        self._position_overlay()
        self.overlay.setVisible(bool(self.overlay.text()))

    def _position_overlay(self):
        # center the overlay within the GL view
        vw, vh = self.view.width(), self.view.height()
        ow, oh = self.overlay.width(), self.overlay.height()
        self.overlay.move(max(0, (vw - ow) // 2), max(0, (vh - oh) // 2))

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        self._position_overlay()

    def _cycle_revo2_source(self):
        if getattr(self, "skeleton_task_mode", False):
            self._calib_status = "K: 七姿态新映射已固定，不能切回旧映射"
            self.revo2_view.update()
            return
        idx = REVO2_SOLVE_SOURCES.index(self.revo2_source)
        self.revo2_source = REVO2_SOLVE_SOURCES[
            (idx + 1) % len(REVO2_SOLVE_SOURCES)]
        for controller in self.retargeters.values():
            controller.set_source(self.revo2_source)
        self._calib_status = "K: Revo2来源 = {}".format(
            revo2_source_label(self.revo2_source))
        self.revo2_view.update()

    def _handle_key_action(self, key):
        for binding in DIRECT_KEY_ACTION_BINDINGS:
            if key == getattr(QtCore.Qt, binding.qt_key_attr):
                getattr(self, binding.handler_name)()
                return True
        return False

    def _switch_tab_by_key(self, key):
        # 1 = glove, 2 = Revo2; Tab = cycle.
        if key == QtCore.Qt.Key_1:
            self.tabs.setCurrentIndex(0)
            return True
        if key == QtCore.Qt.Key_2:
            self.tabs.setCurrentIndex(1)
            return True
        if key == QtCore.Qt.Key_Tab:
            self.tabs.setCurrentIndex(
                (self.tabs.currentIndex() + 1) % self.tabs.count())
            return True
        return False

    def _adjust_hand_gap_by_key(self, key):
        # ] increase / [ decrease the gap between the two hands. The per-hand
        # xshift sign flips with the view mode (see _apply_mode: right hand sits
        # at +gap in flatten, -gap in Studio), so the step must follow the same
        # convention or the keys invert in Studio mode (the default).
        if key not in (QtCore.Qt.Key_BracketRight, QtCore.Qt.Key_BracketLeft):
            return False
        widen = key == QtCore.Qt.Key_BracketRight
        right_sign = 1.0 if self.flatten else -1.0   # matches _apply_mode
        step = (0.05 if widen else -0.05) * right_sign
        self.right._xshift += step
        self.left._xshift -= step
        return True

    def _print_camera_params(self, key):
        if key != QtCore.Qt.Key_P:
            return False
        o = self.view.opts
        print("[PARAMS] dist=%.2f elev=%.1f azim=%.1f gap=%.2f" % (
            o["distance"], o["elevation"], o["azimuth"],
            self.right._xshift), flush=True)
        return True

    def _handle_view_key(self, key):
        az_step, el_step, zoom = 6.0, 5.0, 1.15
        if key == QtCore.Qt.Key_T:        # T 翻转手心朝向(真实朝向模式)
            az = self.view.opts['azimuth']
            self.view.setCameraPosition(azimuth=az + 180.0)
            self.view.update()
        elif key == QtCore.Qt.Key_F:
            self.flatten = not self.flatten
            self._apply_mode()
        elif key == QtCore.Qt.Key_R:
            self._apply_mode()  # reset camera to the current mode's preset
        elif key == QtCore.Qt.Key_H:
            self.show_help = not self.show_help
        elif key in (QtCore.Qt.Key_Left, QtCore.Qt.Key_A):
            self.view.opts['azimuth'] -= az_step; self.view.update()
        elif key in (QtCore.Qt.Key_Right, QtCore.Qt.Key_D):
            self.view.opts['azimuth'] += az_step; self.view.update()
        elif key in (QtCore.Qt.Key_Up, QtCore.Qt.Key_W):
            self.view.opts['elevation'] = min(89.0, self.view.opts['elevation'] + el_step)
            self.view.update()
        elif key in (QtCore.Qt.Key_Down, QtCore.Qt.Key_S):
            self.view.opts['elevation'] = max(-89.0, self.view.opts['elevation'] - el_step)
            self.view.update()
        elif key in (QtCore.Qt.Key_Q, QtCore.Qt.Key_Minus):
            d = min(CAM_DIST_MAX, self.view.opts['distance'] * zoom)
            self.view.setCameraPosition(distance=d)
        elif key in (QtCore.Qt.Key_E, QtCore.Qt.Key_Plus, QtCore.Qt.Key_Equal):
            d = max(CAM_DIST_MIN, self.view.opts['distance'] / zoom)
            self.view.setCameraPosition(distance=d)
        else:
            return False
        return True

    def keyPressEvent(self, ev):
        key = ev.key()
        if self._switch_tab_by_key(key):
            return
        if self._adjust_hand_gap_by_key(key):
            return
        if self._print_camera_params(key):
            return
        if self._handle_key_action(key):
            return
        # Shift+R: reset calibration (deletes the on-disk JSON too). We
        # check the modifier BEFORE the plain-R camera reset below so the
        # two key paths don't fight. Plain R keeps the original 'reset
        # camera view' meaning.
        if (key == getattr(QtCore.Qt, RESET_CALIBRATION_BINDING.qt_key_attr)
                and (ev.modifiers() & QtCore.Qt.ShiftModifier)):
            getattr(self, RESET_CALIBRATION_BINDING.handler_name)()
            return
        if self._handle_view_key(key):
            self._refresh_overlay()
            return
        super().keyPressEvent(ev)

    def _cycle_hand_render_mode(self):
        HandSkeleton.cycle_render_mode()
        self._calib_status = "J: 点线手来源 = {}".format(
            HandSkeleton.render_mode_label())
        self._refresh_overlay()
        self.view.update()
