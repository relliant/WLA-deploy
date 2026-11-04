"""Lightweight script bootstrap for glove_viz.py.

The Virdyn SDK can crash inside Initial() if Revo2/Qt/OpenGL modules are loaded
first in the same process. This module intentionally keeps import-time work
small: parse args, start the glove source, then import the full GUI module.
"""
from __future__ import annotations

import sys

from glove_viz_startup import (
    build_viz_argparser,
    prepare_calibration_paths,
    prepare_skeleton_task_mode,
)
from revo2_control.frame_source import (
    DEFAULT_MHAND_SO as SO,
    build_frame_source,
)


def _make_runtime_services(args):
    driver = None
    observer = None
    if args.drive:
        if not args.yes:
            print("[viz] REFUSING --drive without --yes: this MOVES THE REAL HAND. "
                  "Re-run with --drive --yes to confirm.", file=sys.stderr)
            return None, None, 3
        args.teleop = True
        from revo2_control.teleop_driver import TeleopDriver
        driver = TeleopDriver(move_ms=args.move_ms)
    elif args.observe_hand:
        from revo2_control.hand_observer import HandObserver
        observer = HandObserver(poll_hz=10.0)
    return driver, observer, None


def _start_frame_source(args, skeleton_task_config=None):
    live_policy_config = (
        None
        if skeleton_task_config is None
        else skeleton_task_config["skeleton_live_policy_config"]
    )
    reader = build_frame_source(
        args,
        so=SO,
        enforce_pair_gap=(
            True
            if live_policy_config is None
            else live_policy_config["pair_gap_enforced"]
        ),
    )
    source = reader
    skeleton_task_source = None
    if skeleton_task_config is not None:
        # This source remains the sole owner of ``reader.start()``.  Its heavy
        # NumPy/geometry imports and strict bundle load occur only after Virdyn
        # Initial(), preserving the vendor SDK startup boundary.
        from revo2_control.sonic_glove_source import LiveDualSkeletonTaskSource
        skeleton_task_source = LiveDualSkeletonTaskSource(
            reader,
            capture_run_dir=skeleton_task_config["capture_run_dir"],
            bundle_dir=skeleton_task_config["bundle_dir"],
            max_age_ms=live_policy_config["max_age_ms"],
            skeleton_live_policy=skeleton_task_config[
                "skeleton_live_policy"
            ],
        )
        source = skeleton_task_source
    if args.replay:
        print("[viz] REPLAY source:", args.replay,
              "(speed={} loop={})".format(args.speed, args.loop))
    else:
        print("[viz] connecting glove ...")
        print("[viz] sdk_so =", args.sdk_so or SO)
    state = source.start()
    print("[viz] source start state =", state, "(1=R,2=L,3=both)")
    if skeleton_task_source is not None and state != 3:
        source.stop()
        raise RuntimeError(
            "seven-pose preview requires both gloves (Virdyn state=3)")
    return reader, source, skeleton_task_source


def _start_runtime_services(driver, observer):
    if driver is not None:
        print("[viz] DRIVE: connecting Revo2 hand — THE HAND WILL MOVE.")
        driver.start()
    elif observer is not None:
        print("[viz] OBSERVE: connecting Revo2 hand for touch/current "
              "pressure/array sensors (read-only).")
        observer.start()


def _runtime_mode_label(
    driver, observer, teleop, skeleton_live_policy=None
):
    if skeleton_live_policy is not None:
        return "七姿态新映射预览(只读, policy={})".format(
            skeleton_live_policy
        )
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
        driver.stop()
        driver.join(timeout=5.0)
    if observer is not None:
        observer.stop()
        observer.join(timeout=5.0)
    source.stop()


def main(argv=None):
    argv = sys.argv if argv is None else argv
    args = build_viz_argparser().parse_args(argv[1:])
    try:
        skeleton_task_config = prepare_skeleton_task_mode(args)
    except ValueError as exc:
        print("[viz] REFUSING retarget mode:", exc, file=sys.stderr)
        return 2
    driver, observer, refusal_code = _make_runtime_services(args)
    if refusal_code is not None:
        return refusal_code
    try:
        calibration_paths = prepare_calibration_paths(args)
    except ValueError as exc:
        print("[viz] REFUSING calibration outputs:", exc, file=sys.stderr)
        return 2
    reader, source, skeleton_task_source = _start_frame_source(
        args, skeleton_task_config)
    try:
        import glove_viz as gui
        from glove_viz_startup import _install_shutdown_signal_handlers
        from pyqtgraph.Qt import QtWidgets

        _start_runtime_services(driver, observer)
        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([argv[0]])
        _install_shutdown_signal_handlers(app)
        if skeleton_task_source is not None:
            args.ignore_revo2_calibration = True
        win = gui.GloveViz(
            reader,
            teleop=args.teleop,
            driver=driver,
            observer=observer,
            revo2_source=args.revo2_source,
            use_saved_calibration=not args.ignore_revo2_calibration,
            calibration_side=args.calibration_side,
            calibration_paths=calibration_paths,
            skeleton_task_source=skeleton_task_source,
        )
        win.show()
        mode = _runtime_mode_label(
            driver, observer, args.teleop,
            skeleton_live_policy=(
                None
                if skeleton_task_source is None
                else skeleton_task_source.skeleton_live_policy
            ))
        print("[viz] window open on Orin display. mode =", mode,
              "revo2_source =",
              "skeleton-task" if skeleton_task_source is not None
              else args.revo2_source,
              "calibration_side =", args.calibration_side,
              "calibration_paths =", calibration_paths or "legacy-defaults",
              "saved_calibration =",
              "ignored" if (args.ignore_revo2_calibration
                            or skeleton_task_source is not None) else "loaded")
        print("[viz] keys: 1/2/Tab=tabs F=flatten/real J=glove-source "
              "R=reset H=help [ ]=gap arrows/WASD=orbit Q/E=zoom")
        return app.exec()
    finally:
        _stop_runtime_services(driver, observer, source)
