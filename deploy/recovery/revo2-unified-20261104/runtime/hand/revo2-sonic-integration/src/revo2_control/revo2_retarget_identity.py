"""Dependency-free identity for the default Revo2 retarget contract.

The Virdyn SDK must complete ``Initial()`` before NumPy/URDF modules are
imported.  This small module lets the SONIC source write truthful startup
evidence before that point, then compare it with the actual lazy-loaded config.
"""
from __future__ import annotations


REVO2_SOURCE_QUAT = "quat"
REVO2_SOURCE_SDK_POSITION = "sdk-position"
REVO2_SOLVE_SOURCES = ("quat", "sdk-position")
FINGERS = ("index", "middle", "ring", "pinky")

DEFAULT_RETARGET_CONFIG_NAME = "DEFAULT_RETARGET_CONFIG"
DEFAULT_NEAREST_TIP_OVERLAY = False
DEFAULT_THRESHOLD_PROVENANCE = (
    "thumb_diag_20260703:index-natural-pinch-vs-noncontact-v1-provisional"
)
DEFAULT_CONTACT_THRESHOLDS = tuple(
    (finger, (0.14, 0.24, 0.30)) for finger in FINGERS
)


def _validate_source(source: str) -> str:
    if source not in REVO2_SOLVE_SOURCES:
        raise ValueError(
            f"source must be one of {REVO2_SOLVE_SOURCES}, got {source!r}"
        )
    return source


def _identity(source, overlay, provenance, thresholds):
    return {
        "controller": "Revo2RetargetController",
        "source": _validate_source(source),
        "config": {
            "name": DEFAULT_RETARGET_CONFIG_NAME,
            "nearest_tip_overlay": bool(overlay),
            "threshold_provenance": str(provenance),
            "contact_thresholds": {
                finger: {
                    "full": float(values[0]),
                    "enter": float(values[1]),
                    "exit": float(values[2]),
                }
                for finger, values in thresholds
            },
        },
    }


def planned_default_retarget_identity(source: str):
    """Identity safe to serialize before loading NumPy/URDF runtime code."""
    return _identity(
        source,
        DEFAULT_NEAREST_TIP_OVERLAY,
        DEFAULT_THRESHOLD_PROVENANCE,
        DEFAULT_CONTACT_THRESHOLDS,
    )


def runtime_default_retarget_identity(source: str, config):
    """Build the same identity from the actual lazy-loaded config object."""
    thresholds = tuple(
        (
            finger,
            (value.full, value.enter, value.exit),
        )
        for finger, value in config.thresholds
    )
    return _identity(
        source,
        config.enable_nearest_tip_overlay,
        config.threshold_provenance,
        thresholds,
    )
