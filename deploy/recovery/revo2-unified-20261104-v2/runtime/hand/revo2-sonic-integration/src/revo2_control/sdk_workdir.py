"""Ensure the Virdyn SDK's CalibrationFiles working directory exists & is populated.

ROOT CAUSE (Phase 1, confirmed by strace + live-quaternion test)
----------------------------------------------------------------
The Virdyn .so's pose solver (it embeds ncnn) needs a working directory named
``CalibrationFiles/`` that lives next to the *running executable* -- specifically
at ``dirname(realpath('/proc/self/exe')) + '/CalibrationFiles'``. On startup the
SDK does ``mkdir(<that dir>)`` and then opens ``<that dir>/CQ_HR_0.xml`` and
``CQ_HL_0.xml`` (the per-hand 20-quaternion calibration files).

Under our venv the interpreter ``/proc/self/exe`` resolves to the real CPython
binary ``/usr/bin/python3.10``, so ``dirname(realpath('/proc/self/exe'))`` is
``/usr/bin`` and the SDK targets ``/usr/bin/CalibrationFiles``. ``/usr/bin`` is
not writable by our user, so the SDK's ``mkdir`` fails and the two XMLs are
never opened. WHEN THAT DIRECTORY IS MISSING OR THE XMLS CAN'T BE READ, the
published per-node quaternions stay FROZEN (frameIndex keeps incrementing, but
quaternion[20][4] never changes) -- the bug we chased for a long time.

The fix is to make that exact directory exist and contain the two calibration
XMLs (shipped in the repo at ``docs/virdyn_reference/``) BEFORE we call
``Initial()``/``Connect()``. Once present, strace shows the XMLs open with
fd >= 0 (no EACCES) and bending fingers makes the tip quaternions vary 80-170
degrees (LIVE).

DESIGN (Phase 1 recommendation = Option B: auto-ensure at runtime)
------------------------------------------------------------------
The directory is NOT CWD-relative and NOT relative to the .so -- the
``min_connect_abs.py`` experiment confirmed it strictly follows
``/proc/self/exe``, so chdir'ing or moving the .so does not help. Therefore this
helper computes the SDK target dir the SAME way the SDK does (from
``/proc/self/exe``) so it self-corrects regardless of which interpreter runs us,
creates it, and copies the repo's two XMLs in. This is self-contained and
survives reboots without any manual step *when the target dir is writable*.

When the target dir is NOT writable (the ``/usr/bin`` case under the venv), we do
NOT silently swallow the error -- swallowing/grepping-away the SDK's
"Failed to create directory" line is exactly how this bug stayed hidden. Instead
we print a CLEAR, actionable message containing the exact ``sudo`` command (and
point at ``scripts/install_glove_calibfiles.sh``, which does the same thing
idempotently). The SDK's own stderr is never suppressed anywhere.
"""
from __future__ import annotations

import os
import shutil
from typing import Optional

# The two per-hand calibration XMLs the SDK opens inside CalibrationFiles/.
CALIB_XMLS = ("CQ_HR_0.xml", "CQ_HL_0.xml")

# Repo location of the shipped calibration XMLs (this file is
# src/revo2_control/sdk_workdir.py -> repo root is three levels up).
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
REPO_CALIB_SRC = os.path.join(_REPO_ROOT, "docs", "virdyn_reference")


def sdk_calibration_dir() -> str:
    """Return the absolute CalibrationFiles directory the SDK will target.

    Computed exactly like the SDK: ``dirname(realpath('/proc/self/exe')) +
    '/CalibrationFiles'``. Under the venv ``/proc/self/exe`` resolves to
    ``/usr/bin/python3.10`` -> ``/usr/bin/CalibrationFiles``.
    """
    exe = os.path.realpath("/proc/self/exe")
    return os.path.join(os.path.dirname(exe), "CalibrationFiles")


