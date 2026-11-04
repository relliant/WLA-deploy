"""Real-time 3D visualization of the Virdyn glove and Revo2 preview.

Tab 1 opens in Studio real-orientation mode (flatten=False). The default
point-line skeleton reads revo2_control.glove_landmarks.landmarks_from_frame in
auto mode: valid SDK position[20][3] is used first, and quaternion FK is the
fallback. Press J to force SDK position / quaternion FK / articulated FK
diagnostics. Press F to switch to the palm-flatten top-down check view.

The SDK emits quats under WS_Unity (virdyn.initial() default), no flip/repack.
Studio renders the hand without a per-user calibration step, and Tab 1 follows
that model. Revo2 calibration keys affect the Tab 2 robot preview/teleop solve,
not the glove point-line skeleton.

ALL interaction is IN THE GUI via the KEYBOARD + on-screen prompts (the user
wears the glove and watches the Orin screen; they cannot use a terminal):

    F : toggle 摊平正视 / palm-flatten top-down (palm faces the camera, all 5
        fingers fan out clearly regardless of wrist heading) vs the default real
        3D hand orientation (Studio scene).
    R : reset camera to the default top-down flattened view.
    H : toggle the help overlay listing all keys.
    [ / ] : decrease / increase the gap between the two hands.
    P : print the current camera params (for hard-coding a tuned view).
    Arrow keys / WASD : orbit the camera (azimuth / elevation).
    Q / E  or  + / - : zoom (camera distance) out / in.

Both hands are separated along the in-plane lateral (Y) axis so they sit side by
side without overlap. Node spheres are colored by sensor_state (1=green Well,
4=yellow BadMag, else grey). Bones follow SKELETON_EDGES; the 5 fingertip End
points are drawn as smaller spheres.

READ-ONLY by default: the hand will not move unless --drive is explicitly used.

Run on the Orin desktop (window appears on the attached monitor):
    DISPLAY=:1 QT_QPA_PLATFORM=xcb ~/workspace/revo2/.venv/bin/python examples/glove_viz.py
"""
import os
import sys

if __name__ == "__main__":
    from glove_viz_bootstrap import main
    sys.exit(main(sys.argv))

import pyqtgraph as pg
from pyqtgraph.Qt import QtCore, QtWidgets
import pyqtgraph.opengl as gl

from revo2_control.frame_source import (
    DEFAULT_MHAND_SO as SO,
    build_frame_source,
)
from revo2_control.hand_calibration_persistence import (
    default_calibration_path,
    load_calibration,
)
from revo2_control.hand_calibration_model import HandCalibration
from revo2_control.glove_skeleton import SKELETON_EDGES, validate_skeleton
from revo2_control.virdyn import NODES_HAND
from revo2_control.hand_observer import HandObserver
from revo2_control.teleop_driver import TeleopDriver
from glove_viz_observation import (
    hand_observation_text,
    latest_hand_observation,
)
from glove_viz_revo2_view import (
    CAM_REVO2,
    CAM_REVO2_CENTER,
    REVO2_SOLVE_SOURCES,
    REVO2_SOURCE_SDK_POSITION,
    Revo2UrdfView,
)
from glove_viz_hand_skeleton import (
    HAND_GAP,
    HandSkeleton,
)
from glove_viz_text import KEY_LEGEND as _KEY_LEGEND
from glove_viz_calibration import GloveVizCalibrationMixin
from glove_viz_drive_controls import GloveVizDriveControlMixin
from glove_viz_revo2_ticks import GloveVizRevo2TickMixin
from glove_viz_view_controls import GloveVizViewControlsMixin
from glove_viz_startup import (
    _install_shutdown_signal_handlers,
    build_viz_argparser,
    prepare_calibration_paths,
)


# --- per-user calibration plumbing (C / V keys + auto load/save) ----------
def _calibration_path(side: str = "right") -> str:
    """Where the per-user calibration JSON lives. Monkeypatchable in tests."""
    return default_calibration_path(side)
