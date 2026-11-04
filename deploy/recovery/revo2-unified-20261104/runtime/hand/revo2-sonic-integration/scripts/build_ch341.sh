#!/usr/bin/env bash
# Build & load the CH341 (CH340, 1a86:7523) USB-serial driver out-of-tree
# for Jetson Orin kernel 5.15.185-tegra, which ships without it.
#
# Usage:
#   bash scripts/build_ch341.sh build     # compile ch341.ko only
#   sudo bash scripts/build_ch341.sh load # build + insmod (creates /dev/ttyUSB0)
#   sudo bash scripts/build_ch341.sh unload
#
# Safe: loading a serial driver only creates the device node; it does NOT
# open the port or move the hand. Fully reversible via `unload` (rmmod).
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SRC_DIR="$HERE/ch341"
KREL="$(uname -r)"
KBUILD="/lib/modules/$KREL/build"
EXPECT_SHA="f66d070eab6235b8a5c7a06a283d2feecb8fa3d81bc1323c847c2d2cbf7bd410"

build() {
  [ -d "$KBUILD" ] || { echo "ERROR: kernel build tree missing: $KBUILD"; exit 1; }
  GOT_SHA="$(sha256sum "$SRC_DIR/ch341.c" | cut -d" " -f1)"
  if [ "$GOT_SHA" != "$EXPECT_SHA" ]; then
    echo "WARN: ch341.c sha256 mismatch (got $GOT_SHA) — source changed from vendored v5.15.185"
  fi
  echo ">> building ch341.ko against $KREL"
  make -C "$KBUILD" M="$SRC_DIR" modules
  modinfo "$SRC_DIR/ch341.ko" | grep -E "vermagic|license"
  echo ">> built: $SRC_DIR/ch341.ko"
}

load() {
  build
  sudo modprobe usbserial
  if lsmod | grep -q "^ch341"; then echo ">> ch341 already loaded"; else
    sudo insmod "$SRC_DIR/ch341.ko"
  fi
  sleep 1
  ls -l /dev/ttyUSB* 2>/dev/null && echo ">> OK" || echo ">> no ttyUSB (is CH340 plugged in?)"
}

unload() { sudo rmmod ch341 2>/dev/null && echo ">> ch341 unloaded" || echo ">> ch341 not loaded"; }

case "${1:-build}" in
  build)  build ;;
  load)   load ;;
  unload) unload ;;
  *) echo "usage: $0 {build|load|unload}"; exit 2 ;;
esac
