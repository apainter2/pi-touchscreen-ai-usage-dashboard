# Operations

This guide covers day-to-day administration of the device. Run the commands on the device with an account that can use `sudo`, unless a step says otherwise.

## Setup menu

Start the menu with:

```bash
sudo ai-usage-dashboard-setup
```

The menu offers these choices. Enter `0` to exit.

| Choice | Action |
|---|---|
| `1` | Show the service state and when each provider was last observed. |
| `2` | Show or change the LiteLLM base URL. Enter `-` to disable LiteLLM. |
| `3` | Change the reporting scope. |
| `4` | Enter or replace the gateway key. The key is requested with a hidden prompt. |
| `5` | Remove the gateway key from the device. |
| `6` | Test the gateway. |
| `7` | Set or clear a credit balance or saved resets by hand. |
| `8` | Change the device label. |
| `9` | Change the display settings. |
| `10` | Show diagnostics. |
| `11` | Change the currency. |
| `12` | Show, replace or switch off the connection of other computers. |

Each change is checked before it is saved. A rejected change prints `Not changed:` followed by the reason, and the previous settings stay in force.

## Setup commands

Each menu choice has a matching command. Run the commands with `sudo ai-usage-dashboard-setup`.

| Command | Purpose |
|---|---|
| `status` | Show the installed version, the service state and the collectors. |
| `endpoints` | Show the readiness and spend endpoints. |
| `set-url URL [--allow-lan-http]` | Set the LiteLLM base URL. |
| `set-scope {key,user} SCOPE_ID` | Set the reporting scope. |
| `set-key` | Enter the gateway key with a hidden prompt. |
| `remove-key` | Remove the gateway key from the device. |
| `test` | Check the readiness and read access to the gateway. |
| `manual {set,clear} {codex,claude} {credits,saved_resets} [VALUE]` | Set or clear a value entered by hand. |
| `label LABEL` | Set the device label. |
| `currency {USD,GBP}` | Set the currency for costs. |
| `computers [--tls-name HOST \| --new-key \| --off]` | Show connection details, renew the TLS identity and key, rotate only the key, or stop accepting other computers. |
| `display [--always-on on\|off] [--dim-after N] [--off-after N] [--normal-percent N] [--dim-percent N] [--reset]` | Show or change the display settings. |
| `diagnostics` | Show the configuration state, the key state and the row counts. |

Place `--restart` before `set-url`, `set-scope`, `label` or `currency` to restart the backend straight away:

```bash
sudo ai-usage-dashboard-setup --restart label kitchen-panel
```

Without `--restart`, the command prints the restart command to run later.

## Services

| Unit | Runs as | Purpose |
|---|---|---|
| `ai-usage-dashboard.service` | `dashboard` | The backend. It serves the page and its data on `127.0.0.1`, reads the gateway spend and removes old history. |
| `ai-usage-collector.service` | `dashboard-collector` | Reads provider allowances, accepts metrics through a local socket and writes usage to the database. |
| `ai-usage-receiver.service` | `dashboard-receiver` | Accepts telemetry on port 4318, validates remote TLS and report keys, and forwards usage through a Unix socket. |
| `ai-usage-display.service` | `dashboard-display` | Controls the backlight and the touchscreen for the idle policy. |
| `ai-usage-kiosk.service` | `dashboard-kiosk` | Runs the browser on the panel, under the Cage compositor. |

To restart one service, for example the backend:

```bash
sudo systemctl restart ai-usage-dashboard.service
```

To show the state of a service:

```bash
sudo systemctl status ai-usage-dashboard.service
```

## Logs

The services write their messages to the systemd journal. To show the messages of the backend:

```bash
sudo journalctl -u ai-usage-dashboard.service
```

The messages name a state or an error type. They do not contain keys, addresses or request content.

## Update

