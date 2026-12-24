# Configuration

The device has two configuration files, both in `/etc/ai-usage-dashboard`:

- `dashboard.toml` configures the backend, the storage, the LiteLLM gateway, the display and the currency.
- `collector.toml` configures the collector and the separate network receiver. Only the collector has access to provider sign-ins and the usage database.

The installer creates both files from the examples in the release only if they do not exist. The owner is `root` and the group is `dashboard-config`, with mode `0640`.

Prefer the setup command over editing these files. The command checks the whole file before it replaces it and keeps your comments. See [operations](operations.md#setup-menu). Changes to `dashboard.toml` take effect after `ai-usage-dashboard.service` restarts. After editing `collector.toml`, restart both `ai-usage-collector.service` and `ai-usage-receiver.service`. The receiver reads a systemd credential copy at startup. The standalone SSH companion accepts loopback telemetry only.

Unknown sections and keys are rejected. Missing keys take the defaults shown below. Error messages name the setting and never repeat its value.

## dashboard.toml

### [server]

| Setting | Default | Allowed values | Meaning |
|---|---|---|---|
| `host` | `127.0.0.1` | A loopback address literal | The address the backend listens on. The page is not reachable from other computers. |
| `port` | `8765` | 1 to 65535 | The port of the backend. The page is at `http://127.0.0.1:8765/` on the device. |
| `device_label` | `example-kiosk` | 1 to 64 printable characters | The name shown in the footer of the page. Change it to the name of your device. |
| `control_socket` | `/run/ai-usage-dashboard/control.sock` | A path | The local socket between the backend and the display service. |

### [kiosk]

| Setting | Default | Meaning |
|---|---|---|
| `account` | `dashboard-kiosk` | The account of the browser on the panel. Only this account may change display settings from the page. |
| `display_account` | `dashboard-display` | The account of the display service, which controls the backlight and the touchscreen. |

### [storage]

| Setting | Default | Allowed values | Meaning |
|---|---|---|---|
| `database` | `/var/lib/ai-usage-dashboard/usage.sqlite3` | A path | The SQLite database that holds the usage history. |
| `retention_days` | `30` | 5 to 3650 | Days of history to keep. Older rows are deleted when the backend starts, and then once a day. |

### [collection]

| Setting | Default | Allowed values | Meaning |
|---|---|---|---|
| `stale_after_seconds` | `900` | 1 to 2592000 | After this many seconds without an observation, the page marks the data as stale. |
| `gap_after_seconds` | `300` | 1 to 2592000 | A missing heartbeat longer than this ends the period of coverage. Totals for that period are shown as partial. |

### [litellm]

| Setting | Default | Allowed values | Meaning |
|---|---|---|---|
| `base_url` | `""` (empty) | An HTTPS URL, an HTTP URL on a loopback host, or an HTTP URL on a private IPv4 address with `allow_lan_http` | The gateway address. An empty value disables LiteLLM. The URL must not contain credentials, a query or a fragment. |
| `allow_lan_http` | `false` | `true` or `false` | Accepts unencrypted HTTP to a private IPv4 address. The gateway key is then visible on the network. |
| `credential_file` | `/etc/ai-usage-dashboard/litellm.key` | A path | The file that holds the gateway key. It must be readable only by its owner. |
| `scope_type` | `key` | `key` or `user` | Whether the scope identifies a key or a user. |
| `scope_id` | `""` (empty) | Text without control characters, required when `base_url` is set | The identity whose spend is measured. This is not the key that reads the data. |
| `readiness_interval_seconds` | `600` | 1 to 2592000 | Seconds between readiness checks while the gateway is online. While it is offline, the check repeats every 30 seconds. |
| `spend_interval_seconds` | `300` | 1 to 2592000 | Seconds between spend reads while the gateway is online. For a gateway on the same network, 30 keeps the figures close to live. Each read requests the last `spend_overlap_seconds` of records again. |
| `spend_overlap_seconds` | `3600` | 1 to 2592000 | Each spend read starts this many seconds before the previous one, so that late records are picked up. |
| `timeout_seconds` | `8` | 1 to 2592000 | Timeout for each request to the gateway. |

### [display]

| Setting | Default | Allowed values | Meaning |
|---|---|---|---|
| `always_on` | `false` | `true` or `false` | When `true`, the panel never dims or turns off. |
| `dim_after_minutes` | `30` | 1 to 10080 | Minutes of total idle time before the panel dims. |
| `off_after_minutes` | `45` | 1 to 10080, greater than `dim_after_minutes` | Minutes of total idle time before the backlight turns off. |
| `normal_percent` | `100` | 1 to 100 | Brightness in use, as a percentage of the panel maximum. |
| `dim_percent` | `65` | 1 to 100 | Brightness while dimmed, as a percentage of the normal brightness. |
| `backlight` | `auto` | `auto` or a device name under `/sys/class/backlight` | The backlight to control. |
| `touchscreen` | `auto` | `auto` or an input device name | The touchscreen to watch for input. |

Values saved from the setup command or from the page take precedence over these defaults. The display settings are stored in the database, and the setup command can clear them.

### [currency]

| Setting | Default | Allowed values | Meaning |
|---|---|---|---|
| `code` | `USD` | `USD` or `GBP` | The currency for costs. Costs are stored in US dollars. Pounds sterling are converted with the exchange rate described in [data and costs](data-and-costs.md#currency). |

## collector.toml

### [transfer]

| Setting | Default in the shipped file | Allowed values | Meaning |
|---|---|---|---|
| `local_config` | `/etc/ai-usage-dashboard/dashboard.toml` | An absolute path | The configuration that the collector uses to write to the database on the same device. |
| `interval_seconds` | `60` | 5 to 3600 | Seconds between transfers of queued records. |
| `timeout` | `30` | 5 to 600 | Seconds allowed for one transfer. |

The SSH settings `ssh_target` and `identity_file` belong to the optional workstation collector. They cannot be combined with `local_config`.

### [codex]

| Setting | Default in the shipped file | Allowed values | Meaning |
|---|---|---|---|
| `enabled` | `true` | `true` or `false` | Turns on the Codex collector. |
| `sessions_dir` | `/var/lib/dashboard-collector/.codex/sessions` | A path | The folder of Codex session files on the device. The collector reads only token usage records from it. |
| `codex_binary` | `/opt/ai-usage-dashboard/tools/codex` | A path or a glob pattern | The Codex program that reads the allowances. A glob selects the newest match. |
| `limits_interval_seconds` | `300` | 60 to 86400 | Seconds between readings of the Codex allowances. |
| `backfill_days` | `5` | 0 to 30 | Days of existing session files to read the first time the collector scans. |

### [claude]

| Setting | Default in the shipped file | Allowed values | Meaning |
|---|---|---|---|
| `enabled` | `true` | `true` or `false` | Turns on the Claude collector. |
| `listen_host` | `127.0.0.1` | A loopback address literal, or an IPv4 address when `key_file` is set | The address of the telemetry receiver. The setup command `computers` sets `0.0.0.0` to accept other computers. |
| `listen_port` | `4318` | 0 to 65535 | The port of the telemetry receiver. The PC helper expects 4318. Remote connections require TLS 1.2 or later. |
| `key_file` | not set | An absolute path | The file that holds the report key. The receiver loads `server.pem` and `server.key` from its directory when listening beyond loopback. Other computers must send this key in the `X-Report-Key` header. The setup command `computers` sets it to `/etc/ai-usage-dashboard/report-key`. |
| `plan` | `pro` | Up to 64 characters | The plan name shown beside the Claude allowances. |
| `claude_binary` | `/opt/ai-usage-dashboard/tools/claude` | A path | The Claude Code program that reads the allowances with `/usage`. If the setting is removed, the Claude allowances are not read. |
| `limits_interval_seconds` | `300` | 60 to 86400 | Seconds between readings of the Claude allowances. |

### [state]

| Setting | Default in the shipped file | Meaning |
|---|---|---|
| `directory` | `/var/lib/dashboard-collector/state` | The folder of the collector's queue and counters. The backup includes its counters. |

## Workstation collector (optional)

The repository includes `companion/companion.example.toml` for a collector that runs on a workstation and sends records over SSH to the device. It is an optional alternative. The device collector does not need it. Its settings are in the same format. Do not place credentials in any configuration file.
