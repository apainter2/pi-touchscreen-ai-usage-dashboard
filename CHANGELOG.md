# Changelog

## Unreleased

## v1.1.0 - 2027-01-01

This version shows which release is installed.

**Upgrading?** Back up the device first. Settings, sign-ins and history are kept. Upgrades from v0.1.0 or later need no migration. For older installations, follow the migration instructions in the installation guide.

### Added

- Installed version on the information page and in the `status` command.

## v1.0.0 - 2027-01-01

This version makes the display settings clearer and adds control of the dimmed brightness from the touchscreen.

**Upgrading?** Back up the device first. Settings, sign-ins and history are kept. Upgrades from v0.1.0 need no migration. For older installations, follow the migration instructions in the installation guide.

### Verification

- Installed the same dashboard code on an existing Raspberry Pi running v0.1.0. All five services started without warnings, and the saved settings were kept.
- A fresh operating system installation, a full spare-card restore and a reboot on this version remain unverified.

### Added

- Dimmed brightness control on the Display page.

### Changed

- The Display page on the panel shows the panel state only when something is wrong. The view from a computer always shows it.
- The settings on the Display page have more space between them when the panel state is hidden.
- The brightness setting on the Display page is now named Brightness in use.
- The turn-off setting on the Display page now says that it counts total idle time. The timers work as before.

## v0.1.0 - 2026-12-24

The first public release brings Codex and Claude Code usage, allowance resets and LiteLLM spend to a 7-inch Raspberry Pi touchscreen. It targets 64-bit Raspberry Pi OS with Python 3.13 and an 800 × 480 display.

**Upgrading an existing installation?** Back up the device first. Follow the migration instructions in the installation guide for HTTP senders or custom TLS wrappers. Automatic rollback requires two releases with the isolated receiver.

### Verification

- Before the final TLS helper refactor, verified an upgrade from a custom TLS receiver on an existing Raspberry Pi installation. All five services started automatically after reboot. New Windows Codex and Linux (WSL) Claude Code reports over TLS 1.3 matched the clients' token counts. The gateway check succeeded. Remote plaintext and missing-key requests were rejected.
- Checked the upgraded backup and database integrity. A fresh operating system installation, a full spare-card restore and physical touch input after this upgrade remain unverified.

### Security

- Share the TLS server policy between the receiver and connection tests. Check that the listener requires TLS 1.2 or later. Use a fixed destination path in the gateway redirect test.
- Isolated the network receiver from provider sign-ins and database access. Added listener readiness checks and restricted automatic rollback to compatible releases.
- Refuse archived LAN HTTP gateway permissions. Use `restore --disable-gateway` for migration.
- Added read-only GitHub Actions tests, source and history scanning and validation of deployment scripts.

### Added

- Versioned installer archives with SHA-256 checksums, published after automated tests and secret scans.
- TLS for remote telemetry, certificate provisioning and renewal, scoped PC setup and validated TLS backup and restore. Existing HTTP senders require migration.

- Touchscreen page for an 800 × 480 panel, with allowance bars for Codex and Claude, reset times and a marker for the elapsed share of each window.
- Credits and saved resets, with a manual entry for values that the provider does not report.
- Token and cost tables for the last 24 hours and the last 5 days, with models, cache categories and an explanation of each figure.
- API cost estimates at standard list prices, with a lower-bound mark where usage or cost is missing.
- Currency selection between US dollars and pounds sterling, using the European Central Bank reference rate of each working day.
- Read-only LiteLLM spend reading for one configured user or key, with a readiness check and recorded spend totals.
- Display power policy: dimming, turning the backlight off, tap to wake and the Always on setting, changeable from the page or the setup command.
- Brightness control on the Display page.
- Time of the last report from a connected computer, on the information page.
- Update intervals for limits, tokens and gateway spend, shown in the footer.
- Setup command with a menu and matching subcommands for the gateway, the key, the display, the labels, the currency and the connected computers.
- Collection of Codex and Claude allowances on the device, with the device's own sign-ins.
- Connection of other computers that send Codex and Claude Code token metrics over the home network, protected by a report key, with a connection script for the computer.
- Commands to show, replace and switch off the report key.
- Installer for a release archive, with separate installation of the official Codex and Claude Code programs after checksum verification.
- Rollback to the previous release, keeping settings and history.
- Backup and restore of settings and history, from the device or over SSH.
- SSH tunnel preview of the page at `/preview`.
- Synthetic demo server and screenshot capture for documentation.
- Unit tests and a privacy check of the tracked files.
- MIT licence.

### Changed

- Claude Code usage from helpers that share a model and an export time is counted in full.
- Restore writes every file before it replaces any, keeps a copy of whatever was there, and never follows a link.
- The connection script leaves metrics that already go to another system unchanged.
- A collector that stopped before the period on screen no longer marks its totals as partial.
- The readiness check of an offline LiteLLM gateway repeats every 30 seconds, instead of every 10 minutes.
