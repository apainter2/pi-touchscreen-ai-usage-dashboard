# Installation

This guide installs the dashboard on the Raspberry Pi from a release archive. Run the commands on the device unless a step says otherwise. Use an account that can run `sudo`, for example `operator@dashboard.example.invalid`.

Upgrades keep your settings, sign-ins, gateway key and history. The installer never replaces them.

For existing HTTP senders or a custom TLS override, follow the [TLS migration procedure](providers.md#migrate-from-http) before upgrading.

## Before you start

1. Check that the device runs the tested configuration: a 64-bit Raspberry Pi OS with Python 3.13 and the 7-inch touchscreen at 800 × 480.
2. Install these packages with the device's package manager: `cage`, `chromium`, `fonts-liberation2`, `openssl` and `python3`.

The installer checks the packages and stops with `missing package: NAME` if one is not installed.

## 1. Download and verify the release

On the GitHub project page, open **Releases** and select **v1.1.0**. Under **Assets**, download `release.tar` and `release.tar.sha256` from the same release into an empty directory. The automatic **Source code** downloads have a different layout.

If you downloaded the files on a workstation, copy both to an empty directory on the device. Replace the example SSH destination with your own.

```bash
ssh operator@dashboard.example.invalid 'mkdir dashboard-v1.1.0'
scp release.tar release.tar.sha256 operator@dashboard.example.invalid:dashboard-v1.1.0/
```

On the device, change into the download directory (`cd ~/dashboard-v1.1.0` for the example). Check the archive before extracting or running anything.

```bash
sha256sum -c release.tar.sha256
```

Continue only if you see `release.tar: OK`. If verification fails, stop and download both files again from the official release. A checksum detects a damaged or mismatched download. It does not authenticate the publisher independently.

For a build from a reviewed checkout, see the [release checklist](release-checklist.md#local-archive-check).

## 2. Install the release

Run these steps on the device, in the directory that holds `release.tar`.

1. Extract the installer from the archive:

```bash
tar -xf release.tar deploy/install.sh
```

2. Run the installer. Use `v1.1.0` for this release. For a different build, replace `v1.1.0` with a unique release name. Use only letters, digits, dots, underscores and hyphens, and do not start the name with a dot. For example, `2026.12.23` is a valid name.

```bash
sudo sh deploy/install.sh v1.1.0 < release.tar
```

The installer does the following:

- It creates the service accounts, groups and data directories.
- It creates the database if it does not exist.
- It unpacks the release to `/opt/ai-usage-dashboard/releases/RELEASE_ID` and makes it the current release.
- It creates `dashboard.toml` and `collector.toml` only if they do not exist.
- It installs the setup, backup and sign-in commands.
- It enables and starts five services, including an isolated telemetry receiver.

Use a new `RELEASE_ID` for each release. If the name already exists, the installer does not replace that release.

## 3. Install the Codex and Claude Code programs

The dashboard runs the official Codex and Claude Code programs to read allowances. The script downloads both programs, checks them against the publishers' checksums and installs them under `/opt/ai-usage-dashboard/tools`.

Run this command on the device. Replace `CODEX_VERSION` with the Codex release version and `CODEX_SHA256` with the SHA-256 checksum of its archive, as published by the Codex project.

```bash
sudo sh /opt/ai-usage-dashboard/current/deploy/install-tools.sh CODEX_VERSION CODEX_SHA256
```

The script accepts an optional third argument, `CLAUDE_VERSION`. Without it, the script installs the latest Claude Code release.

The script runs only on 64-bit Arm (`aarch64`) devices. It prints `installed Codex CODEX_VERSION and Claude Code CLAUDE_VERSION` when it finishes.

## 4. Sign in

Sign in to Codex and Claude on the device. See [providers](providers.md#codex-and-claude-limits-on-the-device). Sign-ins are not part of the backup, so you must sign in again after a reinstall.

## 5. First checks

1. Check the service and the collectors:

```bash
sudo ai-usage-dashboard-setup status
```

Check that `ai-usage-receiver.service` is active as well. A successful start with metrics enabled requires a bound listener and a response from the collector socket. The first line shows the installed version. The next line shows `ai-usage-dashboard.service: active` when the backend runs. Each `collector` line shows when a provider was last observed. A provider that has not been signed in shows `never observed`.

2. Check the configuration and the database:

```bash
sudo ai-usage-dashboard-setup diagnostics
```

The output begins with `configuration: valid` when the file is correct. It then shows the number of rows in each table. Diagnostics print no keys, addresses or scope identifiers.

3. Look at the panel. It shows `Up to date` in the header once data arrives. If it shows `No data` or `No observations`, see [troubleshooting](troubleshooting.md).

## Uninstall

Uninstalling stops the services and removes the release, the commands and the tools under `/opt/ai-usage-dashboard`. It does not remove the installed packages.

1. Make a backup first. See [operations](operations.md#backup).
2. Run the uninstall script from the current release:

```bash
sudo sh /opt/ai-usage-dashboard/current/deploy/uninstall.sh
```

This keeps the settings, the Codex and Claude sign-ins, the gateway key and the history.

Backups outside the installation remain sensitive after removal. To purge the installation, including the settings, sign-ins, keys, history and service accounts, add `--purge`. This cannot be undone:

```bash
sudo sh /opt/ai-usage-dashboard/current/deploy/uninstall.sh --purge
```
