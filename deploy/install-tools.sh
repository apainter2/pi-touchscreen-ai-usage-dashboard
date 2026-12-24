#!/bin/sh
# Download the official Codex and Claude Code programs for this device, check
# them against the publishers' checksums and install them. Run as root.
# Usage: install-tools.sh CODEX_VERSION CODEX_SHA256 [CLAUDE_VERSION]
set -eu
[ "$(id -u)" = 0 ] || { echo "run as root" >&2; exit 1; }
[ "$(uname -m)" = aarch64 ] || { echo "only aarch64 is supported" >&2; exit 1; }
codex=${1:?Codex version required}
codex_sum=${2:?SHA-256 of the Codex archive required}
tools=/opt/ai-usage-dashboard/tools
claude_base=https://downloads.claude.ai/claude-code-releases
claude=${3:-$(curl -fsSL "$claude_base/latest")}
case $codex$claude in *[!0-9A-Za-z.-]*) echo "invalid version" >&2; exit 1;; esac
work=$(mktemp -d /var/tmp/ai-usage-tools.XXXXXX)
trap 'rm -rf "$work"' EXIT
cd "$work"
install -d -m 0755 "$tools"

name=codex-aarch64-unknown-linux-musl
curl -fsSL -o codex.tar.gz "https://github.com/openai/codex/releases/download/rust-v$codex/$name.tar.gz"
echo "$codex_sum  codex.tar.gz" | sha256sum -c --quiet
tar -xzf codex.tar.gz --no-same-owner "$name"
install -m 0755 "$name" "$tools/codex.new"
mv "$tools/codex.new" "$tools/codex"

curl -fsSL -o manifest.json "$claude_base/$claude/manifest.json"
claude_sum=$(python3 -I -c 'import json; print(json.load(open("manifest.json"))["platforms"]["linux-arm64"]["checksum"])')
curl -fsSL -o claude "$claude_base/$claude/linux-arm64/claude"
echo "$claude_sum  claude" | sha256sum -c --quiet
install -m 0755 claude "$tools/claude.new"
mv "$tools/claude.new" "$tools/claude"
echo "installed Codex $codex and Claude Code $claude"
