"""Calibration handlers mixed into :mod:`glove_viz`.

The main visualization class owns the Qt widgets and render loop. This mixin
keeps the C/V/B/G/N calibration key handlers together so the main file does
not become the dumping ground for every calibration workflow detail.
"""
import math
import os
import time

from revo2_control.calibration_status import (
    calibration_tag,
    persist_calibration_status,
)
from revo2_control.hand_calibration_capture import (
    capture_best_full_opposition,
    capture_best_thumb_bend,
    thumb_bend_capture_diagnostics,
    thumb_opposition_capture_diagnostics,
)
from revo2_control.hand_calibration_finger_capture import capture_full_fist
from revo2_control.hand_calibration_constants import CURRENT_SIGNAL_VERSION
from revo2_control.hand_calibration_model import HandCalibration
from revo2_control.hand_calibration_persistence import save_calibration
from revo2_control.hand_calibration_pinch import capture_pinch
from revo2_control.hand_calibration_rest_capture import capture_rest
from revo2_control.glove_stream import ReplayFrameSource


CALIBRATION_MAX_AGE_MS = 250.0
CALIBRATION_HISTORY_NS = 1_500_000_000


class GloveVizCalibrationMixin:
    def _selected_calibration(self):
        side = getattr(self, "calibration_side", "right")
        if side not in ("right", "left"):
            raise ValueError("invalid selected calibration side {!r}".format(side))
        calibration = getattr(self, "calibrations", {}).get(side)
        if calibration is None:
            raise ValueError("missing {} calibration object".format(side))
        if calibration.side != side:
            raise ValueError(
                "{} slot contains {} calibration".format(side, calibration.side))
        if calibration.signal_version != CURRENT_SIGNAL_VERSION:
            raise ValueError(
                "{} calibration signal_version={} is not current v{}".format(
                    side, calibration.signal_version, CURRENT_SIGNAL_VERSION))
        if getattr(self, "calibration", None) is not calibration:
            raise ValueError(
                "selected {} calibration alias is inconsistent".format(side))
        return calibration

    def _set_calibration_side(self, side, *, announce=True):
        if side not in ("right", "left"):
            raise ValueError("invalid calibration side {!r}".format(side))
        calibration = self.calibrations.get(side)
        if calibration is None or calibration.side != side:
            raise ValueError("cannot select invalid {} calibration".format(side))
        self.calibration_side = side
        self.calibration = calibration
        buffers = getattr(self, "_calib_frame_buffers", None)
        if buffers is not None:
            self._calib_frame_buffer = buffers[side]
        if announce:
            label = "左手(left)" if side == "left" else "右手(right)"
            self._calib_status = (
                "L: 当前校准侧={}；C/V/B/G/N/Shift+R 只读写该侧"
                .format(label))

    def _toggle_calibration_side(self):
        side = "left" if self.calibration_side == "right" else "right"
        self._set_calibration_side(side)

    def _reader_calibration_frame(self, side):
        if side == "right":
            getter = getattr(self.reader, "latest", None)
        else:
            getter = getattr(self.reader, "latest_left", None)
        return getter() if getter is not None else None

    def _calibration_now_ns(self):
        clock = getattr(self.reader, "_monotonic_ns", None)
        return clock() if callable(clock) else time.monotonic_ns()

    def _is_trusted_calibration_replay(self):
        # Replay timestamps belong to the receiver that made the recording and
        # cannot be compared with this process's monotonic clock. Keep this
        # bypass bound to the concrete replay source, never to a duck-typed live
        # reader that merely lacks a freshness API.
        return isinstance(self.reader, ReplayFrameSource)

    @staticmethod
    def _fresh_at(frame, now_ns, max_age_ms=CALIBRATION_MAX_AGE_MS):
        if frame is None or not bool(getattr(frame, "is_update", True)):
            return False
        received = getattr(frame, "recv_monotonic_ns", None)
        if type(received) is not int or received < 0:
            return False
        age_ns = now_ns - received
        return 0 <= age_ns < int(max_age_ms * 1_000_000)

    @staticmethod
    def _validate_calibration_frame(frame, side):
        frame_side = getattr(frame, "side", None)
        if frame_side != side:
            raise ValueError(
                "{} calibration received frame side={!r}".format(
                    side, frame_side))

    def _selected_calibration_frame(self):
        side = self.calibration_side
        frame = self._reader_calibration_frame(side)
        if frame is not None:
            self._validate_calibration_frame(frame, side)
        return frame

    def _selected_fresh_calibration_sample(self):
        """Return ``(frame, anchor_ns, trusted_replay)`` for the selected side."""
        side = self.calibration_side
        if self._is_trusted_calibration_replay():
            frame = self._reader_calibration_frame(side)
            if frame is not None:
                self._validate_calibration_frame(frame, side)
                if not bool(getattr(frame, "is_update", True)):
                    frame = None
            anchor = getattr(frame, "recv_monotonic_ns", None)
            if type(anchor) is not int or anchor < 0:
                anchor = None
            return frame, anchor, True

        accessor_name = (
            "latest_fresh" if side == "right" else "latest_left_fresh")
        accessor = getattr(self.reader, accessor_name, None)
        if not callable(accessor):
            raise ValueError(
                "live {} source has no {} freshness API".format(
                    side, accessor_name))
        now_ns = self._calibration_now_ns()
        frame = accessor(CALIBRATION_MAX_AGE_MS, now_ns)
        if frame is not None:
            self._validate_calibration_frame(frame, side)
            # Do not blindly trust third-party accessors. The built-in reader
            # has the same strict <250 ms boundary; this duplicate guard keeps
            # custom live sources from returning a stale sample as fresh.
            if not self._fresh_at(frame, now_ns):
                frame = None
        return frame, now_ns, False

    def _selected_fresh_calibration_frame(self):
        frame, _anchor_ns, _trusted_replay = \
            self._selected_fresh_calibration_sample()
        return frame

    def _selected_calibration_buffer(self):
        side = self.calibration_side
        try:
            return self._calib_frame_buffers[side]
        except (AttributeError, KeyError) as exc:
            raise ValueError(
                "missing {} calibration frame buffer".format(side)) from exc

    def _buffer_calibration_frame(self, side, frame):
        if frame is None:
            return
        try:
            self._validate_calibration_frame(frame, side)
        except ValueError as exc:
            self._calib_status = "拒绝错侧校准帧: {}".format(exc)
            return
        buffer = self._calib_frame_buffers[side]
        if buffer:
            previous = buffer[-1]
            if (getattr(previous, "recv_monotonic_ns", None)
                    == getattr(frame, "recv_monotonic_ns", None)
                    and getattr(previous, "frame_index", None)
                    == getattr(frame, "frame_index", None)):
                return
        buffer.append(frame)

    def _calibration_action_disabled(self, key):
        """Keep the explicit no-calibration diagnostic process immutable."""
        if getattr(self, "driver", None) is not None:
            self._calib_status = (
                "{}: DRIVE 模式禁止校准写入/重置；内存和文件保持不变"
                .format(key))
            return True
        if getattr(self, "_use_saved_calibration", True):
            return False
        self._calib_status = (
            "{}: 本次 --ignore-revo2-calibration 已禁用校准写入；"
            "保存文件保持不变".format(key))
        return True

    def _reset_retarget_state(self, side=None):
        """Reset/rebind only the side whose calibration was mutated."""
        side = self.calibration_side if side is None else side
        controller = getattr(self, "retargeters", {}).get(side)
        if controller is None:
            return
        calibration = self.calibrations.get(side)
        if controller.calibration is calibration:
            controller.reset()
        else:
            controller.set_calibration(calibration)

    def _clear_calib_frame_buffer(self):
        try:
            self._selected_calibration_buffer().clear()
        except (AttributeError, ValueError):
            pass

    def _calib_capture_frames(self):
        side = self.calibration_side
        latest, anchor_ns, trusted_replay = \
            self._selected_fresh_calibration_sample()
        if latest is None:
            return []
        frames = []
        for frame in self._selected_calibration_buffer():
            self._validate_calibration_frame(frame, side)
            if not bool(getattr(frame, "is_update", True)):
                continue
            received = getattr(frame, "recv_monotonic_ns", None)
            if trusted_replay and anchor_ns is None:
                # Legacy right-only replay fixtures predate receiver timestamps.
                frames.append(frame)
                continue
            if type(received) is not int or received < 0 or anchor_ns is None:
                continue
            age_ns = anchor_ns - received
            if 0 <= age_ns <= CALIBRATION_HISTORY_NS:
                frames.append(frame)
        if not frames or frames[-1] is not latest:
            frames.append(latest)
        return frames

    def _calibration_tag(self):
        if getattr(self, "skeleton_task_mode", False):
            return "映射: 七姿态 skeleton-task（左右独立 bundle，仿真只读）"
        calibration = self._selected_calibration()
        label = "LEFT(左手)" if self.calibration_side == "left" else "RIGHT(右手)"
        return "校准侧: {} | {}".format(
            label, calibration_tag(calibration, self._calib_status))

    def _calibrated_palm_basis(self):
        calibration = self._selected_calibration()
        if (calibration.has_rest
                and calibration.palm_basis is not None):
            return calibration.palm_basis
        return None

    def _save_calibration_status(self, success_status, failure_prefix):
        try:
            calibration = self._selected_calibration()
        except ValueError as exc:
            self._calib_status = "{}: {}".format(failure_prefix, exc)
            return False
        side = self.calibration_side

        def _strict_save(value, path):
            save_calibration(
                value,
                path,
                expected_side=side,
                require_current_signal=True,
            )

        ok, self._calib_status = persist_calibration_status(
            calibration,
            self._calibration_path(side),
            save_func=_strict_save,
            success_status=success_status,
            failure_prefix=failure_prefix,
        )
        return ok

    def _on_calibrate_rest(self):
        if self._calibration_action_disabled("C"):
            return
        try:
            calibration = self._selected_calibration()
            frame = self._selected_fresh_calibration_frame()
        except ValueError as exc:
            self._calib_status = "C: 拒绝校准: {}".format(exc)
            return
        if frame is None:
            self._calib_status = "C: 当前{}没有手套数据 — 戴上手套再按".format(
                self.calibration_side)
            return
        self._reset_retarget_state()
        try:
            capture_rest(calibration, frame)
        except Exception as e:
            self._calib_status = "C 校准失败: {}".format(e)
            return
        pb = calibration.palm_basis or {}
        rms = pb.get("rms_coplanarity_err", 0.0)
        wrist_off_deg = math.degrees(pb.get("wrist_off_identity_rad", 0.0))
        warn = ""
        if rms > 0.02:
            warn = "  ⚠ 4 指根共面偏差 {:.3f}m 偏大 — 重摆手再按 C".format(rms)
        success_status = (
            "C: rest 已记录 (4 指根共面偏差 {:.4f}m, 手腕偏 identity {:.0f}°)."
            "{}\n   下一步: V=拇指根部横扫对掌(少弯曲), B=拇指弯, G=4 指握拳"
            .format(rms, wrist_off_deg, warn))
        ok = self._save_calibration_status(
            success_status=success_status,
            failure_prefix="C 已记录但写盘失败",
        )
        if not ok:
            return
        self._clear_calib_frame_buffer()

    def _on_reset_calibration(self):
        if self._calibration_action_disabled("Shift+R"):
            return
        try:
            self._selected_calibration()
        except ValueError as exc:
            self._calib_status = "Shift+R: 拒绝重置: {}".format(exc)
            return
        side = self.calibration_side
        self.calibration = HandCalibration(side=side)
        self.calibrations[side] = self.calibration
        self._reset_retarget_state()
        self._clear_calib_frame_buffer()
        path = self._calibration_path(side)
        try:
            if os.path.exists(path):
                os.remove(path)
        except OSError as e:
            self._calib_status = (
                "校准已重置 (内存) 但删除文件失败: {}".format(e))
            return
        self._calib_status = (
            "{} 校准已重置 — 重做 C/V/B/G 四步"
            " (V=拇指根部横扫对掌少弯曲, B=拇指向掌心卷)".format(side))

    def _on_calibrate_thumb_bend(self):
        if self._calibration_action_disabled("B"):
            return
        try:
            calibration = self._selected_calibration()
            frames = self._calib_capture_frames()
        except ValueError as exc:
            self._calib_status = "B: 拒绝校准: {}".format(exc)
            return
        if not frames:
            self._calib_status = "B: 当前{}没有手套数据 — 戴上手套再按".format(
                self.calibration_side)
            return
        self._reset_retarget_state()
        try:
            used = capture_best_thumb_bend(calibration, frames)
        except Exception as e:
            self._calib_status = "B 校准失败: {}".format(e)
            self._clear_calib_frame_buffer()
            return
        if used is None:
            diag = thumb_bend_capture_diagnostics(calibration, frames)
            sep = diag.get("best_separation_deg")
            req = diag.get("required_separation_deg")
            motion = diag.get("best_motion_deg")
            if sep is None:
                sep_txt = "未测到可比较的 V/B 夹角"
            else:
                sep_txt = "最大V/B夹角{:.1f}°，要求≥{:.1f}°".format(
                    float(sep), float(req))
            if motion is not None:
                sep_txt = "{}；最大拇指动作{:.1f}°".format(
                    sep_txt, float(motion))
            self._calib_status = (
                "B 校准失败: 没找到与 V 可分离的拇指弯曲 ({}) — "
                "先重按 C/V；B 时拇指向掌心卷、不要横扫，保持约1秒再按 B"
                .format(sep_txt))
            self._clear_calib_frame_buffer()
            return
        ok = self._save_calibration_status(
            success_status=(
                "B: 拇指弯 (向掌心卷, 不外扫) 已记录 (取最佳帧) — 拇指独立增益已生效"),
            failure_prefix="B 已记录但写盘失败",
        )
        if not ok:
            return
        self._clear_calib_frame_buffer()

    def _on_calibrate_pinch(self):
        if self._calibration_action_disabled("N"):
            return
        try:
            calibration = self._selected_calibration()
            fr = self._selected_fresh_calibration_frame()
        except ValueError as exc:
            self._calib_status = "N: 拒绝校准: {}".format(exc)
            return
        if fr is None:
            self._calib_status = "N: 当前{}无手套帧 — 戴上手套再按".format(
                self.calibration_side)
            return
        self._reset_retarget_state()
        try:
            capture_pinch(calibration, fr)
        except Exception as e:
            self._calib_status = "N 校准失败: {}".format(e)
            return
        self._save_calibration_status(
            success_status="N: 捏合基准已记录 (d={:.3f})".format(
                calibration.pinch_ref_d),
            failure_prefix="N 已记录但写盘失败",
        )

    def _on_calibrate_full_fist(self):
        if self._calibration_action_disabled("G"):
            return
        try:
            calibration = self._selected_calibration()
            frame = self._selected_fresh_calibration_frame()
        except ValueError as exc:
            self._calib_status = "G: 拒绝校准: {}".format(exc)
            return
        if frame is None:
            self._calib_status = "G: 当前{}没有手套数据 — 戴上手套再按".format(
                self.calibration_side)
            return
        self._reset_retarget_state()
        try:
            capture_full_fist(calibration, frame)
        except ValueError as e:
            self._calib_status = "G 校准失败: {}".format(e)
            return
        except Exception as e:
            self._calib_status = "G 校准失败: {}".format(e)
            return
        self._save_calibration_status(
            success_status=(
                "G: 握拳 (4 指蜷缩, 拇指放外侧或自然伸直) 已记录 — 长指独立增益已生效"),
            failure_prefix="G 已记录但写盘失败",
        )

    def _on_calibrate_full_opposition(self):
        if self._calibration_action_disabled("V"):
            return
        try:
            calibration = self._selected_calibration()
            frames = self._calib_capture_frames()
        except ValueError as exc:
            self._calib_status = "V: 拒绝校准: {}".format(exc)
            return
        if not frames:
            self._calib_status = "V: 当前{}没有手套数据 — 戴上手套再按".format(
                self.calibration_side)
            return
        self._reset_retarget_state()
        try:
            used = capture_best_full_opposition(calibration, frames)
        except Exception as e:
            self._calib_status = "V 校准失败: {}".format(e)
            self._clear_calib_frame_buffer()
            return
        if used is None:
            diag = thumb_opposition_capture_diagnostics(calibration, frames)
            swing = diag.get("max_swing_deg")
            req = diag.get("required_swing_deg")
            if swing is None:
                swing_txt = "未测到可比较的对掌变化"
            else:
                swing_txt = "最大对掌变化{:.1f}°，要求≥{:.1f}°".format(
                    float(swing), float(req))
            self._calib_status = (
                "V 校准失败: 拇指对掌信号太小 ({}) — "
                "先重按 C，自然放松后用舒适最大对掌保持约1秒再按 V"
                .format(swing_txt))
            self._clear_calib_frame_buffer()
            return
        ok = self._save_calibration_status(
            success_status="V: 拇指根部横扫对掌已记录 (取最佳帧) — 已生效",
            failure_prefix="V 已记录但写盘失败",
        )
        if not ok:
            return
        self._clear_calib_frame_buffer()
