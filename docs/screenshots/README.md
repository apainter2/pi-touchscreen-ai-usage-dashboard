# Screenshots

All data in these screenshots is synthetic. The names, models, costs, rates, times and figures are invented for documentation. They do not come from any account, device or network. The clock is fixed at 09/01/2030 14:30.

The images are 800 × 480 captures of the touchscreen page, except the preview, which shows the page in a 800 × 480 frame inside a browser. They are rendered from the demo server in `scripts/demo_server.py`, which serves the real page with synthetic data. The capture script is `scripts/capture_screenshots.cjs`. See [CONTRIBUTING](../../CONTRIBUTING.md#run-the-checks).

## Gallery

### Dashboard, last 24 hours

![Dashboard showing the last 24 hours](dashboard-24-hours.png)

The main view. It shows the 5-hour and weekly allowances for the Codex and Claude accounts, with reset times and the elapsed-time marker on each bar. The token and cost tables show the last 24 hours, with the API estimates for Codex and Claude Code and the recorded LiteLLM spend. The footer shows the LiteLLM state, how often each kind of figure is updated, the last update time, the device label and the Display button.

### Dashboard, last 5 days

![Dashboard showing the last 5 days](dashboard-5-days.png)

The same view for the last 5 days, selected with the `Last 5 days` button. The LiteLLM panel shows the spend and the requests for the five days.

### About this data

![About this data panel](information.png)

The information panel, opened with the `i` button. It states the installed version, the scope of the figures, the source and the time of the last observation for each provider, when a connected computer last reported, the coverage, and the caveats of the cost estimates.

### Display settings

![Display settings panel](display-settings.png)

The display panel, opened with the `Display` button. It shows the brightness in use, the dimmed brightness, the Always on switch, and the times for dimming and turning off. The changes are saved with the `Save` button, and they apply within a few seconds.

### Preview from a computer

![Preview of the page in a browser frame](pc-preview.png)

The preview at `/preview`, opened through an SSH tunnel from a computer. The page is shown at the panel size inside a browser frame, with a `Reload` button. The preview shows the data but does not change the display settings. See [operations](../operations.md#preview-from-a-computer).

### Gateway offline

![Page with the LiteLLM gateway offline](gateway-offline.png)

The gateway did not answer. The LiteLLM column is hidden, the footer reads `LiteLLM offline`, and the two provider columns fill the width. The device checks the gateway again every 30 seconds while it is offline.

### Allowance after a reset

![Page after the 5-hour Claude allowance reset](allowance-after-reset.png)

The 5-hour Claude allowance has reset to 0%. The card shows the next reset as `Resets Wed 19:29`, in 4h 59m.

### Many models

![Page with more models than the table shows](many-models.png)

The token tables show two models for each provider. The `+1 more` and `+2 more` labels show how many models are not listed. The model details for a provider open from its token table.

### Model details

![Model details for Codex in the last 24 hours](model-details.png)

The details panel for Codex in the last 24 hours. It lists the API cost estimate, then each model with its total tokens, its cost, and its input, cached input, cache write, output and reasoning tokens. Reasoning is part of the output and is not added again.

### Stale data

![Page with allowances older than the stale limit](stale-data.png)

The allowance data is 3 hours old. Each provider card shows a `3h old` label. The cost estimates show a `≥` mark, because part of the period was not observed.

### No data

![Page with no provider observations](no-data.png)

No observation has arrived from Codex or Claude. Each card shows `No data`, and the token tables show `No observations`. The LiteLLM figures still show, because the gateway is read separately.

### Large costs in pounds

![Page with large costs shown in pounds sterling](costs-in-pounds.png)

Larger costs for the last 5 days. The header shows `GBP at 0.75`, which is a synthetic rate, and the LiteLLM card shows the recorded amount in US dollars beside the pounds. Costs are stored in US dollars and converted for display. See [data and costs](../data-and-costs.md#currency).

### Costs in dollars

![Page with costs shown in US dollars](costs-in-dollars.png)

The currency is set to US dollars, which is the default for a new installation. The other screenshots use pounds sterling.
