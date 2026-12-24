# Architecture

This document describes the design of the released software. It names the components, the data they keep, the trust boundaries and the failure behaviour. See the [release checklist](../release-checklist.md) for verification steps.

## Deployment view

```mermaid
flowchart LR
  subgraph WS["Other computers, optional"]
    CX[Codex] -->|"HTTPS, report key"| RX
    CC[Claude Code] -->|"HTTPS, report key"| RX
  end
  GW[LiteLLM gateway]
  subgraph PI[Device]
    RX["Telemetry receiver, port 4318"] -->|"UID-checked Unix socket"| CO[Collector]
    CO -->|"reads allowances with device sign-ins"| TL[Codex and Claude programs]
    CO -->|"local ingest command"| DB[(SQLite)]
    IN["Ingest command"] --> DB
    BE["Backend, loopback only"] <--> DB
    KI[Kiosk browser under Cage] -->|HTTP| BE
    DP[Display service] <-->|"settings and state"| BE
    DP --> BL[Backlight]
    TS[Touchscreen] --> DP
    TS --> KI
  end
  BE -->|"read only"| GW
  PC[PC preview] -->|"SSH tunnel"| BE
  WS2["Workstation, optional SSH companion"] -.->|"SSH, usage metadata only"| IN
```

The device collects the allowances itself, so they keep updating while the other computers are off. Token metrics from other computers arrive at the telemetry receiver over the home network, and each computer sends the report key. The SSH companion is an optional alternative. The device does not need it, and the default set-up does not use it.

## Components

| Component | Runs as | Responsibility |
|---|---|---|
| Backend | `dashboard` | Serves the page and sanitised JSON on loopback, polls LiteLLM, computes the windows and removes old history. |
| Collector | `dashboard-collector` | Reads the Codex and Claude allowances with the device's own sign-ins, queues the records and writes them to the database. |
| Telemetry receiver | `dashboard-receiver` | Accepts OpenTelemetry metrics from Codex and Claude Code. It listens on loopback, or on the home network when a report key is set. |
| Ingest command | The collector account when run locally. `dashboard-ingest` for the optional SSH path | Validates batches of records and stores them idempotently. |
| Companion collector (optional) | Workstation user | Sends records over SSH to the ingest command. It is not used by default. |
| Kiosk | `dashboard-kiosk` | Runs one browser under Cage on the local seat. |
| Display service | `dashboard-display` | Applies the idle policy to the backlight and the touchscreen. |
| Setup command | An administrator with `sudo` on the device | Changes settings, enters credentials, manages connected computers and runs checks. |
| Backup command | Root, through `sudo` | Saves and restores the settings and history. |

## Data contracts

All timestamps are stored as UTC epoch milliseconds. The interface converts them to Europe/London. Event time and ingest time are stored separately.

| Table | Purpose | Key |
|---|---|---|
| `usage_event` | Token deltas by provider, model and token category, with an optional reported cost | Source, session hash, counter epoch, sequence, model and category |
| `counter_checkpoint` | Last cumulative counter, its epoch and observation time | Source, session hash, model and category |
| `quota_observation` | Percentage used, window duration, reset time and plan | Source, provider, limit ID and the source observation time |
| `gateway_request` | Recorded spend and tokens for one LiteLLM scope | Gateway identity, scope type, scope ID and request ID |
| `coverage` | Observed collection intervals per source, with the last heartbeat | Source and start time |
| `manual_value` | Credit balances and saved resets, reported by a collector or entered by the administrator | Provider, field and origin (`manual` or `reported`) |
| `setting` | Persisted display settings, the currency exchange rate and the time of the last report from another computer | Setting name |

### Counters

- A sample with the same epoch and a time at or before the checkpoint is a duplicate or late cumulative sample. It is ignored because the later sample already includes it.
- A new epoch starts a new counter from zero. If the source has no epoch, a decrease in a later sample starts a new epoch.
- The delta and the checkpoint are written in one immediate transaction. Checkpoints for sessions that may still report are never pruned.
- Claude Code token totals come from OpenTelemetry only. The status line supplies allowances only, so one request cannot be counted twice.
- Usage that a Claude Code session reported before the receiver started is used only as a baseline. It is not counted.

### Coverage

- A source sends heartbeats. An interval closes at its last heartbeat when the configured gap is exceeded. A late backlog extends coverage only for the period it observed.
- Each window is served with a coverage state of `complete`, `partial` or `none`. A total is null when coverage is `none`. Zero is served only when collection was observed.
- A window is `complete` only when every source heard from in it covers all of it. A source that stopped before the window, such as a replaced collector, does not count.

### Gateway records

Spend rows are upserted because a gateway can correct or delay them. Each poll overlaps the previous one. Absent cost or token values stay null and mark the total as partial.

### Storage access

The backend, the collector and the ingest command share one database directory through a dedicated group. The database uses write-ahead logging and a busy timeout. Ingest limits the batch size, the row count and the line length. The collector deletes queued data only after it receives a commit acknowledgement, and its queue has a size limit.

## Settings