def _sudo_install_cmd(target_dir: str) -> str:
    """The exact, copy-pasteable sudo one-liner to create + populate target_dir."""
    hr = os.path.join(REPO_CALIB_SRC, "CQ_HR_0.xml")
    hl = os.path.join(REPO_CALIB_SRC, "CQ_HL_0.xml")
    return (
        "sudo mkdir -p {td} && "
        "sudo cp {hr} {hl} {td}/ && "
        "sudo chmod -R 0777 {td}"
    ).format(td=target_dir, hr=hr, hl=hl)


def _xmls_present(target_dir: str) -> bool:
    return all(os.path.isfile(os.path.join(target_dir, x)) for x in CALIB_XMLS)


def _resolve_calibration_paths(target_dir: Optional[str],
                               src_dir: Optional[str]) -> tuple[str, str]:
    if target_dir is None:
        target_dir = sdk_calibration_dir()
    if src_dir is None:
        src_dir = REPO_CALIB_SRC
    return target_dir, src_dir


def _copy_missing_calibration_xmls(target_dir: str, src_dir: str) -> None:
    os.makedirs(target_dir, exist_ok=True)
    for name in CALIB_XMLS:
        src = os.path.join(src_dir, name)
        dst = os.path.join(target_dir, name)
        if not os.path.isfile(dst):
            shutil.copyfile(src, dst)


def _warn_calibration_dir_unavailable(target_dir: str, exc: OSError) -> None:
    # DO NOT swallow this. The frozen-quaternion bug hid precisely because
    # this kind of failure was grepped away. Make it loud + actionable.
    print(
        "\n[virdyn] WARNING: could not prepare the SDK calibration dir:\n"
        "    {target} ({err})\n"
        "  The Virdyn pose solver looks for CalibrationFiles next to the\n"
        "  running interpreter (dirname(realpath('/proc/self/exe'))). Under\n"
        "  the venv that is /usr/bin, which is not writable by your user, so\n"
        "  the SDK's mkdir fails and the per-node quaternions stay FROZEN.\n"
        "  Fix it once with sudo (idempotent):\n"
        "    {cmd}\n"
        "  or run the helper:\n"
        "    scripts/install_glove_calibfiles.sh\n".format(
            target=target_dir, err=exc, cmd=_sudo_install_cmd(target_dir)
        )
    )


def ensure_calibration_dir(target_dir: Optional[str] = None,
                           src_dir: Optional[str] = None) -> str:
    """Make sure the SDK's CalibrationFiles dir exists and holds the two XMLs.

    Computes the directory the SDK needs (``sdk_calibration_dir()``: the
    ``/proc/self/exe`` based path -- NOT CWD, which Phase 1 proved the SDK
    ignores), creates it if missing, and copies ``CQ_HR_0.xml`` + ``CQ_HL_0.xml``
    from the repo (``docs/virdyn_reference/``) into it.

    If the directory cannot be created or written (e.g. it resolves to
    ``/usr/bin`` under the venv and we are not root), this does NOT raise and does
    NOT hide the problem: it prints a clear, actionable message including the
    exact ``sudo`` command and the ``scripts/install_glove_calibfiles.sh`` helper,
    then returns the path anyway so the caller can proceed (the SDK will print its
    own "Failed to create directory" line, which we never suppress).

    Args:
        target_dir: override the SDK target dir (mainly for tests). Defaults to
            ``sdk_calibration_dir()``.
        src_dir: override the source dir holding the XMLs (mainly for tests).
            Defaults to the repo's ``docs/virdyn_reference/``.

    Returns:
        The absolute path of the CalibrationFiles directory the SDK will use.
    """
    target_dir, src_dir = _resolve_calibration_paths(target_dir, src_dir)

    # Already good? Nothing to do.
    if _xmls_present(target_dir):
        return target_dir

    try:
        _copy_missing_calibration_xmls(target_dir, src_dir)
        if _xmls_present(target_dir):
            return target_dir
        # makedirs succeeded but a copy silently produced nothing -- treat as
        # failure so we still surface the actionable message below.
        raise OSError("CalibrationFiles XMLs missing after copy in {}".format(target_dir))
    except OSError as exc:
        _warn_calibration_dir_unavailable(target_dir, exc)
        return target_dir
