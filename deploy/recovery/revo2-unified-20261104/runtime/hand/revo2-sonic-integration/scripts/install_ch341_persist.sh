#!/usr/bin/env bash
# Persist the CH341 driver + CH340 udev rule on Jetson Orin so /dev/ttyUSB0
# (symlink /dev/revo2hand) comes up automatically with dialout group access.
#
#   sudo bash scripts/install_ch341_persist.sh
#
# Idempotent. Reversible: sudo bash scripts/install_ch341_persist.sh uninstall
#
# NOTE: Ubuntu ships brltty (Braille daemon) which falsely claims any CH340
# (1a86:7523) as a Baum display via /usr/lib/udev/rules.d/85-brltty.rules and
# rips the serial port away ~2s after attach. We mask brltty-udev.service.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
KREL="$(uname -r)"
EXTRA="/lib/modules/$KREL/extra"
RULE_SRC="$HERE/99-revo2-ch340.rules"
RULE_DST="/etc/udev/rules.d/99-revo2-ch340.rules"

disable_brltty() {
  if systemctl list-unit-files 2>/dev/null | grep -q "^brltty-udev.service"; then
    echo ">> masking brltty (it steals CH340 ports)"
    sudo systemctl stop brltty-udev.service 2>/dev/null || true
    sudo systemctl mask brltty-udev.service 2>/dev/null || true
    sudo systemctl disable brltty.service 2>/dev/null || true
    sudo pkill -x brltty 2>/dev/null || true
  fi
}

install() {
  bash "$HERE/build_ch341.sh" build
  sudo install -d "$EXTRA"
  sudo install -m 0644 "$HERE/ch341/ch341.ko" "$EXTRA/ch341.ko"
  sudo depmod -a "$KREL"
  echo "ch341" | sudo tee /etc/modules-load.d/revo2-ch341.conf >/dev/null
  sudo install -m 0644 "$RULE_SRC" "$RULE_DST"
  sudo udevadm control --reload-rules
  disable_brltty
  sudo modprobe ch341 || true
  # rebind the device so our driver (not brltty) owns it and perms apply
  sudo udevadm trigger --subsystem-match=tty
  sleep 1
  echo ">> installed. devices:"
  ls -l /dev/ttyUSB* /dev/revo2hand 2>/dev/null || echo "   (no ttyUSB — replug CH340 or check dmesg)"
}

uninstall() {
  sudo rm -f "$EXTRA/ch341.ko" /etc/modules-load.d/revo2-ch341.conf "$RULE_DST"
  sudo depmod -a "$KREL" || true
  sudo udevadm control --reload-rules || true
  sudo rmmod ch341 2>/dev/null || true
  echo ">> uninstalled. (brltty left masked; run: sudo systemctl unmask brltty-udev.service to restore)"
}

case "${1:-install}" in
  install)   install ;;
  uninstall) uninstall ;;
  *) echo "usage: $0 {install|uninstall}"; exit 2 ;;
esac
