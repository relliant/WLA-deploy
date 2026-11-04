"""Authoritative Revo2 preview and teleop update paths for ``glove_viz``.

Both modes render the exact per-side ``Revo2RetargetController.positions6_raw``
result.  Replay is the only exception: its recorded six-channel command is
already authoritative and is passed through (after the same safety clamp)
without being solved a second time.
"""
import math
import time

from revo2_control import revo2_urdf
from revo2_control.safety import clamp_positions
from revo2_control.skeleton_task_command import (
    skeleton_task_model_raw_to_hardware_raw,
)
from glove_viz_revo2_sources import revo2_source_label


REVO2_PREVIEW_MAX_AGE_MS = 250.0
_SIDES = ("right", "left")
_FINGER_LABELS = ("食", "中", "无", "小")


class GloveVizRevo2TickMixin:
    """Per-frame owner of the one glove-to-six-channel GUI boundary."""

    def _tick_skeleton_task_viz(self, sample, runtime_error=""):
        """Render the exact atomic seven-pose mapping request, read-only.

        ``LiveDualSkeletonTaskSource`` already owns freshness, sensor quality,
        geometry validation, contact debounce, and left/right atomicity.  The
        preview renders the normalized intent represented by ``requested_raw``
        rather than the actuator slew result.  The seven-pose Thumb-flex model
        range is converted to hardware-equivalent raw before the current URDF
        consumes it, preserving the geometry used to fit the target table.
        """
        if sample is None:
            self.revo2_hud.setText(
                "七姿态新映射等待数据（仿真只读，不连接真手）\n{}"
                .format(runtime_error or "没有有效双手套原子帧"))
            return
        evidence = dict(sample.retarget_evidence or {})
        policy = evidence.get(
            "skeleton_live_policy",
            getattr(self, "skeleton_live_policy", "strict"),
        )
        if evidence.get("status") not in ("valid", "continuous_hold"):
            reason = evidence.get("reason", "unknown")
            self.revo2_hud.setText(
                "七姿态新映射暂不更新机械手（保持上一有效姿态） | {}\n"
                "R={} L={}"
                .format(
                    reason,
                    getattr(sample.right, "reason", ""),
                    getattr(sample.left, "reason", ""),
                ))
            return
        if evidence.get("status") == "continuous_hold":
            self.revo2_hud.setText(
                "七姿态连续保持（policy=sim-continuous；仍在500ms新鲜窗口）\n"
                "{} | R={} L={}".format(
                    evidence.get("reason", "no_new_atomic_pair"),
                    getattr(sample.right, "reason", ""),
                    getattr(sample.left, "reason", ""),
                )
            )
            return
        requested = evidence.get("requested_raw")
        active = evidence.get("active_contact", {})
        try:
            commands = {
                side: clamp_positions(
                    skeleton_task_model_raw_to_hardware_raw(requested[side])
                )
                for side in _SIDES
            }
        except Exception as exc:
            self.revo2_hud.setText(
                "七姿态新映射输出格式错误，未更新机械手: {}".format(exc))
            return
        # Validate both commands before updating either mesh.  This keeps the
        # displayed left/right pair from mixing two source callbacks.
        for side in _SIDES:
            self.revo2.update_from_positions(commands[side], side=side)
        self._last_retarget_commands = {
            side: {
                "positions": list(commands[side]),
                "raw": list(requested[side]),
                "source_tag": "seven-pose skeleton-task",
                "result": None,
            }
            for side in _SIDES
        }
        self._update_force_visuals()
        mapping_label = (
            "七姿态连续插值预览"
            if policy == "sim-continuous"
            else "七姿态严格支持域预览"
        )
        self.revo2_hud.setText(
            "{}（仿真只读；画面=映射归一化意图；policy={}） "
            "R={} L={}\n接触识别 R={} L={}"
            .format(
                mapping_label,
                policy,
                self._positions_text(self._last_retarget_commands["right"]),
                self._positions_text(self._last_retarget_commands["left"]),
                active.get("right") or "无",
                active.get("left") or "无",
            ))

    @staticmethod
    def _recorded_positions6(frame):
        """Return a replay command, ``None`` for a live 20-node frame."""
        if frame is None or not hasattr(frame, "target_valid"):
            return None
        positions = getattr(frame, "positions", None)
        try:
            valid_length = positions is not None and len(positions) == 6
        except TypeError:
            valid_length = False
        if not valid_length:
            return ()
        return positions

    def _retarget_now_ns(self):
        # GloveStreamReader accepts an injected monotonic clock in tests. Use
        # that same receiver-domain clock when present, and sample it only once
        # for the left/right pair.
        clock = getattr(self.reader, "_monotonic_ns", None)
        return clock() if callable(clock) else time.monotonic_ns()

    def _reset_retarget_side(self, side, reason):
        self.retargeters[side].reset()
        self._last_retarget_results[side] = None
        self._retarget_errors[side] = reason

    def _fresh_retarget_frame(self, side, frame, now_ns):
        """Apply freshness only to live frames; replay clocks are unrelated."""
        if self._recorded_positions6(frame) is not None:
            return frame, ""
        if frame is None:
            return None, "missing_or_stale"
        accessor_name = "latest_fresh" if side == "right" else "latest_left_fresh"
        accessor = getattr(self.reader, accessor_name, None)
        if not callable(accessor):
            return None, "live_source_has_no_freshness_api"
        fresh = accessor(REVO2_PREVIEW_MAX_AGE_MS, now_ns)
        if fresh is None:
            return None, "missing_or_stale"
        return fresh, ""

    def _retarget_positions_for_side(self, side, frame, invalid_reason=""):
        """Return one safe command dict, or ``None`` after a side-local reset."""
        controller = self.retargeters[side]
        if frame is None:
            self._reset_retarget_side(side, invalid_reason or "missing_or_stale")
            return None
        frame_side = getattr(frame, "side", None)
        if frame_side is not None and frame_side != side:
            self._reset_retarget_side(
                side, "side_mismatch:{}_frame".format(frame_side))
            return None

        recorded = self._recorded_positions6(frame)
        if recorded is not None:
            if not bool(getattr(frame, "is_update", False)):
                self._reset_retarget_side(side, "replay_is_update_false")
                return None
            if not bool(getattr(frame, "target_valid", False)):
                self._reset_retarget_side(side, "replay_target_invalid")
                return None
            if len(recorded) != 6:
                self._reset_retarget_side(side, "replay_positions6_malformed")
                return None
            # The recording already contains the command that was produced at
            # collection time. Never reinterpret it as SDK landmarks/quats.
            try:
                raw = list(recorded)
                positions = clamp_positions(raw)
            except Exception as exc:
                self._reset_retarget_side(
                    side, "replay_positions6_error:{}".format(exc))
                return None
            self._reset_retarget_side(side, "")
            return {
                "positions": positions,
                "raw": raw,
                "source_tag": "replay记录位置",
                "result": None,
            }

        if not bool(getattr(frame, "is_update", True)):
            self._reset_retarget_side(side, "live_is_update_false")
            return None

        # These calls are idempotent. They also make source/calibration changes
        # explicit stream discontinuities without any silent SDK->quat fallback.
        try:
            controller.set_source(self.revo2_source)
            controller.set_calibration(self.calibrations[side])
            result = controller.update(frame)
        except Exception as exc:
            self._reset_retarget_side(side, "solve_error:{}".format(exc))
            return None
        positions = list(result.positions6_raw)
        self._last_retarget_results[side] = result
        self._retarget_errors[side] = ""
        return {
            "positions": positions,
            "raw": list(result.positions6_raw),
            "source_tag": revo2_source_label(result.source_used),
            "result": result,
        }

    def _retarget_pair(self, fr, fl):
        now_ns = self._retarget_now_ns()
        pair = {}
        for side, frame in (("right", fr), ("left", fl)):
            try:
                fresh, reason = self._fresh_retarget_frame(side, frame, now_ns)
            except Exception as exc:
                fresh = None
                reason = "freshness_error:{}".format(exc)
            pair[side] = self._retarget_positions_for_side(side, fresh, reason)
        self._last_retarget_commands = pair
        return pair

    def _render_retarget_pair(self, pair):
        """The shared renderer used by both ordinary preview and teleop."""
        for side in _SIDES:
            command = pair.get(side)
            if command is not None:
                self.revo2.update_from_positions(command["positions"], side=side)
        self._update_force_visuals()

    def _retarget_diag_text(self, side):
        error = self._retarget_errors.get(side, "")
        result = self._last_retarget_results.get(side)
        if result is None:
            return "{}: {}".format(
                "R" if side == "right" else "L", error or "replay直通")
        diag = result.diagnostics
        distances = " ".join(
            "{}={:.3f}".format(label, value)
            for label, value in zip(
                _FINGER_LABELS, diag.normalized_tip_distances))
        active = diag.active_finger or "无"
        overlay = "已作用" if diag.overlay_applied else (
            "待诊断/关闭" if not diag.overlay_enabled else "未触发")
        return "{}: d[{}] 最近={} w={:.2f} overlay={}".format(
            "R" if side == "right" else "L",
            distances,
            active,
            diag.blend_weight,
            overlay,
        )

    @staticmethod
    def _positions_text(command):
        if command is None:
            return "--"
        return "[{}]".format(" ".join(str(value) for value in command["positions"]))

    def _tick_revo2_viz(self, fr, fl):
        """Read-only dual preview from the same six-channel commands as teleop."""
        pair = self._retarget_pair(fr, fl)
        self._render_retarget_pair(pair)
        calib_tag = self._calibration_tag()
        if pair["right"] is None and pair["left"] is None:
            self.revo2_hud.setText(
                "等待有效手套数据... (frames={}) | Revo2 双手网格 (只读)\n{}\n{}\n{}\n{}"
                .format(
                    self.reader.frame_count,
                    self._retarget_diag_text("right"),
                    self._retarget_diag_text("left"),
                    calib_tag,
                    self._hand_observation_text()))
            return
        self.revo2_hud.setText(
            "Revo2 六通道校准预览 (画面=positions6_raw, 只读) "
            "R={} L={} | 来源={} [K切换]\n{}\n{}\n{}\n{}"
            .format(
                self._positions_text(pair["right"]),
                self._positions_text(pair["left"]),
                revo2_source_label(self.revo2_source),
                self._retarget_diag_text("right"),
                self._retarget_diag_text("left"),
                calib_tag,
                self._hand_observation_text()))

    def _teleop_drive_tag(self):
        if self.driver is None:
            return "只读不驱动真手"
        if self.driver.connected:
            return "驱动真手中"
        if self.driver.error is not None:
            return "驱动失败: {}".format(self.driver.error)
        return "连接中"

    def _teleop_thumb_hud_fields(self, pos, raw_pos):
        thumb_angles = revo2_urdf.revo2_joint_angles_from_positions(
            pos, tree=self._teleop_tree, side="right")
        result = self._last_retarget_results.get("right")
        if result is None:
            distances = (None,) * 4
            active = "replay"
            blend = 0.0
            overlay = False
        else:
            diag = result.diagnostics
            distances = diag.normalized_tip_distances
            active = diag.active_finger or "无"
            blend = diag.blend_weight
            overlay = diag.overlay_applied
        return {
            "meta_deg": math.degrees(
                thumb_angles.get("right_thumb_metacarpal_joint", 0.0)),
            "prox_deg": math.degrees(
                thumb_angles.get("right_thumb_proximal_joint", 0.0)),
            "dist_deg": math.degrees(
                thumb_angles.get("right_thumb_distal_joint", 0.0)),
            "thumb_clamp_txt": "拇raw->sent={}->{}".format(
                int(round(float(raw_pos[0]))), int(pos[0])),
            "distances": distances,
            "active": active,
            "blend": blend,
            "overlay": overlay,
        }

    @staticmethod
    def _format_distance(value):
        return "--" if value is None else "{:.3f}".format(value)

    def _format_teleop_hud(self, pos, drive_tag, source_tag, calib_tag,
                           obs_text, thumb):
        distance_text = " ".join(
            "{}={}".format(label, self._format_distance(value))
            for label, value in zip(_FINGER_LABELS, thumb["distances"]))
        return (
            "Revo2 遥操作 (画面=实际六通道指令) 发送位置="
            "[拇{} 对{} 食{} 中{} 无{} 小{}] | {} | 来源={} [K切换]\n"
            "{}\n{}\n"
            "拇指 3 关节角(度, 实发): metacarpal={:.0f} proximal={:.0f} "
            "distal={:.0f} | {}\n"
            "归一化指尖距离 {} | 最近={} w={:.2f} overlay={}"
            .format(
                pos[0], pos[1], pos[2], pos[3], pos[4], pos[5], drive_tag,
                source_tag,
                calib_tag,
                obs_text,
                thumb["meta_deg"], thumb["prox_deg"], thumb["dist_deg"],
                thumb["thumb_clamp_txt"],
                distance_text, thumb["active"], thumb["blend"],
                "已作用" if thumb["overlay"] else "关闭/未触发"))

    def _handle_missing_teleop_frame(self):
        self.last_positions = None
        self.revo2_hud.setText(
            "等待有效右手数据，不发送新指令 (frames={}) | Revo2 遥操作\n{}\n{}\n{}\n{}"
            .format(
                self.reader.frame_count,
                self._retarget_diag_text("right"),
                self._retarget_diag_text("left"),
                self._calibration_tag(),
                self._hand_observation_text()))

    def _prepare_teleop_command(self, command):
        # Controller/replay paths are already clamped. Keep this second clamp
        # at the final render/driver boundary as defence in depth.
        raw_pos = list(command["raw"])
        pos = clamp_positions(command["positions"])
        self.last_positions = pos
        return pos, raw_pos, command["source_tag"]

    def _render_teleop_command(self, pair):
        self._render_retarget_pair(pair)

    def _submit_teleop_command(self, pos):
        if self.driver is not None:
            self.driver.submit(pos)  # MOVES ONLY THE RIGHT REAL HAND

    def _update_teleop_hud(self, pos, raw_pos, source_tag):
        thumb_hud = self._teleop_thumb_hud_fields(pos, raw_pos)
        self.revo2_hud.setText(self._format_teleop_hud(
            pos,
            self._teleop_drive_tag(),
            source_tag,
            self._calibration_tag(),
            self._hand_observation_text(),
            thumb_hud,
        ))

    def _tick_teleop(self, fr, fl):
        """Render both authoritative commands; optionally submit right only."""
        pair = self._retarget_pair(fr, fl)
        self._render_teleop_command(pair)
        command = pair["right"]
        if command is None:
            self._handle_missing_teleop_frame()
            return
        pos, raw_pos, source_tag = self._prepare_teleop_command(command)
        self._submit_teleop_command(pos)
        self._update_teleop_hud(pos, raw_pos, source_tag)
