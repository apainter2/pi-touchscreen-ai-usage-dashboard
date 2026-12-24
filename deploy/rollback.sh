#!/bin/sh
# Return to the previous release. Settings and history are kept. Run as root.
set -eu
[ "$(id -u)" = 0 ] || { echo "run as root" >&2; exit 1; }
base=/opt/ai-usage-dashboard
previous=$(readlink "$base/previous") || { echo "no previous release" >&2; exit 1; }
[ -d "$base/$previous" ] || { echo "the previous release is missing" >&2; exit 1; }
if [ ! -f "$base/$previous/deploy/systemd/ai-usage-receiver.service" ]; then
  echo "Previous release lacks receiver isolation. Use the offline recovery procedure." >&2
  exit 1
fi
current=$(readlink "$base/current")
ln -sfn "$previous" "$base/current.new"
mv -T "$base/current.new" "$base/current"
ln -sfn "$current" "$base/previous"
install -m 0644 "$base"/current/deploy/systemd/*.service /etc/systemd/system/
systemctl daemon-reload
systemctl restart ai-usage-dashboard.service
systemctl restart ai-usage-collector.service ai-usage-receiver.service
systemctl restart ai-usage-display.service ai-usage-kiosk.service
echo "now running ${previous#releases/}"