class GloveViz(GloveVizDriveControlMixin,
               GloveVizRevo2TickMixin,
               GloveVizViewControlsMixin,
               GloveVizCalibrationMixin,
               QtWidgets.QMainWindow):
    def __init__(self, reader, teleop=False, driver=None, observer=None,
                 revo2_source=REVO2_SOURCE_SDK_POSITION,
                 use_saved_calibration=True, calibration_side="right",
                 calibration_paths=None, skeleton_task_source=None):
        super().__init__()
        self._init_runtime_state(
            reader, teleop, driver, observer, revo2_source,
            use_saved_calibration, calibration_side, calibration_paths,
            skeleton_task_source)
        self._set_window_title_for_mode()
        self.resize(1200, 860)

        # CENTRAL = a two-tab widget. Tab 1 'Glove' keeps the EXISTING glove
        # skeleton view (Studio/flatten modes, all keys) unchanged. Tab 2
        # 'Revo2' shows the Revo2 URDF skeleton driven LIVE from the SAME
        # reader. Both tabs are updated each tick (the shared GloveStreamReader
        # is read once per tick and fed to both).
        self.tabs = QtWidgets.QTabWidget()
        self.setCentralWidget(self.tabs)
        self._init_glove_tab()
        self._init_revo2_tab()

        # PRE-WARM: the first switch from Glove tab to Revo2 tab is slow
        # because the Revo2 GLViewWidget's first paintGL is when the 11 STL
        # link meshes upload to the GPU + the shader compiles. Force one
        # offscreen paint shortly after show() so the first user-triggered
        # tab switch hits cached GPU resources and feels instant.
        self._revo2_prewarmed = False
        QtCore.QTimer.singleShot(50, self._prewarm_revo2_view)

        self._install_shortcuts()
        self._start_render_timer()

    def _init_runtime_state(self, reader, teleop, driver, observer,
                            revo2_source, use_saved_calibration=True,
                            calibration_side="right", calibration_paths=None,
                            skeleton_task_source=None):
        self._init_io_state(
            reader, teleop, driver, observer, revo2_source,
            skeleton_task_source)
        self._init_calibration_state(
            use_saved_calibration, calibration_side, calibration_paths)
        self._init_revo2_solve_state()
        self._init_capture_state()
        self._init_view_state()

    def _init_io_state(self, reader, teleop, driver, observer, revo2_source,
                       skeleton_task_source=None):
        self.reader = reader
        self.skeleton_task_source = skeleton_task_source
        self.skeleton_task_mode = skeleton_task_source is not None
        self.skeleton_live_policy = getattr(
            skeleton_task_source, "skeleton_live_policy", None
        )
        self._skeleton_task_sample_error = ""
        # Teleop wiring (all optional; default = the original read-only viz):
        #   teleop=True  -> the Revo2 tab mesh is driven by the ACTUAL 6-vector
        #                   we would send to the hand (glove_frame_to_revo2_
        #                   positions_cf -> render via from_positions), so the
        #                   screen shows the commanded pose, not the raw-quat one.
        #   driver       -> a started TeleopDriver; if present each tick submits
        #                   the same 6-vector to the REAL hand (it MOVES).
        self.teleop = bool(teleop)
        self.driver = driver
        self.observer = observer
        self.revo2_source = (
            revo2_source if revo2_source in REVO2_SOLVE_SOURCES
            else REVO2_SOURCE_SDK_POSITION)
        self.last_positions = None  # most recent sent/computed 6-vector (HUD)

    def _init_calibration_state(self, use_saved_calibration=True,
                                calibration_side="right",
                                calibration_paths=None):
        # Load one independent object per physical side.  The preview must
        # never reuse the right calibration for the left solve: even an
        # uncalibrated object carries its side convention.  Calibration keys
        # default to the right for backward compatibility. The selected alias
        # can be switched explicitly without ever relabelling either object.
        if calibration_side not in ("right", "left"):
            raise ValueError(
                "calibration_side must be 'right' or 'left', got {!r}".format(
                    calibration_side))
        if calibration_paths is None:
            self._calibration_path = _calibration_path
            self._calibration_paths = None
        else:
            if set(calibration_paths) != {"right", "left"}:
                raise ValueError(
                    "calibration_paths must contain exactly left and right")
            resolved = {
                side: os.path.realpath(os.path.abspath(
                    os.path.expanduser(os.fspath(calibration_paths[side]))))
                for side in ("right", "left")
            }
            if resolved["right"] == resolved["left"]:
                raise ValueError(
                    "left and right calibration paths must be distinct")
            self._calibration_paths = resolved
            self._calibration_path = self._calibration_paths.__getitem__
        self.calibration_side = calibration_side
        self._use_saved_calibration = bool(use_saved_calibration)
        self.calibrations = {}
        rejected_sides = []
        for side in ("right", "left"):
            if self._use_saved_calibration:
                calibration = load_calibration(
                    self._calibration_path(side), side=side)
            else:
                calibration = HandCalibration(side=side)
            # load_calibration honours the side stored in an existing JSON.
            # Never feed a wrong-side file into the opposite hand: its joint
            # keys and captured basis are not safely relabelled.  Fall back to
            # a fresh uncalibrated object and surface the rejection in the HUD.
            if calibration.side != side:
                rejected_sides.append(side)
                calibration = HandCalibration(side=side)
            self.calibrations[side] = calibration
        self.calibration = self.calibrations[self.calibration_side]
        if not self._use_saved_calibration:
            self._calib_status = (
                "本次已忽略左右保存校准（文件未删除，使用对称未校准映射）")
        elif rejected_sides:
            self._calib_status = (
                "已忽略错侧校准文件: {} (使用未校准映射)".format(
                    ", ".join(rejected_sides)))
        else:
            # Short HUD-friendly status of the last calibration action.
            self._calib_status = ""

    def _init_revo2_solve_state(self):
        if self.skeleton_task_mode:
            # LiveDualSkeletonTaskSource owns the already-started reader and the
            # two seven-pose controllers.  Do not construct the legacy C/V/B/G
            # controllers in this explicit mode.
            self.retargeters = {}
            self._teleop_tree = None
            self._last_retarget_results = {"right": None, "left": None}
            self._last_retarget_commands = {"right": None, "left": None}
            self._retarget_errors = {"right": "", "left": ""}
            self._calib_status = "七姿态新映射已加载（仿真只读；policy={}）".format(
                self.skeleton_live_policy
            )
            return
        # One controller per physical side. Both normal preview and teleop use
        # these exact 6-channel results; nearest-tip overlay remains disabled
        # until the user's gated dual-hand per-finger diagnostic is accepted.
        from revo2_control.revo2_retarget import Revo2RetargetController
        self.retargeters = {
            side: Revo2RetargetController(
                side=side,
                source=self.revo2_source,
                calibration=self.calibrations[side],
            )
            for side in ("right", "left")
        }
        self._teleop_tree = self.retargeters["right"].tree
        self._last_retarget_results = {"right": None, "left": None}
        self._last_retarget_commands = {"right": None, "left": None}
        self._retarget_errors = {"right": "", "left": ""}

    def _init_capture_state(self):
        # Independent bounded buffers for calibration capture. The deque length
        # is only a memory cap: V/B apply the real 1.5-second receiver-timestamp
        # window at keypress, independent of this GUI's ~10 Hz render cadence.
        # Picking the best recent frame avoids missing a short thumb-sweep peak.
        from collections import deque
        self._calib_frame_buffers = {
            side: deque(maxlen=90) for side in ("right", "left")
        }
        # Compatibility alias for older right-only helpers/tests. It always
        # points at the explicitly selected side and is rebound on L-toggle.
        self._calib_frame_buffer = self._calib_frame_buffers[
            self.calibration_side]

    def _init_view_state(self):
        # DEFAULT = Studio scene: front perspective camera over a grid floor,
        # hand in its REAL orientation (de-yawed + centred). Press F to switch
        # to the top-down palm-flatten '5 fingers clear' check view.
        self.flatten = False
        self.show_help = False

    def _set_window_title_for_mode(self):
        if self.skeleton_task_mode:
            self.setWindowTitle("七姿态新映射 — 手套骨架 + Revo2 双手（仿真只读）")
        elif self.driver is not None:
            self.setWindowTitle("⚠ Revo2 遥操作 — 正在驱动真手 (DRIVE)")
        elif self.observer is not None:
            self.setWindowTitle("Revo2 可视化 — 观测触觉/力 (只读, 不驱动真手)")
        elif self.teleop:
            self.setWindowTitle("Revo2 遥操作预览 — 画面=实际指令 (只读, 不驱动真手)")
        else:
            self.setWindowTitle("Virdyn 手套 + Revo2 机械手 — 手套零校准 / Revo2校准预览 (只读)")

    def _init_glove_tab(self):
        glove_tab = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(glove_tab)
        layout.setContentsMargins(0, 0, 0, 0)

        # HUD (top): status + always-on key legend.
        self.hud = QtWidgets.QLabel("connecting...")
        self.hud.setStyleSheet(
            "font-family: monospace; font-size: 14px; padding: 6px; "
            "color: #ddd; background: rgba(0,0,0,0.55);")
        self.hud.setWordWrap(True)
        layout.addWidget(self.hud, 0)

        self.view = gl.GLViewWidget()
        self.view.setBackgroundColor(pg.mkColor(60, 63, 68))  # Studio-like grey
        layout.addWidget(self.view, 1)

        # Studio-style ground: a grid floor + a world-axis gizmo below the hands.
        self.grid = gl.GLGridItem(); self.grid.setSize(8, 8); self.grid.setSpacing(0.4, 0.4)
        self.grid.translate(0, 0, -1.6); self.view.addItem(self.grid)
        self.axis = gl.GLAxisItem(); self.axis.setSize(1.2, 1.2, 1.2)
        self.axis.translate(0, 0, -1.6); self.view.addItem(self.axis)

        validate_skeleton(SKELETON_EDGES)
        self.right = HandSkeleton(self.view, "right", +HAND_GAP, (0.4, 0.8, 1.0, 0.95))  # right cyan
        self.left = HandSkeleton(self.view, "left", -HAND_GAP, (1.0, 0.6, 0.4, 0.95))    # left orange

        self._apply_mode()  # camera + per-hand scale/gap for the current mode

        # Help overlay only (no calibration prompt — Studio needs none).
        self.overlay = QtWidgets.QLabel(self.view)
        self.overlay.setAlignment(QtCore.Qt.AlignCenter)
        self.overlay.setTextFormat(QtCore.Qt.RichText)
        self.overlay.setAttribute(QtCore.Qt.WA_TransparentForMouseEvents, True)
        self.overlay.setStyleSheet("background: transparent;")
        self._refresh_overlay()

        self.tabs.addTab(glove_tab, "手套 Glove")

    def _init_revo2_tab(self):
        revo2_tab = QtWidgets.QWidget()
        rlayout = QtWidgets.QVBoxLayout(revo2_tab)
        rlayout.setContentsMargins(0, 0, 0, 0)
        rlayout.addWidget(self._build_revo2_controls(), 0)
        self._init_revo2_hud(rlayout)
        self._init_revo2_scene(rlayout)
        self.tabs.addTab(revo2_tab, "机械手 Revo2")

    def _build_revo2_controls(self):
        # In-window DRIVE toggle: a default-OFF checkbox lets the user enable /
        # disable real-hand drive without restarting the viz. Toggling ON shows
        # a confirmation dialog before lazily constructing + starting a
        # TeleopDriver (so Revo2Hand is STILL never imported at module top);
        # toggling OFF stops + joins the driver so the safety-home open_hand+
        # close serial finishes before the GUI reverts to viz-only. The legacy
        # --drive --yes CLI path is preserved: main() pre-builds the driver and
        # main() will set this checkbox to True so the GUI shows one truth.
        controls = QtWidgets.QWidget()
        controls_layout = QtWidgets.QHBoxLayout(controls)
        controls_layout.setContentsMargins(0, 0, 0, 0)
        controls_layout.setSpacing(0)

        self.drive_check = QtWidgets.QCheckBox("启用驱动真手 (危险)")
        self.drive_check.setStyleSheet(
            "QCheckBox { font-family: monospace; font-size: 13px; "
            "padding: 6px; color: #ff8a80; background: rgba(0,0,0,0.55); }")
        self.drive_check.setChecked(self.driver is not None)
        self.drive_check.toggled.connect(self._on_drive_toggle)
        # _drive_check_guard suppresses the toggled handler when we ourselves
        # programmatically set the check state (e.g. on Cancel revert), so the
        # confirmation dialog doesn't re-fire in a loop.
        self._drive_check_guard = False
        if self.skeleton_task_mode:
            self.drive_check.setChecked(False)
            self.drive_check.setEnabled(False)
            self.drive_check.setText("七姿态预览：禁止驱动真手")
        controls_layout.addWidget(self.drive_check, 0)

        self.observe_check = QtWidgets.QCheckBox("触觉/力观测 (只读)")
        self.observe_check.setStyleSheet(
            "QCheckBox { font-family: monospace; font-size: 13px; "
            "padding: 6px; color: #80cbc4; background: rgba(0,0,0,0.55); }")
        self.observe_check.setChecked(self.observer is not None)
        self.observe_check.toggled.connect(self._on_observe_toggle)
        self._observe_check_guard = False
        if self.driver is not None:
            self.observe_check.setEnabled(False)
            self.observe_check.setToolTip("DRIVE 模式复用驱动连接观测, 不另开串口")
        if self.skeleton_task_mode:
            self.observe_check.setChecked(False)
            self.observe_check.setEnabled(False)
            self.observe_check.setText("七姿态预览：不连接串口")
        controls_layout.addWidget(self.observe_check, 0)
        controls_layout.addStretch(1)
        return controls

    def _init_revo2_hud(self, layout):
        self.revo2_hud = QtWidgets.QLabel("connecting...")
        self.revo2_hud.setStyleSheet(
            "font-family: monospace; font-size: 14px; padding: 6px; "
            "color: #ddd; background: rgba(0,0,0,0.55);")
        self.revo2_hud.setWordWrap(True)
        layout.addWidget(self.revo2_hud, 0)

    def _init_revo2_scene(self, layout):
        self.revo2_view = gl.GLViewWidget()
        self.revo2_view.setBackgroundColor(pg.mkColor(60, 63, 68))
        layout.addWidget(self.revo2_view, 1)
        # fixed camera framing the ~0.16 m URDF hand (aim at the hand centroid)
        self.revo2_view.opts['fov'] = 50.0
        self.revo2_view.setCameraPosition(pos=pg.Vector(*CAM_REVO2_CENTER),
                                          **CAM_REVO2)
        # small grid/axis gizmo at the base, like the glove scene
        rgrid = gl.GLGridItem(); rgrid.setSize(0.3, 0.3); rgrid.setSpacing(0.03, 0.03)
        self.revo2_view.addItem(rgrid)
        raxis = gl.GLAxisItem(); raxis.setSize(0.05, 0.05, 0.05)
        self.revo2_view.addItem(raxis)
        # build the URDF skeleton view (parses the URDF; READ-ONLY)
        self.revo2 = Revo2UrdfView(self.revo2_view)

    def _start_render_timer(self):
        self.timer = QtCore.QTimer()
        self.timer.timeout.connect(self.tick)
        # The seven-pose source's continuity, debounce, and slew semantics are
        # designed for SONIC's 50 Hz loop. Legacy rendering keeps its existing
        # 10 Hz cadence.
        self.timer.start(20 if self.skeleton_task_mode else 100)

    # ----- per-frame --------------------------------------------------------
    def tick(self):
        # ONE read of the shared reader per tick. Render only the active tab so
        # the Jetson UI thread does not spend every frame updating two GL scenes.
        flatten = self.flatten
        active_tab = self.tabs.currentIndex()
        render_glove_tab = active_tab == 0
        render_revo2_tab = active_tab == 1 or self.driver is not None or self.teleop
        skeleton_sample = None
        if self.skeleton_task_mode:
            try:
                skeleton_sample = self.skeleton_task_source.sample(
                    self._retarget_now_ns())
                self._skeleton_task_sample_error = ""
            except Exception as exc:
                self._skeleton_task_sample_error = (
                    "{}:{}".format(type(exc).__name__, exc))
            fr = None if skeleton_sample is None else skeleton_sample.right.frame
            fl = None if skeleton_sample is None else skeleton_sample.left.frame
        else:
            fr = self.reader.latest()     # RIGHT hand: glove view + Revo2 tab
            fl = self.reader.latest_left()
        # Feed two side-owned capture buffers. Wrong/missing side identity is
        # rejected before it can contaminate C/V/B/G calibration evidence.
        if not self.skeleton_task_mode:
            self._buffer_calibration_frame("right", fr)
            self._buffer_calibration_frame("left", fl)
        if render_glove_tab:
            self.right.update(fr, flatten)
            self.left.update(fl, flatten)

        # --- Tab 2: Revo2 URDF skeleton, driven by the RIGHT glove frame ---
        if render_revo2_tab:
            if self.skeleton_task_mode:
                self._tick_skeleton_task_viz(
                    skeleton_sample, self._skeleton_task_sample_error)
            elif self.teleop:
                self._tick_teleop(fr, fl)
            else:
                self._tick_revo2_viz(fr, fl)

        ref = fr or fl
        calib_tag = self._calibration_tag()
        face_mode = "摊平五指(俯视)" if flatten else "真实朝向(Studio场景)"
        # Show the J-cycle source in both Studio and flatten modes. SDK position
        # mode still uses the raw 20-node position stream before display-only
        # centering/reframing.
        face_mode += " · 点线手 J:{}".format(
            HandSkeleton.render_mode_label(ref))
        if ref is None:
            if render_glove_tab:
                self.hud.setText(
                    "等待手套数据... (frames={})\n{}\n{}".format(
                        self.reader.frame_count, calib_tag, _KEY_LEGEND))
            return
        well = sum(1 for s in ref.sensor_states if s == 1)
        badmag = sum(1 for s in ref.sensor_states if s == 4)
        if render_glove_tab:
            self.hud.setText(
                "RIGHT(青) LEFT(橙)  模式={}  (零校准)   "
                "frame={} freq={}Hz power={:.2f} recv={}  | sensors Well={}/{} BadMag={}\n{}\n{}"
                .format(face_mode, ref.frame_index, ref.frequency, ref.power,
                        self.reader.frame_count, well, NODES_HAND, badmag,
                        calib_tag, _KEY_LEGEND))

    def _prewarm_revo2_view(self):
        """Force one paint of the Revo2 GLViewWidget so its STL meshes upload
        to the GPU + the shaders compile BEFORE the user clicks the Revo2 tab.

        Scheduled via QTimer.singleShot(50) at the end of __init__; runs once.
        Uses grabFramebuffer() so we don't have to flash the tab to the user.
        If grabFramebuffer is unavailable in this Qt build, we fall through
        without raising -- prewarm is a UX improvement, not a correctness
        requirement.
        """
        if self._revo2_prewarmed:
            return
        try:
            grab = getattr(self.revo2_view, "grabFramebuffer", None)
            if grab is not None:
                grab()
        except Exception:
            pass  # prewarm is best-effort; first tab switch will still work
        self._revo2_prewarmed = True

    def _latest_hand_observation(self):
        return latest_hand_observation(
            driver=self.driver,
            observer=self.observer,
        )

    def _update_force_visuals(self):
        if not hasattr(self, "revo2"):
            return
        self.revo2.set_force_visuals(self._latest_hand_observation(),
                                     side="right")

    def _hand_observation_text(self):
        return hand_observation_text(
            driver=self.driver,
            observer=self.observer,
        )

    def _make_hand_observer(self, poll_hz=10.0):
        return HandObserver(poll_hz=poll_hz)

    def _make_teleop_driver(self, move_ms=100):
        return TeleopDriver(move_ms=move_ms)