Before updating, make a [backup](#backup) and keep a recoverable image of the device. If changing from an older receiver or a custom service override, read [migration](providers.md#migrate-from-http) first. Schedule a maintenance window and keep an independent SSH session available.

Each release is installed next to the previous one. Settings, sign-ins, the gateway key and the history are kept.

1. Select the new version on the GitHub **Releases** page. Read the release notes and migration requirements.
2. [Download both assets and verify the checksum on the device](installation.md#1-download-and-verify-the-release). Stop if verification fails.

3. On the device, extract the installer and run it. Use a new release name:

```bash
tar -xf release.tar deploy/install.sh
```

```bash
sudo sh deploy/install.sh RELEASE_ID < release.tar
```

4. Check the result:

```bash
sudo ai-usage-dashboard-setup status
```

The installer restarts the services. Settings that are missing from the configuration files take their defaults. The installer does not reinstall the Codex and Claude programs. Run [install-tools.sh](installation.md#3-install-the-codex-and-claude-code-programs) again only when you want to update them.

## Verify after a reboot

Save a [backup](#backup) off the device first. Arrange a recovery option if SSH fails. A reboot briefly interrupts the screen and collection. Run `sudo systemctl reboot`, reconnect over SSH and check the new boot before restarting any services by hand.

```sh
uptime -s
for component in dashboard collector receiver display kiosk; do
  unit="ai-usage-$component.service"
  systemctl show "$unit" -p Id -p UnitFileState -p ActiveState -p SubState -p NRestarts
  sudo journalctl -b -u "$unit" -p err --no-pager
done
sudo ai-usage-dashboard-setup diagnostics
```

All five units should be enabled, active and running. Investigate unexpected restarts or errors in the current boot. Check that the panel shows the dashboard and responds to touch. If LiteLLM is configured, run `sudo ai-usage-dashboard-setup test` once networking is ready.

For [connected computers](providers.md#connect-a-computer), check the HTTPS endpoint and the trusted issuer on each client. From a client with OpenSSL, substitute the configured hostname and the path to the **public** issuer certificate. For an IP address use `-verify_ip` instead of `-verify_hostname`.

```sh
openssl s_client -connect dashboard.example.invalid:4318 \
  -servername dashboard.example.invalid -verify_hostname dashboard.example.invalid \
  -CAfile issuer.pem -verify_return_error -brief </dev/null
```

Expect certificate verification to succeed with TLS 1.2 or later. Never disable verification. A handshake alone cannot confirm delivery. Note each provider's last report time, then complete one normal turn in each configured client. This consumes account usage. Allow up to two minutes and confirm that **both report times advance** if using both clients. Compare the new usage with each client's own counters where available. Count cached input only once. If a report is missing, check [troubleshooting](troubleshooting.md) before rotating any keys.

Record pass or fail privately. Keep raw logs, credentials, certificate details, real hostnames and account usage out of public reports.

## Rollback

Automatic rollback requires two releases with the separate receiver service. The script checks this before switching releases. For older versions, use [offline recovery](#offline-recovery).

Rollback returns to the release that was running before the last update. Settings and history are kept.

1. Run the rollback script:

```bash
sudo sh /opt/ai-usage-dashboard/current/deploy/rollback.sh
```

The script prints `now running RELEASE_ID` with the name of the release that is now running.

2. Run the script again to return to the newer release.

Rollback switches between the last two releases that ran. Older releases stay on the device under `/opt/ai-usage-dashboard/releases`. Use the matching installer only for a compatible release. Rollback reports `no previous release` when the device has none.

## Offline recovery

If the previous version lacks receiver isolation, keep remote senders stopped and block inbound port 4318. Restore the pre-upgrade device image offline, including any previous service overrides and file permissions. Confirm the listening address and TLS settings before reconnecting. Never expose a legacy HTTP listener with an active report key. Prefer reinstalling a current release and importing a trusted backup when possible.

## Backup

The compressed archive contains settings, history, counters and any configured gateway key, report key, TLS private key and public certificates. It excludes provider sign-ins and installed software. The archive is **not encrypted**. Use encrypted storage and restrict access. Make a new backup after every key or certificate change.

### Save a backup from the device

In a private directory, create a new file with owner-only permissions before writing any bytes. These examples use a POSIX shell and refuse to overwrite an existing file. Check that the command succeeds before retaining the archive.

```sh
(umask 077 && set -C && sudo ai-usage-dashboard-backup save > dashboard-backup.tar.gz)
tar -tzf dashboard-backup.tar.gz
```

### Save a backup from a computer

Use the following command in a private directory. Remote sudo must permit this specific command without an interactive prompt. Otherwise save locally on the device and transfer the archive securely.

```sh
(umask 077 && set -C && ssh operator@dashboard.example.invalid sudo -n ai-usage-dashboard-backup save > dashboard-backup.tar.gz)
```

With remote reporting enabled, expect `issuer.pem`, `server.pem`, `server.key` and `report-key` alongside the configuration and databases. Do not post the archive or extract secrets into a checkout.

### Restore a backup

Restore only a trusted archive. Check its date and gateway settings privately. Restoring an old archive can reactivate a retired report key or an obsolete HTTP gateway. Missing optional secrets are removed from the destination. Remote reporting requires the standard report key path, a valid key, a matching TLS key pair and a valid issuer chain. An incomplete or expired set fails before services stop. Restore pre-TLS archives on an isolated, compatible installation first, then [migrate](providers.md#migrate-from-http) and save a new backup.

An archived `allow_lan_http = true` is rejected before services stop, even if the old address is currently unused. A remote gateway must use HTTPS. HTTP is allowed for a loopback tunnel. For an archive with older gateway settings, use this recovery command once you have secured a current backup.

```sh
sudo ai-usage-dashboard-backup restore --disable-gateway < dashboard-backup.tar.gz
```

This restores history, clears the endpoint, resets the LAN HTTP permission and credential path and removes the gateway key from the restored system. The original archive remains sensitive. Follow [gateway setup](providers.md#litellm-set-up) with a verified HTTPS address and fresh key. This flag does not bypass telemetry certificate validation.

The restore checks the archive structure, parses TOML, checks SQLite integrity and validates telemetry files before stopping services. Verify the certificate name against the intended host yourself. Services restart after installation. If a write fails, use the automatic recovery copy.

1. Copy the backup to the device, or run the command from the workstation as shown in step 2.

2. Restore the backup on the device:

```bash
sudo ai-usage-dashboard-backup restore < dashboard-backup.tar.gz
```

Or restore it from the workstation. This needs the same `sudo` rule as the save command:

```bash
ssh operator@dashboard.example.invalid sudo ai-usage-dashboard-backup restore < dashboard-backup.tar.gz
```

The restore prints `Restored. The services have been started again.` If the device held data before the restore, it also prints where that data was saved. It is kept under `/var/backups` as `ai-usage-dashboard-STAMP.tar.gz`. If writing the files fails, the message names this copy.

## After wiping the device

Use these steps to rebuild the device from a clean operating system. You need the release archive, the backup file and the Codex and Claude accounts.

1. Install the packages `cage`, `chromium`, `fonts-liberation2` and `python3` on the device.
2. Copy the release archive to the device, and install it as described in [installation](installation.md#2-install-the-release).
3. Install the Codex and Claude Code programs, as described in [installation](installation.md#3-install-the-codex-and-claude-code-programs).
4. Copy the backup to the device and restore it:

```bash
sudo ai-usage-dashboard-backup restore < dashboard-backup.tar.gz
```

5. Sign in to Codex and Claude again, as described in [providers](providers.md#codex-and-claude-limits-on-the-device). The sign-ins are not in the backup.
6. Check the device:

```bash
sudo ai-usage-dashboard-setup diagnostics
```

7. Check the computers. The report key is restored, so connected computers keep reporting if the device name has not changed. If the certificate name has changed, renew the certificate and reconnect each computer, as described in [providers](providers.md#connect-a-computer).

## After wiping a computer

Use these steps when you reinstall a workstation that reports usage. The device keeps its key, so you do not need to change anything on the device.

1. Install Codex and Claude Code on the computer, and sign in to both, as you normally would.
2. On the device, show the connection details and the key:

```bash
sudo ai-usage-dashboard-setup computers
```

3. Repeat steps 2 through 4 in [Connect a computer](providers.md#connect-a-computer). Keep the original device name and issuer.

Do not use `computers --new-key` only to reconnect a computer. It replaces the key, and every other computer must then be connected again.

## Display settings

The panel dims and turns off after a period of idle time. Idle time is the time since the last touch or key press on the device.

| Setting | Default | Meaning |
|---|---|---|
| Brightness in use | 100% | Brightness while you use the panel, as a percentage of the panel maximum. The page offers steps of 5% from 10%. |
| Dimmed brightness (% of in use) | 65% | Brightness while dimmed, as a percentage of the brightness in use. For example, 65% of a brightness in use of 70% is about 46% of the panel maximum. The page offers steps of 5% from 10%. |
| Always on | off | Turns both timeouts off. |
| Dim after | 30 minutes | Idle time before the panel dims. |
| Turn off after (total idle time) | 45 minutes | Idle time before the backlight turns off, counted from the last touch and not from dimming. It must be longer than the dim time. |

You can change all five settings on the panel. Touch the `Display` button, change the values and select `Save`. Use the setup menu, choice `9`, or this command, to change any value from a computer:

```bash
sudo ai-usage-dashboard-setup display --dim-after 30 --off-after 45
```

Use `--always-on on` or `--always-on off` to change the Always on setting. Use `--dim-percent` and `--normal-percent` to change the brightness levels. Use `--reset` to return every value to its default. The panel applies a change within a few seconds, and a change restores the normal brightness and restarts the idle timer.

On the panel, the page shows a status line only when something is wrong: `Display service not connected`, or a touch input fault. From a computer, the page always shows the panel state, such as `Panel: Dimmed`.

When the panel is dimmed, a tap restores the brightness and also reaches the page. When the backlight is off, the first tap only wakes the panel and does not reach the page.

## Preview from a computer

The preview shows the page at the size of the panel, 800 × 480, in a browser on a computer. The preview can show the data and the display state, but it cannot change the display settings.

1. On the computer, open an SSH tunnel to the device. The tunnel forwards the backend port, which is `8765` unless you changed `server.port`. Keep the session open while you use the preview.

```bash
ssh -L 8765:127.0.0.1:8765 operator@dashboard.example.invalid
```

2. In a browser on the computer, open the preview:

```
http://127.0.0.1:8765/preview
```

Use the `Reload` button in the preview header to refresh the page.
