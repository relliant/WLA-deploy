"""Drive and read-only observation controls mixed into :mod:`glove_viz`."""

from pyqtgraph.Qt import QtWidgets


class GloveVizDriveControlMixin:
    def _set_observe_checked(self, checked):
        self._observe_check_guard = True
        try:
            self.observe_check.setChecked(bool(checked))
        finally:
            self._observe_check_guard = False

    def _stop_observer(self):
        if self.observer is None:
            return
        obs = self.observer
        self.observer = None
        obs.stop()
        obs.join(timeout=5.0)

    def _on_observe_toggle(self, checked):
        """Start/stop the read-only touch/load observer.

        This path only reads motor status + touch state. It does not call move()
        or open_hand(); stopping closes the observer connection only. DRIVE mode
        owns the serial connection and publishes observations through
        TeleopDriver, so the read-only observer is disabled while driving.
        """
        if getattr(self, "_observe_check_guard", False):
            return
        if getattr(self, "skeleton_task_mode", False):
            self._set_observe_checked(False)
            return
        if checked:
            if self.driver is not None:
                self._set_observe_checked(False)
                return
            if self.observer is None:
                self.observer = self._make_hand_observer(poll_hz=10.0)
                self.observer.start()
            self.setWindowTitle("Revo2 可视化 — 观测触觉/力 (只读, 不驱动真手)")
        else:
            self._stop_observer()
            self.setWindowTitle(
                "Revo2 遥操作预览 — 画面=实际指令 (只读, 不驱动真手)"
                if self.teleop else
                "Virdyn 手套 + Revo2 机械手 — 手套零校准 / Revo2校准预览 (只读)")

    def _confirm_enable_drive(self):
        confirmed = QtWidgets.QMessageBox.question(
            self, "启用驱动真手 — 危险",
            "启用驱动模式将开始驱动真手。每一帧都会跟随您的手套动作。\n\n"
            "请确认工作区安全:手指不会夹住、物体不会卡住。\n\n"
            "点击 OK 继续启用驱动,或 Cancel 保留只读预览模式。",
            QtWidgets.QMessageBox.Ok | QtWidgets.QMessageBox.Cancel,
            QtWidgets.QMessageBox.Cancel)
        return confirmed == QtWidgets.QMessageBox.Ok

    def _revert_drive_check(self):
        self._drive_check_guard = True
        try:
            self.drive_check.setChecked(False)
        finally:
            self._drive_check_guard = False

    def _start_drive_driver(self):
        self._stop_observer()
        self._set_observe_checked(False)
        self.observe_check.setEnabled(False)
        self.driver = self._make_teleop_driver(move_ms=100)
        self.driver.start()
        self.teleop = True
        self.setWindowTitle("⚠ Revo2 遥操作 — 正在驱动真手 (DRIVE)")

    def _stop_drive_driver(self):
        drv = self.driver
        self.driver = None
        drv.stop()
        drv.join(timeout=5.0)
        self.observe_check.setEnabled(True)
        self.setWindowTitle(
            "Revo2 遥操作预览 — 画面=实际指令 (只读, 不驱动真手)"
            if self.teleop else
            "Virdyn 手套 + Revo2 机械手 — 手套零校准 / Revo2校准预览 (只读)")

    def _on_drive_toggle(self, checked):
        """Handle the in-window drive checkbox.

        ON (checked=True) -> show a confirmation dialog; on OK lazily construct
            a TeleopDriver and start it; on Cancel revert the checkbox to
            unchecked (using the guard to suppress this handler re-firing).
            self.teleop is also forced True so the tick path renders the
            commanded 6-vector and submits it to the driver.

        OFF (checked=False) -> stop the running driver and JOIN (so the safety-
            home open_hand+close serial finishes before we return to viz-only).
            self.driver is cleared.

        If self._drive_check_guard is True the toggle was triggered by code
        (not a user click), so we do nothing: the caller is responsible for
        wiring up state itself.
        """
        if getattr(self, "_drive_check_guard", False):
            return
        if getattr(self, "skeleton_task_mode", False):
            self._revert_drive_check()
            return
        if checked:
            if self.driver is not None:
                return  # already running (e.g. main() preset on --drive --yes)
            if not self._confirm_enable_drive():
                self._revert_drive_check()
                return
            self._start_drive_driver()
        else:
            if self.driver is None:
                return
            self._stop_drive_driver()

    def closeEvent(self, ev):
        if self.driver is not None:
            self.driver.stop()
            self.driver.join(timeout=5.0)
        self._stop_observer()
        self.reader.stop()
        super().closeEvent(ev)