def _make_runtime_services(args):
    # --drive gate: refuse without --yes, and NEVER construct a driver (no
    # hardware touched). --drive implies --teleop (the screen = sent command).
    driver = None
    observer = None
    if args.drive:
        if not args.yes:
            print("[viz] REFUSING --drive without --yes: this MOVES THE REAL HAND. "
                  "Re-run with --drive --yes to confirm.", file=sys.stderr)
            return None, None, 3
        args.teleop = True
        driver = TeleopDriver(move_ms=args.move_ms)
    elif args.observe_hand:
        observer = HandObserver(poll_hz=10.0)
    return driver, observer, None


def _start_frame_source(args):
    source = build_frame_source(args, so=SO)
    if args.replay:
        print("[viz] REPLAY source:", args.replay,
              "(speed={} loop={})".format(args.speed, args.loop))
    else:
        print("[viz] connecting glove ...")
        print("[viz] sdk_so =", args.sdk_so or SO)
    print("[viz] source start state =", source.start(), "(1=R,2=L,3=both)")
    return source


def _start_runtime_services(driver, observer):
    if driver is not None:
        print("[viz] DRIVE: connecting Revo2 hand — THE HAND WILL MOVE.")
        driver.start()
    elif observer is not None:
        print("[viz] OBSERVE: connecting Revo2 hand for touch/current "
              "pressure/array sensors (read-only).")
        observer.start()


