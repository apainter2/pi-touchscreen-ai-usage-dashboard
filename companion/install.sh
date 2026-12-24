#!/bin/sh
# Install or upgrade the collector for the current user. Existing settings and
# collected state are kept.
set -eu
here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
code=$HOME/.local/share/ai-usage-companion
settings=$HOME/.config/ai-usage-companion
units=$HOME/.config/systemd/user
mkdir -p "$code" "$settings" "$units"
chmod 700 "$settings"
rm -rf "$code/ai_usage_companion"
cp -R "$here/ai_usage_companion" "$code/"
rm -rf "$code/ai_usage_companion/__pycache__"
if [ ! -e "$settings/companion.toml" ]; then
  (umask 077; cp "$here/companion.example.toml" "$settings/companion.toml")
  echo "edit $settings/companion.toml before starting the service"
fi
cp "$here/ai-usage-companion.service" "$units/"
systemctl --user daemon-reload
echo "installed. Start with: systemctl --user enable --now ai-usage-companion.service"
