# Data and costs

This guide explains where each figure comes from, what it means, how often it updates and what the device stores. For the settings that control collection, see [configuration](configuration.md).

## What is measured and from where

| Figure | Source | How it is collected |
|---|---|---|
| Codex allowances (5-hour and weekly), credits and saved resets | The Codex program on the device, with its own sign-in | The device reads the account's rate limits. The reading sends no message to a model. |
| Claude allowances (5-hour and weekly) | Claude Code on the device, with its own sign-in | The device runs `/usage`. Claude Code answers it without a model message. |
| Claude Code token use and cost estimate | Claude Code on the device or on a connected computer | Claude Code sends OpenTelemetry metrics to the telemetry receiver. |
| Codex token use | Codex on a connected computer, and Codex session records on the device | A connected computer sends one total per turn and model. The device also reads token usage records in its own Codex session files, if any. |
| LiteLLM spend, tokens and requests | The LiteLLM gateway | The device reads the spend logs of the configured scope. Access is read-only. |
| Credit balance for Claude | Entered by hand | Set with the setup command. The panel labels it `manual`. |
| Exchange rate for pounds sterling | The European Central Bank reference rates | The device requests the daily rate file. The request carries no dashboard data. |

Claude Code sends only token counts and cost. The device keeps the model name, the session identifier in hashed form and the times. It discards the account email and the other attributes.

The dashboard does not count usage from devices that are not connected, or from chats outside Codex and Claude Code sessions.

## What each figure means

### Allowances

- The bar shows the share of the 5-hour or weekly window that the provider reports as used. The percentage is the same figure.
- `Resets` gives the time when the window resets. `in 1h 30m` gives the time left.
- The marker on each bar shows the share of the window that has passed. Use it to compare the usage with the time elapsed.
- After a window resets, the panel shows `Awaiting update` until the device observes a new figure. It does not assume zero usage.
- A figure older than `stale_after_seconds` (900 seconds by default) is marked stale.

### Credits and saved resets

- `Credits` shows the credit balance from the Codex sign-in, or `Unlimited` when Codex reports no limit. For Claude, it shows only a value entered by hand, labelled `manual`.
- `Saved resets` is the count that Codex reports. It shows a dash when no value is known.

### Token totals

- Input is the prompt tokens that were not served from the cache.
- Cached input is the prompt tokens served from the cache.
- Cache write is the prompt tokens written to the cache, where the provider reports them.
- Output is the generated tokens. Reasoning output is part of output. It is shown in the details, but it is not added again.
- Total tokens is the sum of these categories.

### Costs

Each provider and each model shows an `API est.` figure. It is an estimate of what the same tokens would cost at standard API list prices. Codex and Claude Code amounts are not subscription charges or deductions from purchased credits. They exclude tool fees and discounts. A cost that the source reports is used when it is present.

The LiteLLM figures are labelled `Recorded`. They are the spend that the gateway records.

### Coverage and the ≥ mark

The panel marks a total with `≥` when part of its period was not observed, or when part of its cost cannot be priced. The total is then a lower bound. A period is not observed when the device is off, the collector is stopped, or there is a gap between heartbeats longer than `gap_after_seconds` (300 seconds by default). A dash means that no value is available.

The details panel states the coverage of each source: complete, partial or none.

### Status labels

| Label | Meaning |
|---|---|
| `Up to date` | The newest observation is within `stale_after_seconds`. |
| `Stale · X old` | The newest observation is older than `stale_after_seconds`. |
| `No data yet` | No observation has arrived yet. |
| `Disconnected` | The browser cannot reach the backend. The time shown is the age of the last data it received. |
| `LiteLLM offline` | The gateway did not answer the readiness check. |

## How often each figure updates

The footer of the page shows the intervals in use under `Refresh every`: `Limits` for the allowances, `Tokens` for the transfer of token counts, and `LiteLLM` for the spend read.

