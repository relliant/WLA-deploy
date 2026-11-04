#!/usr/bin/env bash
# Persist the Exar XR21V USB-UART driver + udev rule for the Virdyn glove dongle
# on Jetson Orin, so /dev/ttyXRUSB0 (symlink /dev/virdynglove) comes up
# automatically with dialout access the moment the dongle is plugged in.
#
#   sudo bash scripts/install_xr_usb_persist.sh
#
# Idempotent. Reversible: sudo bash scripts/install_xr_usb_persist.sh uninstall
#
# NOTE: the generic cdc-acm driver may claim the Exar UART. The XR driver still
# binds (it has the specific id table), but if a node fails to appear, unplug/
# replug after install so our driver wins the probe.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DRV="$ROOT/third_party/mhandpro_linux_sdk/driver/Linux_3.6"
KREL="$(uname -r)"
EXTRA="/lib/modules/$KREL/extra"
RULE_SRC="$ROOT/scripts/99-virdyn-xrusb.rules"
RULE_DST="/etc/udev/rules.d/99-virdyn-xrusb.rules"

install() {
  bash "$ROOT/scripts/build_xr_usb_serial.sh" build
  sudo install -d "$EXTRA"
  sudo install -m 0644 "$DRV/xr_usb_serial_common.ko" "$EXTRA/xr_usb_serial_common.ko"
  sudo depmod -a "$KREL"
  echo "xr_usb_serial_common" | sudo tee /etc/modules-load.d/virdyn-xrusb.conf >/dev/null
  sudo install -m 0644 "$RULE_SRC" "$RULE_DST"
  sudo udevadm control --reload-rules
  sudo modprobe xr_usb_serial_common 2>/dev/null || sudo insmod "$EXTRA/xr_usb_serial_common.ko" 2>/dev/null || true
  sudo udevadm trigger --subsystem-match=tty || true
  sleep 1
  echo ">> installed. devices:"
  ls -l /dev/ttyXRUSB* /dev/virdynglove 2>/dev/null || echo "   (no ttyXRUSB — plug in the glove dongle, then replug if needed)"
}

uninstall() {
  sudo rm -f "$EXTRA/xr_usb_serial_common.ko" /etc/modules-load.d/virdyn-xrusb.conf "$RULE_DST"
  sudo depmod -a "$KREL" || true
  sudo udevadm control --reload-rules || true
  sudo rmmod xr_usb_serial_common 2>/dev/null || true
  echo ">> uninstalled."
}

case "${1:-install}" in
  install) install ;;
  uninstall) uninstall ;;
  *) echo "usage: $0 {install|uninstall}"; exit 2 ;;
esac
