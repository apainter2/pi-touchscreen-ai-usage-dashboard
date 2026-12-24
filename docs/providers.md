# Providers and computers

This guide covers the three sources of data: the Codex and Claude allowances that the device reads itself, the usage that other computers send, and the LiteLLM gateway. For what each figure means, see [data and costs](data-and-costs.md).

## Codex and Claude limits on the device

The device reads the 5-hour and weekly allowances of each account every 5 minutes. It uses its own sign-in for this. The reading sends no message to a model.

- Codex: the device starts the Codex program and requests the account's rate limits. It also reads the credit balance and the saved resets that Codex reports.
- Claude: the device runs `/usage` in Claude Code. Claude Code answers that command itself.

These readings continue when your other computers are off.

### Sign in to Codex

Run this command on the device:

```bash
sudo ai-usage-dashboard-codex login --device-auth
```

Follow the instructions that the program prints.

### Sign in to Claude

1. Start Claude Code on the device:

```bash
sudo ai-usage-dashboard-claude
```

2. At the Claude Code prompt, type `/login` and complete the sign-in.

The sign-ins belong to the collector account. They are stored under its home directory, `/var/lib/dashboard-collector`. They are not part of the backup. After you reinstall the device, sign in again.

### Plan label

The `plan` setting in `collector.toml` sets the plan name that the panel shows beside the Claude allowances. The shipped value is `pro`. See [configuration](configuration.md#collectortoml).

### Credits and saved resets

Codex reports its credit balance and saved resets through the sign-in. Claude does not report these values to the dashboard. You can enter a Claude credit balance by hand, and the panel labels it `manual`:

```bash
sudo ai-usage-dashboard-setup manual set claude credits '$8.50'
```

Clear a value that you entered by hand:

```bash
sudo ai-usage-dashboard-setup manual clear claude credits
```

The field can also be `saved_resets`. Each value is up to 32 printable characters. The page shows the change at its next refresh.

## Codex and Claude Code on other computers

Codex and Claude Code can send token metrics from other computers on your home network to the device. The metrics contain token counts, model names, session identifiers that are hashed, and times. They do not contain logs or prompts.

Keep these limits in mind:

- Usage from before a computer was connected is not counted.
- A session that was already open when you connect a computer does not report until you start it again.
- Codex reports one total per turn and model. The dashboard prices each total at standard rates, so the estimate is a lower bound.
- Claude Code reports its own cost estimate. The dashboard uses that figure when it is present.
- Remote reports use HTTPS on TCP port 4318. Only on-device loopback clients may use plain HTTP. Keep the port inside your trusted network.

### Connect a computer

Use Python 3.13 or later and OpenSSL on the device. Replace `dashboard.example.invalid` throughout with one DNS name that resolves on every client, or use one stable IPv4 address. Replace `operator` with your SSH login. Verify the device's SSH host key before copying anything.

1. **First setup only.** On the device, issue a certificate for the chosen name and generate a report key.

```sh
sudo ai-usage-dashboard-setup computers --tls-name dashboard.example.invalid
```

This command replaces the issuer and key every time. Use `sudo ai-usage-dashboard-setup computers` without options to show an existing key privately. On a new device without TLS files, the plain command uses the device hostname. Anyone with this shared key can submit figures. Keep the output out of screenshots, shell arguments and logs.

2. Create a private directory on the PC and keep it in place. Run the following commands there. The public issuer authenticates the device. Never copy `server.key` to a client.

```sh
scp operator@dashboard.example.invalid:/etc/ai-usage-dashboard/issuer.pem issuer.pem
scp operator@dashboard.example.invalid:/opt/ai-usage-dashboard/current/scripts/connect_pc.py connect_pc.py
python3 connect_pc.py dashboard.example.invalid --ca issuer.pem
```

Enter the report key at the hidden prompt. The helper checks HTTPS, including the certificate name, and sends an empty authenticated report before editing files. It refuses redirects. An existing metrics destination or conflicting Claude trust file requires manual configuration. Review the result for each application. A partial setup can leave one app configured.

3. Run the helper in each operating system where the application runs. It only edits the current user's home. For example, use `py -3.13 connect_pc.py dashboard.example.invalid --ca issuer.pem --only codex` in Windows PowerShell and `python3 connect_pc.py dashboard.example.invalid --ca issuer.pem --only claude` in WSL. Copy both files into each environment first. Without `--only`, it configures both applications.

Codex stores the absolute public issuer path in `otel.metrics_exporter.otlp-http.tls.ca-certificate` in `~/.codex/config.toml`. Claude Code uses `NODE_EXTRA_CA_CERTS` in `~/.claude/settings.json`. This extends trust for the Claude process. Keep the issuer file protected against replacement. Both settings files contain the report key. Protect them and any initial `.bak-dashboard` copies using your operating system's file permissions.

4. Quit Codex fully and reopen it. Start a new Claude Code session. Complete a normal turn in each and allow up to two minutes for export and transfer. Check the last report time for each provider on the dashboard. An empty connection check does not count as usage.

### Migrate from HTTP

Stop remote exporters, restrict incoming port 4318, and keep both an offline image and a private backup. Use the old setup tool to run `computers --off` before upgrading an HTTP installation. This avoids trying to start a remote listener without certificates. Install the new release, then follow [Connect a computer](#connect-a-computer). Never give a current key to an old HTTP helper.

**Existing native TLS installations.** Keep the identity and report key in `/etc/ai-usage-dashboard/`. The installer changes the report key and server key to root ownership, group `dashboard-receiver` and mode `0640`. The receiver starts separately and verifies that it can submit data to the collector.

**Custom TLS wrappers.** The installer stops before changing files if it detects a collector `tls.conf` override. Keep a private recovery copy of the override, any wrapper and its identity. Stop the collector. Place the matching public `issuer.pem`, `server.pem` and protected `server.key` alongside the existing `report-key` in `/etc/ai-usage-dashboard/`. Keep secrets root-only until the installer sets their group. Move only the custom TLS override out of the active unit directory, then run `sudo systemctl daemon-reload` and install the new release. Do not enable both listeners. Verify a real turn from each configured client before reopening general access. Preserving the same issuer, certified hostname and key avoids reconfiguring the clients. Make a fresh backup. See [offline recovery](operations.md#offline-recovery) if an older installation is needed.

### Renew the certificate

The server certificate lasts 1,095 days. The signing key is discarded after issuance. Check the expiry and name on the device.

```sh
openssl x509 -in /etc/ai-usage-dashboard/server.pem -noout -enddate -ext subjectAltName
```

Before expiry or after changing the server name, repeat all connection steps, replacing the issuer at the same path on each PC. Save a fresh private backup. To replace only the report key, use the next procedure.

### Change the key

Changing the key stops every connected computer from reporting until you connect it again.

1. On the device, replace the key:

```bash
sudo ai-usage-dashboard-setup computers --new-key
```

2. On each computer, repeat steps 2 through 4 in [connect a computer](#connect-a-computer) again, with the new key.

### Remove a computer

On the computer that you want to remove, run:

```bash
python3 connect_pc.py dashboard.example.invalid --ca issuer.pem --remove
```

The script removes the settings it added, and leaves other settings in place. Use the original issuer path and the same optional app selection. Removal does not revoke the shared key. Rotate it if a computer is lost.

### Stop all computers from reporting

On the device, run:

```bash
sudo ai-usage-dashboard-setup computers --off
```

This restarts the receiver, deletes the key and stops the telemetry receiver from listening on the home network. Each computer must be connected again before it can report.

## LiteLLM set-up

The LiteLLM integration only reads spend. It calls two routes on the gateway:

- `/health/readiness`, to check that the gateway is reachable and healthy.
- `/spend/logs/v2`, to read the spend logs.

Create the key for the gateway with access to the route `/spend/logs/v2` only. The dashboard does not need any other access.

The reporting scope names the identity whose spend is measured. It is not the key that reads the data.

- `key` measures one key. The scope ID is the hashed key identifier, not the secret.
- `user` measures one user. The scope ID is that user's ID.

Set up LiteLLM in this order. The scope must be set before the base URL.

1. Set the reporting scope. Use either the key form or the user form:

```bash
sudo ai-usage-dashboard-setup set-scope key <HASHED_KEY_ID>
```

```bash
sudo ai-usage-dashboard-setup set-scope user <USER_ID>
```

Replace the placeholder with your value. The command prints `Reporting scope saved.`

2. Set the base URL and restart the backend:

```bash
sudo ai-usage-dashboard-setup --restart set-url https://gateway.example.invalid
```

The command prints the readiness and spend endpoints it will use. Use HTTPS. Plain HTTP is accepted only on a loopback address, or on a private IPv4 address when you add `--allow-lan-http`. Plain HTTP exposes the key to anyone who can watch the network. Use an SSH tunnel if HTTPS is unavailable. Restores refuse archived LAN HTTP permission.

3. Store the key. The command asks for the key with a hidden prompt, so do not type it on the command line:

```bash
sudo ai-usage-dashboard-setup set-key
```

At the prompt `Gateway key (hidden):`, enter `<LITELLM_API_KEY>`. The key must be printable ASCII without spaces, and at most 4096 characters. The file is owned by the backend account and readable only by it. The command prints `Key saved. It is used from the next spend check.`

4. Test the gateway:

```bash
sudo ai-usage-dashboard-setup test
```

A working set-up prints `readiness: online` and `read access: ok`. If it does not, see [troubleshooting](troubleshooting.md#litellm).

To stop using LiteLLM, open the setup menu, choose `2`, and enter `-` as the base URL. Then restart the backend.

To remove the key from the device, run:

```bash
sudo ai-usage-dashboard-setup remove-key
```

This does not revoke the key at the gateway. Revoke it there too, if it is no longer needed.
