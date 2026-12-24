# Security policy

## Reporting

For a public repository, use **Security → Report a vulnerability** when available. For a private project, contact the maintainer through the private channel used to arrange access. If neither is available, request a private contact channel without describing the finding. Include the affected release, impact and a minimal synthetic example in the private report. Do not include the exposed value in an issue, pull request or commit message.

Before making the project public, arrange a monitored private reporting channel. Enable GitHub private vulnerability reporting when available and verify the form from a separate account. Enable secret scanning and push protection where supported and require successful checks on the default branch when the plan permits.

## Rules

- The dashboard binds to loopback only. Remote viewing uses an SSH tunnel.
- The telemetry receiver also binds to loopback by default. When the owner connects other computers, it listens on the home network, accepts private addresses only, and requires TLS 1.2 or later and the report key. The key permits sending usage figures and nothing else. Only local loopback exporters may use HTTP.
- Backups contain the gateway key, report key and TLS private key. Store them privately, outside the repository.
- Credentials are stored on the target device in restricted files outside the web root and the repository. Only root and the receiver group should read the server private key and report key on the device. They are never sent to the browser or written to logs.
- Administration is available over SSH only. There is no web administration interface.
- Collectors transfer usage metadata only. Prompts, responses, source code, raw session files and provider credentials are never transferred.
- Services and the browser run without root privileges, and the browser sandbox stays enabled.
- The full Git history is treated as public. Use fictional examples such as `operator@dashboard.example.invalid` and `192.0.2.10`.

If a secret is committed, stop publishing, notify the owner privately, revoke or rotate the secret, and agree remediation before any history is rewritten.
