#!/usr/bin/env bash
# Build & load the Exar/MaxLinear XR21V USB-UART driver for the Virdyn mHand Pro
# glove dongle on Jetson Orin (kernel 5.15.185-tegra). The dongle enumerates as
# /dev/ttyXRUSB0 once this module is loaded.
#
#   bash scripts/build_xr_usb_serial.sh build     # compile .ko only
#   sudo bash scripts/build_xr_usb_serial.sh load  # build + insmod (needs dongle)
#   sudo bash scripts/build_xr_usb_serial.sh unload
#
# Safe: loading a serial driver only creates the device node; it does not move
# the Revo2 hand. Reversible via unload (rmmod).
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DRV="$ROOT/third_party/mhandpro_linux_sdk/driver/Linux_3.6"
KREL="$(uname -r)"
KBUILD="/lib/modules/$KREL/build"

build() {
  [ -d "$KBUILD" ] || { echo "ERROR: kernel build tree missing: $KBUILD"; exit 1; }
  echo ">> building xr_usb_serial_common.ko against $KREL"
  make -C "$KBUILD" M="$DRV"
  modinfo "$DRV/xr_usb_serial_common.ko" | grep -E "vermagic|description"
  echo ">> built: $DRV/xr_usb_serial_common.ko"
}

load() {
  build
  # the Exar UART can be grabbed by cdc-acm; prefer our driver
  if lsmod | grep -q "^xr_usb_serial_common"; then echo ">> already loaded"; else
    sudo insmod "$DRV/xr_usb_serial_common.ko"
  fi
  sleep 1
  ls -l /dev/ttyXRUSB* 2>/dev/null && echo ">> OK" || echo ">> no ttyXRUSB (is the glove dongle plugged in?)"
}

unload() { sudo rmmod xr_usb_serial_common 2>/dev/null && echo ">> unloaded" || echo ">> not loaded"; }

case "${1:-build}" in
  build) build ;;
  load) load ;;
  unload) unload ;;
  *) echo "usage: $0 {build|load|unload}"; exit 2 ;;
esac