def _runtime_mode_label(driver, observer, teleop):
    mode = (
        "DRIVE(真手)"
        if driver is not None else
        ("TELEOP预览" if teleop else "只读")
    )
    if observer is not None:
        mode += "+OBSERVE"
    return mode


def _stop_runtime_services(driver, observer, source):
    if driver is not None:
        # Same as closeEvent: join after stop so the safety-home (open+close)
        # in the driver thread finishes before the process exits.
        driver.stop()
        driver.join(timeout=5.0)
    if observer is not None:
        observer.stop()
        observer.join(timeout=5.0)
    source.stop()


def main(argv=None):
    argv = sys.argv if argv is None else argv
    args = build_viz_argparser().parse_args(argv[1:])
    driver, observer, refusal_code = _make_runtime_services(args)
    if refusal_code is not None:
        return refusal_code
    try:
        calibration_paths = prepare_calibration_paths(args)
    except ValueError as exc:
        print("[viz] REFUSING calibration outputs:", exc, file=sys.stderr)
        return 2
    source = _start_frame_source(args)
    _start_runtime_services(driver, observer)
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([argv[0]])
    _install_shutdown_signal_handlers(app)
    win = GloveViz(source, teleop=args.teleop, driver=driver, observer=observer,
                   revo2_source=args.revo2_source,
                   use_saved_calibration=not args.ignore_revo2_calibration,
                   calibration_side=args.calibration_side,
                   calibration_paths=calibration_paths)
    win.show()
    mode = _runtime_mode_label(driver, observer, args.teleop)
    print("[viz] window open on Orin display. mode =", mode,
          "revo2_source =", args.revo2_source,
          "calibration_side =", args.calibration_side,
          "calibration_paths =", calibration_paths or "legacy-defaults",
          "saved_calibration =",
          "ignored" if args.ignore_revo2_calibration else "loaded")
    print("[viz] keys: 1/2/Tab=tabs F=flatten/real J=glove-source "
          "K=revo2-source L=calibration-side C/V/B/G=calibrate-current-side "
          "R=reset H=help [ ]=gap arrows/WASD=orbit Q/E=zoom")
    try:
        return app.exec()
    finally:
        _stop_runtime_services(driver, observer, source)


if __name__ == "__main__":
    sys.exit(main())
