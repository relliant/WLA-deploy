"""Startup helpers for glove_viz.py."""
import argparse
import os
import signal
import stat

from glove_viz_revo2_sources import (
    REVO2_SOLVE_SOURCES,
    REVO2_SOURCE_SDK_POSITION,
)
from revo2_control.skeleton_task_live_identity import (
    SKELETON_LIVE_POLICIES,
    SKELETON_LIVE_POLICY_SIM_CONTINUOUS,
    SKELETON_LIVE_POLICY_STRICT,
    skeleton_live_policy_config,
    validate_skeleton_live_policy,
)


_CALIBRATION_SIDES = ("right", "left")
_RETARGET_MODES = ("legacy", "skeleton-task")


def _private_directory(path):
    """Create or validate one owner-only calibration directory."""
    resolved = os.path.realpath(os.path.abspath(os.path.expanduser(path)))
    try:
        os.makedirs(resolved, mode=0o700, exist_ok=True)
        info = os.stat(resolved)
    except OSError as exc:
        raise ValueError(
            "cannot prepare calibration directory {}: {}".format(
                resolved, exc)) from exc
    if not stat.S_ISDIR(info.st_mode):
        raise ValueError("calibration parent is not a directory: {}".format(
            resolved))
    if info.st_uid != os.geteuid():
        raise ValueError(
            "calibration directory is not owned by the current user: {}"
            .format(resolved))
    if stat.S_IMODE(info.st_mode) & 0o077:
        raise ValueError(
            "calibration directory must be owner-only (0700): {} has {:04o}"
            .format(resolved, stat.S_IMODE(info.st_mode)))
    return resolved


def _validate_existing_private_file(path):
    if not os.path.lexists(path):
        return
    try:
        info = os.lstat(path)
    except OSError as exc:
        raise ValueError(
            "cannot inspect calibration file {}: {}".format(path, exc)) from exc
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("calibration path is not a regular file: {}".format(
            path))
    if info.st_uid != os.geteuid():
        raise ValueError(
            "calibration file is not owned by the current user: {}".format(
                path))
    if stat.S_IMODE(info.st_mode) & 0o077:
        raise ValueError(
            "calibration file must be owner-only (0600): {} has {:04o}"
            .format(path, stat.S_IMODE(info.st_mode)))


def _explicit_path_value(value, option):
    if value is None:
        return None
    try:
        path = os.fspath(value)
    except TypeError as exc:
        raise ValueError("{} must be a path".format(option)) from exc
    if not isinstance(path, str) or not path.strip():
        raise ValueError("{} must not be empty or whitespace".format(option))
    return path


def prepare_calibration_paths(args):
    """Resolve explicit calibration outputs without touching legacy defaults.

    ``None`` means the GUI should keep using ``~/.config/revo2`` exactly as it
    did before. An explicit run directory, or an explicit left/right pair,
    must be owner-only and resolves to two distinct files.
    """
    directory = getattr(args, "calibration_dir", None)
    left = getattr(args, "left_calibration", None)
    right = getattr(args, "right_calibration", None)
    directory_provided = directory is not None
    left_provided = left is not None
    right_provided = right is not None
    directory = _explicit_path_value(directory, "--calibration-dir")
    left = _explicit_path_value(left, "--left-calibration")
    right = _explicit_path_value(right, "--right-calibration")
    if directory_provided and (left_provided or right_provided):
        raise ValueError(
            "--calibration-dir cannot be combined with --left-calibration "
            "or --right-calibration")
    if left_provided != right_provided:
        raise ValueError(
            "--left-calibration and --right-calibration must be provided "
            "together")
    if not directory_provided and not left_provided:
        return None

    if directory_provided:
        parent = _private_directory(directory)
        paths = {
            side: os.path.join(parent, "calibration_{}.json".format(side))
            for side in _CALIBRATION_SIDES
        }
    else:
        paths = {
            "left": os.path.realpath(os.path.abspath(os.path.expanduser(left))),
            "right": os.path.realpath(os.path.abspath(os.path.expanduser(right))),
        }
        for parent in {os.path.dirname(path) for path in paths.values()}:
            _private_directory(parent)

    if paths["left"] == paths["right"]:
        raise ValueError("left and right calibration paths must be distinct")
    for path in paths.values():
        _validate_existing_private_file(path)
    return paths


def prepare_skeleton_task_mode(args):
    """Validate the explicit simulation-only seven-pose preview mode.

    The default remains the legacy visualization.  Skeleton-task preview is
    deliberately read-only: its calibration bundle declares
    ``physical_use_approved=false``, so neither CLI nor in-window serial access
    may be combined with it.
    """
    mode = getattr(args, "retarget_mode", "legacy")
    if mode not in _RETARGET_MODES:
        raise ValueError("unsupported --retarget-mode {!r}".format(mode))
    selected_policy = getattr(args, "skeleton_live_policy", None)
    live_policy = validate_skeleton_live_policy(
        (
            SKELETON_LIVE_POLICY_SIM_CONTINUOUS
            if selected_policy is None and mode == "skeleton-task"
            else SKELETON_LIVE_POLICY_STRICT
            if selected_policy is None
            else selected_policy
        )
    )
    capture_run = _explicit_path_value(
        getattr(args, "skeleton_capture_run", None),
        "--skeleton-capture-run",
    )
    bundle = _explicit_path_value(
        getattr(args, "skeleton_bundle", None),
        "--skeleton-bundle",
    )
    if mode == "legacy":
        if live_policy != SKELETON_LIVE_POLICY_STRICT:
            raise ValueError(
                "--skeleton-live-policy sim-continuous requires "
                "--retarget-mode skeleton-task"
            )
        if capture_run is not None or bundle is not None:
            raise ValueError(
                "--skeleton-capture-run/--skeleton-bundle require "
                "--retarget-mode skeleton-task")
        return None
    if capture_run is None or bundle is None:
        raise ValueError(
            "--retarget-mode skeleton-task requires both "
            "--skeleton-capture-run and --skeleton-bundle")
    forbidden = [
        name for name, enabled in (
            ("--replay", bool(getattr(args, "replay", None))),
            ("--teleop", bool(getattr(args, "teleop", False))),
            ("--drive", bool(getattr(args, "drive", False))),
            ("--observe-hand", bool(getattr(args, "observe_hand", False))),
        ) if enabled
    ]
    if forbidden:
        raise ValueError(
            "skeleton-task preview is simulation-only and cannot use {}"
            .format(", ".join(forbidden)))
    return {
        "capture_run_dir": os.path.abspath(os.path.expanduser(capture_run)),
        "bundle_dir": os.path.abspath(os.path.expanduser(bundle)),
        "skeleton_live_policy": live_policy,
        "skeleton_live_policy_config": skeleton_live_policy_config(live_policy),
    }


