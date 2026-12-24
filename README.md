<img src="assets/branding/project-icon-ai.png" alt="Project icon: three chart bars with the letters AI" width="96">

# Pi Touchscreen AI Usage Dashboard

AI usage, limits and costs on a Raspberry Pi with a built-in 7-inch touchscreen.

![Dashboard with synthetic data: allowances, recorded gateway spend and model usage](docs/screenshots/dashboard-24-hours.png)

*Illustrative data. All values and names are synthetic.*

## What it does

- Shows the 5-hour and weekly allowances of your ChatGPT (Codex) and Claude accounts, with reset times and a marker for the elapsed share of each window.
- Reads those allowances on the device itself, with its own sign-in, every 5 minutes. It sends no message to a model.
- Protects remote telemetry with HTTPS and a report key. [Connect a computer](docs/providers.md#connect-a-computer).
- Counts tokens from Codex and Claude Code sessions, on the device or on other computers on your home network that you connect.
- Shows API cost estimates for those tokens at standard list prices, in US dollars or pounds sterling.
- Shows recorded spend, tokens and requests from a LiteLLM gateway, for one user or one key, read-only.
- Shows the last 24 hours and the last 5 days.
- Dims the panel after a set idle time, turns it off after a longer one, and wakes it on touch.
- Lets you [back up settings and history](docs/operations.md#backup) on demand and roll back between compatible releases.

After installation or an upgrade, [verify automatic startup and live reporting](docs/operations.md#verify-after-a-reboot).

## What it does not do

- It does not collect prompts, responses or source code. It keeps token counts, model names, times and hashed session identifiers only.
- It does not show usage from computers that are not connected to it, or from web and mobile chats. Token totals cover the Codex and Claude Code sessions on the device and on connected computers. The LiteLLM figures cover the configured scope.
- It does not show bills. Costs are estimates at list prices. They exclude subscription charges, credit deductions, tool fees and discounts.
- It does not provide a web administration interface. Administration is done on the device over SSH.
- It does not change any AI account. It reads allowances and does not send messages to a model to do so.

## Prerequisites

- A Raspberry Pi with a 7-inch DSI touchscreen at 800 × 480. The project was tested on a device with 2 GB of memory, Raspberry Pi OS 64-bit (Debian 13) and Python 3.13.
- The packages `cage`, `chromium`, `fonts-liberation2` and `python3` on the device.
- A Codex and a Claude Code account to sign in with on the device, if you want their allowances.
- Optional: a LiteLLM gateway and a key with access to its spend logs route.
- SSH access to an account on the device that can use `sudo`. Git is optional for a published release.

## Quick start

Upgrading an earlier installation? Read the [receiver migration steps](docs/providers.md#migrate-from-http) and [recovery instructions](docs/operations.md#offline-recovery) before replacing services.

1. Open **Releases** on the GitHub project page. Download `release.tar` and `release.tar.sha256` from **v0.1.0**. [Verify the checksum and install](docs/installation.md#1-download-and-verify-the-release).
2. Install the Codex and Claude Code programs on the device. See [installation](docs/installation.md#3-install-the-codex-and-claude-code-programs).
3. Sign in to Codex and Claude on the device. See [providers](docs/providers.md#codex-and-claude-limits-on-the-device).
4. Optional: set up LiteLLM. See [providers](docs/providers.md#litellm-set-up).
5. Optional: connect other computers. See [providers](docs/providers.md#connect-a-computer).
6. Check the service and the panel. See [installation](docs/installation.md#5-first-checks).

## Guides

- [Installation](docs/installation.md): packages, release archive, tools, sign-in, first checks and uninstall.
- [Providers and computers](docs/providers.md): Codex and Claude sign-in, LiteLLM set-up, connecting and disconnecting computers.
- [Configuration](docs/configuration.md): every setting in `dashboard.toml` and `collector.toml`.
- [Operations](docs/operations.md): setup menu, services, logs, updates, rollback, backup, restore, display settings and the preview.
- [Data and costs](docs/data-and-costs.md): what is measured, what each figure means and how costs are estimated.
- [Troubleshooting](docs/troubleshooting.md): symptoms, causes and actions.
- [Screenshots](docs/screenshots/README.md): a captioned gallery of the interface.
- [Architecture](docs/architecture/README.md) and [security policy](SECURITY.md).
- [Contributing](CONTRIBUTING.md) and [changelog](CHANGELOG.md).
- [Example configuration](config/dashboard.example.toml).

## Licence

This project is available under the [MIT licence](LICENSE).

The ChatGPT, Codex, OpenAI, Claude, Anthropic and LiteLLM names and logos belong to their owners. They identify the services shown on the page and are not covered by this licence. This project is not affiliated with or endorsed by those companies.
