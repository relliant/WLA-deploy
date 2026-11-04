"""Lightweight Revo2 source options shared by startup and GUI modules.

Keep these values as literals.  ``glove_viz_bootstrap`` imports this module
before the Virdyn SDK is started, and importing the full retarget package here
would eagerly load NumPy/URDF modules before ``VirdynGlove.Initial()``.  The
matching core constants are guarded by a static contract test.
"""

REVO2_SOURCE_QUAT = "quat"
REVO2_SOURCE_SDK_POSITION = "sdk-position"
REVO2_SOLVE_SOURCES = ("quat", "sdk-position")


def revo2_source_label(source):
    if source == REVO2_SOURCE_SDK_POSITION:
        return "SDK position映射"
    return "四元数映射"
