"""Keyboard binding tables for glove_viz."""

from dataclasses import dataclass


@dataclass(frozen=True)
class KeyActionBinding:
    sequence: str
    qt_key_attr: str
    handler_name: str


DIRECT_KEY_ACTION_BINDINGS = (
    KeyActionBinding("C", "Key_C", "_on_calibrate_rest"),
    KeyActionBinding("V", "Key_V", "_on_calibrate_full_opposition"),
    KeyActionBinding("B", "Key_B", "_on_calibrate_thumb_bend"),
    KeyActionBinding("G", "Key_G", "_on_calibrate_full_fist"),
    KeyActionBinding("N", "Key_N", "_on_calibrate_pinch"),
    KeyActionBinding("L", "Key_L", "_toggle_calibration_side"),
    KeyActionBinding("K", "Key_K", "_cycle_revo2_source"),
    KeyActionBinding("J", "Key_J", "_cycle_hand_render_mode"),
)

RESET_CALIBRATION_BINDING = KeyActionBinding(
    "Shift+R", "Key_R", "_on_reset_calibration")
