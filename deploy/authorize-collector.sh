#!/bin/sh
# Allow one collector public key to submit usage batches, and nothing else.
# Run as root on the device:  authorize-collector.sh < collector.pub
# This replaces any collector key authorized earlier.
set -eu
[ "$(id -u)" = 0 ] || { echo "run as root" >&2; exit 1; }
read -r type key _ || true
[ "$type" = ssh-ed25519 ] || { echo "an ssh-ed25519 public key is required" >&2; exit 1; }
case $key in ''|*[!A-Za-z0-9+/=]*) echo "invalid public key" >&2; exit 1;; esac
file=/var/lib/dashboard-ingest/.ssh/authorized_keys
command='/usr/bin/env PYTHONPATH=/opt/ai-usage-dashboard/current/src PYTHONDONTWRITEBYTECODE=1 /usr/bin/python3 -m ai_usage_dashboard ingest --config /etc/ai-usage-dashboard/dashboard.toml'
umask 077
printf 'restrict,command="%s" %s %s usage-collector\n' "$command" "$type" "$key" > "$file.new"
chown root:dashboard-ingest "$file.new"
chmod 0640 "$file.new"
mv "$file.new" "$file"
echo "collector key authorized"
