# Contributing

Thank you for helping with the dashboard. This guide explains how to propose a change and what the project expects from it.

## Before you start

- Read the [README](README.md) and the [architecture](docs/architecture/README.md).
- Check the [security policy](SECURITY.md). Report a suspected vulnerability or an exposed secret privately to the project owner. Do not open a public issue or pull request for it.
- For a larger change, open an issue first to agree on the approach.

## Ground rules

- The dashboard runs on a Raspberry Pi with 2 GB of memory. Keep the dependencies small. The backend uses the Python standard library and SQLite.
- The services run without root privileges, and the browser keeps its sandbox. Do not weaken either.
- Keep the backend on loopback. The telemetry receiver is the only listener that may accept other computers, and it requires TLS and a report key for remote senders.
- Store no credentials, keys, addresses, host names, home paths or personal details in the repository. The full Git history is public.
- Use fictional examples. Use `operator@dashboard.example.invalid` for accounts, `192.0.2.10` for addresses, `https://gateway.example.invalid` for a gateway and placeholders such as `<LITELLM_API_KEY>` for secrets.
- Write documentation in plain, complete sentences. Keep every command, path, setting and number exact.

## Set up a checkout

Install OpenSSL for the certificate tests. Clone the repository and work on a branch of your own. Keep one topic per branch.

Use Python 3.13 or later to run the tests.

## Run the checks

Run the unit tests from the repository root:

```bash
python -m unittest discover -s tests -v
```

Run the privacy check. It reads the tracked files and reports likely secrets, private network addresses, home directory paths and e-mail addresses:

```bash
python scripts/check_privacy.py
```

Run both checks before submitting a pull request and include the results.

The interface can be checked with synthetic data. The demo server serves the real page with invented values:

```bash
python3 scripts/demo_server.py --scenario online --port 8790
```

The scenarios are `online`, `offline`, `reset`, `many`, `stale`, `empty`, `pounds` (large costs) and `dollars`. All except `dollars` show pounds sterling. Open `http://127.0.0.1:8790/` in a browser. The capture script in `scripts/capture_screenshots.cjs` renders the screenshots at 800 × 480. See the [screenshots guide](docs/screenshots/README.md).

## Automated checks

GitHub Actions runs the tests on Python 3.13 and 3.14, validates packaging and checks tracked files and Git history. Jobs have read-only repository access. The one historical Gitleaks fingerprint identifies a synthetic fixture in the initial snapshot. The fixture now generates its value at runtime. Never suppress a whole detector or file. Keep new credentials out of test data, screenshots and logs.

## Submit a change

1. Make the change, with tests for any behaviour that changes.
2. Update the documentation that describes the change, and add an entry under `Unreleased` in the [changelog](CHANGELOG.md).
3. Run the unit tests and the privacy check.
4. Commit with a clear message that describes the change.
5. Open a pull request against the default branch. Describe what changed, how you tested it and any step that you could not check.

The maintainer reviews the change, runs the checks on the device where needed and merges it.

## Code and documentation style

- Follow the style of the surrounding code. Keep functions small and named for what they do.
- Name the setting or the file in every error message. Do not repeat a secret value in a message or a log line.
- Add tests with synthetic fixtures. Do not use recorded data from a real account.
- Keep the documentation consistent with the code. When a default, a limit or a command changes, change every guide that mentions it.

## Licence

The project uses the [MIT licence](LICENSE). By submitting a change, you agree that it is released under the same licence. Do not submit material that you do not have the right to contribute.
