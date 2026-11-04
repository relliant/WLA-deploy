#!/usr/bin/env bash
# Install the Virdyn SDK's CalibrationFiles working directory for the venv case.
#
# ROOT CAUSE: the Virdyn .so pose solver (embeds ncnn) opens a CalibrationFiles/
# directory located at  dirname(realpath('/proc/self/exe')) + '/CalibrationFiles'.
# Under our venv /proc/self/exe resolves to the real interpreter /usr/bin/python3.10,
# so the SDK targets /usr/bin/CalibrationFiles -- which is NOT writable by our user.
# When that dir is missing/unwritable the SDK's mkdir fails, CQ_HR_0.xml/CQ_HL_0.xml
# are never read, and the per-node quaternions stay FROZEN (frameIndex still
# increments). Creating it + copying the two XMLs makes the quaternions go LIVE.
#
# Python's revo2_control.sdk_workdir.ensure_calibration_dir() auto-creates this dir
# whenever it IS writable; this script is the sudo path for the /usr/bin case.
#
#   sudo bash scripts/install_glove_calibfiles.sh
#
# Idempotent. Reversible: sudo bash scripts/install_glove_calibfiles.sh uninstall
#
# Optionally pass an explicit target dir (defaults to the venv python's
# /proc/self/exe based path):
#   sudo bash scripts/install_glove_calibfiles.sh install /usr/bin/CalibrationFiles
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SRC="$ROOT/docs/virdyn_reference"

# Resolve the SDK target dir the SAME way the SDK does. Prefer the repo venv's
# python so this matches what GloveStreamReader.start() will compute at runtime.
default_target() {
  local py="$ROOT/.venv/bin/python"
  [ -x "$py" ] || py="$(command -v python3 || command -v python)"
  "$py" - <<'PY'
import os
print(os.path.join(os.path.dirname(os.path.realpath("/proc/self/exe")), "CalibrationFiles"))
PY
}

TARGET="${2:-$(default_target)}"

install() {
  echo ">> installing CalibrationFiles into: $TARGET"
  sudo mkdir -p "$TARGET"
  sudo cp "$SRC/CQ_HR_0.xml" "$SRC/CQ_HL_0.xml" "$TARGET/"
  sudo chmod -R 0777 "$TARGET"
  echo ">> done. contents:"
  ls -l "$TARGET"/CQ_HR_0.xml "$TARGET"/CQ_HL_0.xml
}

uninstall() {
  echo ">> removing CalibrationFiles from: $TARGET"
  sudo rm -f "$TARGET/CQ_HR_0.xml" "$TARGET/CQ_HL_0.xml"
  sudo rmdir "$TARGET" 2>/dev/null || true
  echo ">> uninstalled (left dir alone if non-empty)."
}

case "${1:-install}" in
  install) install ;;
  uninstall) uninstall ;;
  *) echo "usage: $0 {install|uninstall} [target_dir]"; exit 2 ;;
esac