The configuration files supply the defaults. The setup command writes them and checks the whole file before it replaces it. Display settings saved from the page or the setup command are stored in the database and take precedence over the file. The setup command can clear them. Invalid values are rejected as a set, and the previous valid settings stay in force. See [configuration](../configuration.md).

## Display power policy

```mermaid
stateDiagram-v2
  [*] --> Normal
  Normal --> Dimmed: total idle reaches dim timeout
  Dimmed --> Normal: any input, or settings change
  Dimmed --> Off: total idle reaches shutoff timeout, no contacts, grab held
  Off --> Waking: touch down, brightness restored
  Off --> Normal: settings change or fault
  Waking --> Normal: all contacts released, grab released
```

- Total idle time is measured from the last local input with a monotonic clock. An active contact is never idle. The two timer transitions are disabled while Always on is set.
- The defaults are 30 minutes to dim, 45 minutes in total to shut off, and 65% of normal brightness while dimmed. The shutoff timeout must be greater than the dim timeout.
- A tap while dimmed restores brightness and also reaches the page. Only the first tap after shutoff is consumed.
- Shutoff order: drain pending events, require no active contacts, take the exclusive grab, check contacts again, then turn off the backlight. If any step fails, the panel stays dimmed and the service retries later.
- Wake order: restore brightness on touch down, then keep the grab until every contact is released. Contact state is read again after a dropped-event notification.
- Any settings change restores normal brightness and restarts the idle timer.
- If the input device fails, the service restores brightness first and then searches for the device again. A service manager hook restores brightness after any exit, including a forced kill, and the service restores it again at start.
- The compositor, browser, backend and collector are unaffected by the backlight state.

The display service connects to the backend through a local Unix socket, and each side checks the peer account. The service validates settings itself and keeps the last valid policy while the backend is unavailable.

## Trust boundaries

- The backend listens on 127.0.0.1 only and validates the `Host` and `Origin` headers.
- An SSH tunnel also arrives from loopback, so a loopback address does not identify the kiosk. Display changes are accepted only when the full address and port pair matches one established socket owned by the kiosk account. Any other result is refused. The kiosk account has no login shell and is denied SSH access. Preview clients can view the display state but cannot change it.
- A device rule grants the display service access to the touchscreen event node and the panel backlight only. It is not a member of the general input or video groups.
- The telemetry receiver listens on loopback by default. When a report key is set, it also accepts private IPv4 senders that send the key in the `X-Report-Key` header. It refuses internet addresses and browser requests, compares the key in constant time, and reads only the token and cost metrics, with the type, the model and a session identifier, which is hashed. The account email and the other attributes are discarded.
- Remote connections complete a TLS handshake in a bounded worker before HTTP parsing. The certificate authenticates the receiver and the report key authorizes submissions. The setup command can switch remote access off.
- The receiver has no access to the provider home, gateway credential or database. The collector owns `/run/ai-usage-collector/metrics.sock` and checks the peer UID with `SO_PEERCRED` before reading a bounded frame. A successful submission requires an acknowledgement after ingestion. The receiver sends no HTTP headers over this socket. The standalone SSH companion only accepts loopback connections.
- The LiteLLM credential is readable by the backend account only. It is sent over verified HTTPS, or HTTP to a loopback tunnel, and never follows a redirect. It is configured separately from the identity being measured. The owner can set `allow_lan_http` to accept plain HTTP to a private IPv4 address. That exposes the credential to anyone who can observe the local network, so HTTPS or a tunnel is preferred.
- The optional SSH companion key can run only the ingest command. It has no shell, forwarding or terminal access.
- The collector and the ingest command both apply a strict field allowlist and reject unknown fields. Session identifiers are hashed. Account identifiers, paths, prompts and responses are never queued.
- Backups hold the gateway key, report key and TLS identity. They are private, and the Codex and Claude sign-ins are never included.

## Failure behaviour

| Failure | Result |
|---|---|
| Gateway offline | The LiteLLM column is hidden, the layout reflows to two columns, and readiness checks repeat every 30 seconds until the gateway answers. While it is online, the check runs every 10 minutes by default. |
| Key rejected or endpoint unsupported | Reported separately from offline in the footer and details. |
| Workstation asleep | The last observation stays visible with its age and is marked stale. Coverage becomes partial. |
| Telemetry port cannot be opened | The receiver service fails readiness and retries. The collector keeps reading the allowances on the device. |
| Browser or service crash | The service manager restarts it with bounded retries and memory limits. |
| Quota window expired | The allowance is shown as awaiting an update. Usage is not assumed to be zero. |

## Decisions

| Decision | Reason | Trade-off |
|---|---|---|
| Python standard library and SQLite | Small footprint and few dependencies on a device with under 2 GB of memory. | More code than a web framework. |
| Cage with Chromium | Native Wayland kiosk with a maintained browser. | Memory use must be measured. |
| Allowances read on the device | The limits update when the other computers are off. | The device needs its own sign-ins and the Codex and Claude programs. |
| Token metrics pushed to the device over the home network with a key | Works without SSH accounts on the workstations, using HTTPS and the report key. | Clients need a trusted issuer and a matching host name. Renew the certificate before expiry. |
| Hardware backlight control | Compositor power management did not hold on this panel. | Needs a narrow device permission rule. |