def build_viz_argparser():
    ap = argparse.ArgumentParser(
        description="Virdyn glove + Revo2 viz; optional calibrated teleop preview.")
    ap.add_argument("--replay", default=None, metavar="FILE.jsonl",
                    help="play a recorded session file instead of the live glove")
    ap.add_argument("--speed", type=float, default=1.0, help="replay speed multiplier")
    ap.add_argument("--loop", action="store_true", help="loop the replay")
    ap.add_argument(
        "--sdk-so",
        default=None,
        metavar="FILE.so",
        help=("explicit Virdyn SDK shared library for live input; default keeps "
              "the legacy bundled relative path"),
    )
    ap.add_argument("--teleop", action="store_true",
                    help="drive the Revo2 mesh from the ACTUAL sent 6-vector (画面=指令)")
    ap.add_argument(
        "--retarget-mode",
        choices=_RETARGET_MODES,
        default="legacy",
        help=("Revo2 preview mapping: legacy keeps the existing C/V/B/G path; "
              "skeleton-task selects the read-only seven-pose mapping"),
    )
    ap.add_argument(
        "--skeleton-live-policy",
        choices=SKELETON_LIVE_POLICIES,
        default=None,
        help=(
            "fixed skeleton-task live profile (default: auto, preserving "
            "sim-continuous for the existing skeleton-task preview command)"
        ),
    )
    ap.add_argument(
        "--skeleton-capture-run",
        default=None,
        metavar="RAW_DIR",
        help="finalized owner-only seven-pose raw capture directory",
    )
    ap.add_argument(
        "--skeleton-bundle",
        default=None,
        metavar="BUNDLE_DIR",
        help="owner-only simulation seven-pose calibration bundle directory",
    )
    ap.add_argument("--revo2-source", choices=REVO2_SOLVE_SOURCES,
                    default=REVO2_SOURCE_SDK_POSITION,
                    help=("Revo2 mapping source for Tab2/teleop/drive: "
                          "sdk-position=canonical SDK position[20][3] solve "
                          "(default, no silent fallback), "
                          "quat=absolute quaternion solve"))
    ap.add_argument(
        "--ignore-revo2-calibration",
        action="store_true",
        help=("preview/teleop with fresh per-side uncalibrated mappings; "
              "calibration keys are disabled and saved files remain unchanged"),
    )
    ap.add_argument(
        "--calibration-side",
        choices=_CALIBRATION_SIDES,
        default="right",
        help=("initial side written by C/V/B/G/N and Shift+R; L toggles it "
              "in the GUI (default: right, for legacy compatibility)"),
    )
    ap.add_argument(
        "--calibration-dir",
        default=None,
        metavar="OWNER_ONLY_DIR",
        help=("write calibration_left.json and calibration_right.json into "
              "this explicit owner-only run directory"),
    )
    ap.add_argument("--left-calibration", default=None, metavar="FILE.json",
                    help="explicit left output; requires --right-calibration")
    ap.add_argument("--right-calibration", default=None, metavar="FILE.json",
                    help="explicit right output; requires --left-calibration")
    ap.add_argument("--drive", action="store_true",
                    help="ACTUALLY MOVE THE REAL HAND (implies --teleop; needs --yes)")
    ap.add_argument("--observe-hand", action="store_true",
                    help=("read Revo2 motor current + touch/pressure/array sensors "
                          "into the HUD without driving"))
    ap.add_argument("--yes", action="store_true",
                    help="required confirmation for --drive (without it, --drive refuses)")
    ap.add_argument("--move-ms", type=int, default=100,
                    help="per-frame move duration sent to the hand in --drive mode")
    return ap


def _install_shutdown_signal_handlers(app):
    """Let systemd/terminal SIGTERM/SIGINT leave through Qt's event loop.

    Without this, ``systemctl --user stop glovaviz.service`` can terminate the
    Python process before ``main()`` reaches its ``finally`` block, skipping the
    SDK ``DisConnect()`` call. Keeping a tiny Qt timer alive gives CPython a
    regular chance to run pending signal handlers while ``app.exec()`` is in C++.
    """
    def _request_quit(_signum, _frame):
        app.quit()

    from pyqtgraph.Qt import QtCore

    signal.signal(signal.SIGTERM, _request_quit)
    signal.signal(signal.SIGINT, _request_quit)
    timer = QtCore.QTimer(app)
    timer.setInterval(250)
    timer.timeout.connect(lambda: None)
    timer.start()
    app._revo2_signal_poll_timer = timer
