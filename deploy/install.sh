#!/bin/sh
# Install or upgrade one release. Run as root on the device:
#   install.sh RELEASE_ID < release.tar
# Settings, credentials and history are never replaced.
set -eu
[ "$(id -u)" = 0 ] || { echo "run as root" >&2; exit 1; }
release=${1:?release ID required}
case $release in *[!A-Za-z0-9._-]*|.*) echo "invalid release ID" >&2; exit 1;; esac
base=/opt/ai-usage-dashboard
target=$base/releases/$release

for package in cage chromium fonts-liberation2 python3 openssl; do
  dpkg-query -W -f='${Status}' "$package" 2>/dev/null | grep -q 'ok installed' || { echo "missing package: $package" >&2; exit 1; }
done

for group in dashboard-data dashboard-config; do
  getent group "$group" >/dev/null || groupadd --system "$group"
done
account() { # name home shell
  id "$1" >/dev/null 2>&1 || useradd --system --user-group --home-dir "$2" --shell "$3" "$1"
}
account dashboard /var/lib/ai-usage-dashboard /usr/sbin/nologin
account dashboard-display /nonexistent /usr/sbin/nologin
account dashboard-kiosk /var/lib/dashboard-kiosk /usr/sbin/nologin
account dashboard-ingest /var/lib/dashboard-ingest /bin/sh  # Runs one forced command only.
usermod -aG dashboard-data,dashboard-config dashboard
usermod -aG dashboard-data,dashboard-config dashboard-ingest
usermod -aG dashboard-config dashboard-display
account dashboard-collector /var/lib/dashboard-collector /usr/sbin/nologin
usermod -aG dashboard-data,dashboard-config dashboard-collector
collector_home=/var/lib/dashboard-collector
install -d -o dashboard-collector -g dashboard-collector -m 0700 \
  "$collector_home" "$collector_home/.codex" "$collector_home/.codex/sessions" \
  "$collector_home/.claude" "$collector_home/workspace"
install -d -o dashboard -g dashboard-data -m 2770 /var/lib/ai-usage-dashboard
# SQLite gives its journal files the mode of the database, so set that first.
database=/var/lib/ai-usage-dashboard/usage.sqlite3
[ -e "$database" ] || install -o dashboard -g dashboard-data -m 0660 /dev/null "$database"
chmod 0660 "$database"
install -d -o dashboard-kiosk -g dashboard-kiosk -m 0700 /var/lib/dashboard-kiosk
install -d -o root -g dashboard-ingest -m 0750 /var/lib/dashboard-ingest /var/lib/dashboard-ingest/.ssh
install -d -o root -g root -m 0755 /etc/ai-usage-dashboard "$base" "$base/releases"

if [ ! -e "$target" ]; then
  staging=$(mktemp -d "$base/releases/.staging.XXXXXX")
  trap 'rm -rf "$staging"' EXIT
  tar -x --no-same-owner --no-same-permissions -C "$staging"
  [ -f "$staging/src/ai_usage_dashboard/__main__.py" ] || { echo "not a release archive" >&2; exit 1; }
  chown -R root:root "$staging"
  chmod -R u=rwX,go=rX "$staging"
  mv "$staging" "$target"
  trap - EXIT
fi

if [ ! -e /etc/ai-usage-dashboard/dashboard.toml ]; then
  install -o root -g dashboard-config -m 0640 "$target/config/dashboard.example.toml" /etc/ai-usage-dashboard/dashboard.toml
fi
if [ ! -e /etc/ai-usage-dashboard/collector.toml ]; then
  install -o root -g dashboard-config -m 0640 "$target/deploy/collector.toml" /etc/ai-usage-dashboard/collector.toml
fi
if [ ! -e "$collector_home/.claude/settings.json" ]; then
  install -o dashboard-collector -g dashboard-collector -m 0600 "$target/deploy/claude-settings.json" "$collector_home/.claude/settings.json"
fi
runuser -u dashboard -- env PYTHONPATH="$target/src" PYTHONDONTWRITEBYTECODE=1 \
  python3 -c 'from ai_usage_dashboard.config import load_config; load_config("/etc/ai-usage-dashboard/dashboard.toml")'

if [ -L "$base/current" ] && [ "$(readlink "$base/current")" != "releases/$release" ]; then
  ln -sfn "$(readlink "$base/current")" "$base/previous"
fi
ln -sfn "releases/$release" "$base/current.new"
mv -T "$base/current.new" "$base/current"

cat > /usr/local/sbin/ai-usage-dashboard-setup <<'EOF'
#!/bin/sh
export PYTHONPATH=/opt/ai-usage-dashboard/current/src PYTHONDONTWRITEBYTECODE=1
exec /usr/bin/python3 -P -m ai_usage_dashboard.setup_cli "$@"
EOF
chmod 0755 /usr/local/sbin/ai-usage-dashboard-setup
cat > /usr/local/sbin/ai-usage-dashboard-backup <<'EOF'
#!/bin/sh
exec /usr/bin/python3 -I -B /opt/ai-usage-dashboard/current/deploy/backup.py "$@"
EOF
chmod 0755 /usr/local/sbin/ai-usage-dashboard-backup
for tool in codex claude; do
  cat > "/usr/local/sbin/ai-usage-dashboard-$tool" <<EOF
#!/bin/sh
# Run $tool as the collector account, which holds its sign-in.
cd /var/lib/dashboard-collector/workspace
exec /usr/sbin/runuser -u dashboard-collector -- /usr/bin/env -i \\
  PATH=/opt/ai-usage-dashboard/tools:/usr/bin:/bin LANG=C.UTF-8 TERM="\${TERM:-dumb}" \\
  HOME=/var/lib/dashboard-collector CODEX_HOME=/var/lib/dashboard-collector/.codex \\
  DISABLE_AUTOUPDATER=1 /opt/ai-usage-dashboard/tools/$tool "\$@"
EOF
  chmod 0755 "/usr/local/sbin/ai-usage-dashboard-$tool"
done

install -m 0644 "$target"/deploy/systemd/*.service /etc/systemd/system/
install -m 0644 "$target"/deploy/udev/99-z-ai-usage-dashboard.rules /etc/udev/rules.d/
udevadm control --reload
udevadm trigger --action=change --subsystem-match=backlight
udevadm trigger --action=change --subsystem-match=input
udevadm settle
systemctl daemon-reload
systemctl enable ai-usage-collector.service ai-usage-dashboard.service ai-usage-display.service ai-usage-kiosk.service
systemctl restart ai-usage-dashboard.service
systemctl restart ai-usage-collector.service ai-usage-display.service ai-usage-kiosk.service
echo "installed $release"
