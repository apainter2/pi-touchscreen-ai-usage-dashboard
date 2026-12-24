# Troubleshooting

Start with the checks below. Most messages from the setup command name the setting or the file to check. The messages never print a key.

## Checks

Run these on the device:

```bash
sudo ai-usage-dashboard-setup status
```

```bash
sudo ai-usage-dashboard-setup diagnostics
```

```bash
sudo journalctl -u ai-usage-dashboard.service
```

## Symptoms

| Symptom | Cause | Action |
|---|---|---|
| The panel shows `Disconnected`. | The browser cannot reach the backend, usually because the backend has stopped. | Run `sudo ai-usage-dashboard-setup status`. If the backend is not active, run `sudo systemctl restart ai-usage-dashboard.service` and read the journal. |
| `No data` for Codex or Claude, and `collector codex: never observed` or `collector claude: never observed` in the status. | The provider is not signed in on the device, or its program is not installed. | Sign in as described in [providers](providers.md#codex-and-claude-limits-on-the-device). Install the programs with [install-tools.sh](installation.md#3-install-the-codex-and-claude-code-programs) if they are missing. |
| The allowances are old, and the panel shows `Stale · X old`. | The device is off, the collector has stopped, the sign-in has expired, or the reading is failing. | Run `sudo ai-usage-dashboard-setup status`. Restart the collector with `sudo systemctl restart ai-usage-collector.service`. If the sign-in has expired, sign in again. |
| An allowance shows `Awaiting update` after its reset time. | The window has reset, and no new reading has arrived yet. | Wait for the next reading, which is every 5 minutes by default. The panel does not assume zero usage. |
| Codex or Claude usage from a connected computer does not appear. | The computer is not connected, the key has changed, the session started before the connection, or the sessions were not restarted. | The information page, opened with the `i` button, shows when each program on a connected computer last reported. Run the connection steps again with the current key. Start a new Claude Code session, and quit Codex fully and open it again. Check that the telemetry receiver listens with `sudo ai-usage-dashboard-setup computers`. |
| `Stopped: the dashboard refused the key` from `connect_pc.py`. | The key is wrong, or the key was replaced. | Show the current key with `sudo ai-usage-dashboard-setup computers`, and run `connect_pc.py` again. |
| `Stopped: the dashboard cannot be reached at that name` from `connect_pc.py`. | The name is wrong, the device is off, or the network blocks port 4318. | Use the exact DNS name or IPv4 address in the certificate. Check that the computer can reach the device on the home network. |
| `Stopped: that is not a key from the dashboard`. | The key was not pasted in full, or it has characters that are not allowed. | Copy the key again. A key has 32 to 256 letters, digits, hyphens or underscores. |
| `Codex: not changed: the Codex settings already use [otel]; edit them by hand`. | The Codex configuration already has its own `[otel]` table. | Edit the Codex configuration by hand, or remove the other `[otel]` settings, and run the script again. |
| `Claude Code: not changed: the Claude Code settings file has an unexpected layout`. | The Claude Code settings file is not a JSON object. | Correct the file by hand, and run the script again. |
| `not changed:` with `already sends metrics elsewhere`. | The program already exports its metrics to another system. The script does not replace that. | Keep the other system, or remove its settings by hand and run the script again. |
| Receiver startup fails. | Missing TLS files, occupied port or unavailable collector socket. | Check `systemctl status ai-usage-receiver ai-usage-collector`, receiver group access to both private files and the collector runtime directory. Never make private files world-readable. |
| TLS verification fails or the receiver cannot start. | Wrong issuer, expired certificate, missing files or a name mismatch. | Check both clocks, verify the certificate expiry and recopy the public issuer over SSH. See [TLS setup](providers.md#connect-a-computer). Never disable verification. |
| Codex still sends nothing after `connect_pc.py`. | Codex was not restarted, so it still uses its old settings. | Quit Codex fully and open it again. |
| A total shows `≥`. | Part of the period was not observed, or part of the cost could not be priced. The total is a lower bound. | Expected after the device or a computer was off. If it persists, check the collector and the connected computers. |
| A model has no cost in the details. | The model is not in the pricing table. | Install a release that has a newer `pricing.json`. |
| Costs show US dollars, not pounds. | The currency is `USD`, or no exchange rate has been fetched yet. | Run `sudo ai-usage-dashboard-setup diagnostics`. The device fetches the rate when the backend starts, and tries again if that fails. Check that the device can reach the internet, and check the journal for `exchange rate not available`. |
| The panel does not dim. | `always_on` is set, or the device has received input. | Run `sudo ai-usage-dashboard-setup display`. Check the Always on setting. |
| A tap wakes the panel but does not act on the page. | The first tap after the backlight turns off only wakes the panel. | Tap again. A tap while dimmed also reaches the page. |
| `Not changed: display.off_after_minutes must exceed display.dim_after_minutes`. | The two times are in the wrong order. | Set the turn-off time to a value greater than the dim time. |
| `Permission denied. Run with sudo.` | The setup command was run without `sudo`. | Run the command again with `sudo`. |
| `no database yet; start the dashboard service first`. | The backend has not created the database. | Run `sudo systemctl restart ai-usage-dashboard.service`. |
| `configuration: invalid or unreadable`. | The configuration file has an error, or it cannot be read. | Read the messages from the setup command. Correct the named setting, or restore the last good backup. |
| `key file: mode too open` in diagnostics. | The gateway key file is readable by other accounts. | Run `sudo ai-usage-dashboard-setup set-key` again. The command rewrites the file with the correct mode. |
| `key file: absent` in diagnostics, while LiteLLM is set up. | The key was removed, or it was never stored. | Run `sudo ai-usage-dashboard-setup set-key`. |
| `Failed: ...` from `ai-usage-dashboard-setup`, with an error type name. | An unexpected error occurred, such as a file or database problem. | Read the journal and the messages. Run `diagnostics`. |
| `a worker stopped unexpectedly` in the journal. | A part of the backend stopped. The service restarts. | Read the journal before the message. If it repeats, report it with the messages. |

## LiteLLM

`sudo ai-usage-dashboard-setup test` prints a readiness state and a read-access state. The panel shows the states as labels, such as `LiteLLM offline`. Use this table to act on them.

| State | Cause | Action |
|---|---|---|
| `disabled`, or `LiteLLM not set up` | The base URL is empty. | Run `sudo ai-usage-dashboard-setup --restart set-url https://gateway.example.invalid`, or enter the gateway address in the setup menu. |
| `offline`, or `LiteLLM offline` | The gateway did not answer, or it timed out. | Check the address, the network and the gateway. While the gateway is offline, the device checks every 30 seconds and reads the spend again after it recovers. |
| `invalid_address` | The name does not resolve, the certificate is not trusted, or the gateway answered with a redirect, which is never followed. | Check the spelling of the base URL and use the address that the gateway answers on directly, with a trusted HTTPS certificate. |
| `key_missing` | The key file is absent, is not a regular file, is readable by other accounts, is empty, or holds characters that are not allowed. | Run `sudo ai-usage-dashboard-setup set-key`. |
| `key_rejected` | The gateway refused the key, with status 401 or 403. | Check that the key is still valid and that it can read the spend logs route. Enter a new key with `set-key`. |
| `unsupported` | The gateway answered 404 or 405 for the readiness or spend route. | Check that the base URL points to the gateway, and that the gateway provides the route. |
| `incomplete` | The gateway answer was too large, had an unexpected shape, repeated its pages, or had unreadable rows. Totals are then partial. | Check the gateway. The panel marks the totals with `≥` until a complete read succeeds. |
| `checking` | A check or spend read is in progress. | Wait a few seconds and read the status again. |
| Recorded totals are zero or missing. | The scope does not match the spend you expect, or no spend has been read yet. | Run `sudo ai-usage-dashboard-setup diagnostics` to check that the scope is set. If you are not sure it is correct, set it again with `set-scope`, place `--restart` before the subcommand, and check the figures after the next spend read. |

## Installation and backup

| Message or symptom | Cause | Action |
|---|---|---|
| `missing package: NAME` | A package named in the installer is not installed. | Install the package with the device's package manager, and run the installer again. |
| `not a release archive` | The archive does not contain the dashboard source. | Create the archive with `git -c core.autocrlf=false archive --format=tar -o release.tar HEAD` in the checkout. |
| `invalid release ID` | The release name has characters other than letters, digits, dots, underscores or hyphens, or it starts with a dot. | Choose another name. |
| `run as root` | A script was run without `sudo`. | Run the script with `sudo sh`. |
| `only aarch64 is supported` | The Codex and Claude Code installer was run on a different kind of computer. | Run the installer on the 64-bit Arm device. |
| `no previous release` on rollback | Only one release is installed, or the previous release has been removed. | Install an earlier release with the installer. |
| `Failed: ...` from the backup command, or `send the output to a file` | The save output was sent to the terminal instead of a file. | Redirect the output to a file, as shown in [operations](operations.md#backup). |
| `send the archive to standard input` | The restore command was run without a redirected file. | Run the restore with `< dashboard-backup.tar.gz`. |
| `the archive cannot be read`, or a file is `damaged` | The backup file is incomplete or changed. | Copy the file again. The restore changes nothing when the archive fails the check. |
| A password prompt appears when you save or restore from a computer. | The remote account needs a password for `sudo`. | Run the command on the device and copy the file. |
