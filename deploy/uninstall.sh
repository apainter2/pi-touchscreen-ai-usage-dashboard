#!/bin/sh
# Stop and remove the dashboard. Run as root on the device.
# Settings, sign-ins, the gateway key and history are kept unless --purge is given.
set -eu
[ "$(id -u)" = 0 ] || { echo "run as root" >&2; exit 1; }
units="ai-usage-receiver.service ai-usage-collector.service ai-usage-kiosk.service ai-usage-display.service ai-usage-dashboard.service"
for unit in $units; do
  systemctl disable --now "$unit" 2>/dev/null || true
  rm -f "/etc/systemd/system/$unit"
done
systemctl daemon-reload
rm -f /etc/udev/rules.d/99-z-ai-usage-dashboard.rules /usr/local/sbin/ai-usage-dashboard-setup \
  /usr/local/sbin/ai-usage-dashboard-backup \
  /usr/local/sbin/ai-usage-dashboard-codex /usr/local/sbin/ai-usage-dashboard-claude
rm -f /var/lib/dashboard-ingest/.ssh/authorized_keys
udevadm control --reload
udevadm trigger --action=change --subsystem-match=input
chvt 1 || true
rm -rf /opt/ai-usage-dashboard
if [ "${1:-}" = --purge ]; then
  rm -rf /etc/ai-usage-dashboard /var/lib/ai-usage-dashboard /var/lib/dashboard-ingest /var/lib/dashboard-kiosk \
    /var/lib/dashboard-collector
  for account in dashboard-receiver dashboard-collector dashboard-ingest dashboard-kiosk dashboard-display dashboard; do
    userdel "$account" 2>/dev/null || true
  done
  for group in dashboard-data dashboard-config; do
    groupdel "$group" 2>/dev/null || true
  done
fi
echo "removed. Installed packages were not changed."