| Figure | Update |
|---|---|
| The page on the panel and in the preview | Every 15 seconds. |
| Codex session records on the device | Every 30 seconds. |
| Codex allowances | Every 5 minutes, by default (`limits_interval_seconds`). |
| Claude allowances | Every 5 minutes, by default (`limits_interval_seconds`). |
| Claude status line | Checked every 10 seconds on the device. |
| Telemetry from connected computers | Sent by the computer about once a minute. Codex reports a turn after it ends. It is written to the database at the next transfer. |
| Transfer of queued records to the database | Every 60 seconds, by default (`interval_seconds`). |
| LiteLLM readiness check | Every 10 minutes by default (`readiness_interval_seconds`) while the gateway is online. Every 30 seconds while it is offline. |
| LiteLLM spend read | Every 5 minutes, by default (`spend_interval_seconds`). |
| Exchange rate for pounds sterling | At 16:10 Frankfurt time on working days. This is ten minutes after the usual European Central Bank publication. If the new rate is not yet published, the device tries again every 15 minutes for two hours. After that, it checks every six hours. |

When a spend read starts, it overlaps the previous read by `spend_overlap_seconds` (one hour by default). Each record is stored once, so the overlap does not add up twice. The first spend read covers the last 5 days.

## Costs

### How an estimate is made

For each request, the device multiplies each token category by its rate and adds the results. The rates are in US dollars per million tokens. They are kept in `src/ai_usage_dashboard/pricing.json`, which records the date of the table. The table lists the sources of the prices.

- Claude Code amounts are used as the source reports them. The table is used only when no amount is reported.
- Each Claude request is priced at the long-context rate when its prompt is above the threshold in the table, where the table has one.
- Codex totals are priced at the base rates, even for large turns, because the size of each request inside a turn is not known. As a result, a Codex estimate is a lower bound. The panel does not add `≥` to it for this reason. The mark appears only when usage or cost is missing.
- A model that is not in the table has no cost estimate. No amount is shown for it.
- Costs are stored in US dollars. The panel converts them only for display.

### Currency

The default currency is US dollars. To show pounds sterling, set the currency:

```bash
sudo ai-usage-dashboard-setup currency GBP --restart
```

The pound rate is derived from the European Central Bank reference rates. It is the rate of pounds per US dollar, calculated from the euro rates of the day, and it is stored to six decimal places with its date. The panel shows the rate beside the token totals, for example `GBP at 0.75`.

Until the first rate is fetched, the panel shows US dollars. After a failed fetch, the last rate stays in use.

## What is stored

The device stores its data in the SQLite database at `/var/lib/ai-usage-dashboard/usage.sqlite3`. The main tables are:

| Table | Holds |
|---|---|
| `usage_event` | Token counts by provider, model and category, with an optional reported cost. |
| `counter_checkpoint` | The last counter value for each session, so that repeated counts are not added twice. |
| `quota_observation` | The percentage used, the window length, the reset time and the plan name. |
| `gateway_request` | For each LiteLLM request: the request identifier, the time, the model, the token counts and the spend. |
| `coverage` | The intervals that each source was observed, with the last heartbeat. |
| `manual_value` | Credit balances and saved resets, from the provider or entered by hand. |
| `setting` | Display settings, the currency rate and the time of the last report from a connected computer. |

Session identifiers are stored as hashes. The collector keeps its own queue and counters in its state directory.

History is kept for `retention_days`, which is 30 days by default and at least 5 days. Older rows are removed when the backend starts and then once a day.

## What is never stored

- Prompts, responses and source code.
- The contents of Codex or Claude session files, apart from the token usage records.
- Claude Code account identifiers and email addresses.
- Provider sign-ins and tokens.
- The gateway key and the report key, except in their key files and in the backup.
- Request lines, keys and addresses in the log messages.

The page receives no URL, scope identifier, source name, account name or file path. Money is sent as a decimal string.
