#!/usr/bin/env bash
# Install:  sudo bash power/install.sh
# Remove:   sudo bash power/install.sh remove      (puts the power settings back first)
set -euo pipefail
here=$(dirname "$(readlink -f "$0")")
[ "$(id -u)" = 0 ] || { echo "This needs root: sudo bash $0"; exit 1; }
case "${1:-install}" in
  install)
    install -o root -g root -m 755 "$here/cast-power.py" /usr/local/bin/cast-power
    install -o root -g root -m 644 "$here/cast-power.service" /etc/systemd/system/cast-power.service
    restorecon /usr/local/bin/cast-power /etc/systemd/system/cast-power.service 2>/dev/null || true
    systemctl daemon-reload
    systemctl enable cast-power.service
    systemctl restart cast-power.service
    systemctl is-active cast-power.service
    ;;
  remove)
    systemctl disable --now cast-power.service || true
    rm -f /usr/local/bin/cast-power /etc/systemd/system/cast-power.service
    systemctl daemon-reload
    echo "removed"
    ;;
  *) echo "Usage: $0 [install|remove]"; exit 2 ;;
esac
