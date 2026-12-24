#!/usr/bin/env python3
"""Connect this computer to the dashboard, so that its usage is counted.

Usage: python3 connect_pc.py HOST --ca issuer.pem [--only codex|claude]
Disconnect with python3 connect_pc.py HOST --remove --ca issuer.pem.
Run once in each operating system where the tools run. Keep the public issuer
in a stable, private directory. Never copy the server private key to a PC.
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import re
import ssl
import tempfile
import http.client
import sys
import tomllib
from pathlib import Path

PORT = 4318
HEADER = "X-Report-Key"
CLAUDE_NAMES = (
    "CLAUDE_CODE_ENABLE_TELEMETRY",
    "OTEL_METRICS_EXPORTER",
    "OTEL_EXPORTER_OTLP_METRICS_PROTOCOL",
    "OTEL_EXPORTER_OTLP_METRICS_ENDPOINT",
    "OTEL_EXPORTER_OTLP_METRICS_HEADERS",
    "OTEL_METRICS_INCLUDE_ACCOUNT_UUID",
)


RESTART = {
    "Claude Code": "Start a new session.",
    "Codex": "Quit it fully and open it again.",
}


class ConnectError(Exception):
    """The connection cannot be made. The message holds no key."""


def _reason(error: Exception) -> str:
    return str(error) if isinstance(error, ConnectError) else type(error).__name__


def claude_settings(text: str, url: str, key: str | None, ca: str | None = None) -> str:
    """Return Claude Code's settings with reporting set, or removed without a key."""
    data = json.loads(text) if text.strip() else {}
    if not isinstance(data, dict) or not isinstance(data.get("env", {}), dict):
        raise ConnectError("the Claude Code settings file has an unexpected layout")
    env = data.setdefault("env", {})
    ours = HEADER in str(env.get("OTEL_EXPORTER_OTLP_METRICS_HEADERS", ""))
    if not ours and not key:
        return text
    if not ours and any(env.get(name) for name in CLAUDE_NAMES[1:5]):
        raise ConnectError("Claude Code already sends metrics elsewhere; edit its settings by hand")
    extra = env.get("NODE_EXTRA_CA_CERTS")
    if key and extra and extra != ca:
        raise ConnectError("Claude Code already uses another CA file, configure it manually")
    if key and ca:
        env["NODE_EXTRA_CA_CERTS"] = ca
    elif not key and ca and extra == ca:
        env.pop("NODE_EXTRA_CA_CERTS")
    shared = any(name.startswith("OTEL_") and name not in CLAUDE_NAMES for name in env)
    for name in CLAUDE_NAMES:
        if name != CLAUDE_NAMES[0] or not shared:  # Other exports still need the switch.
            env.pop(name, None)
    if key:
        values = ("1", "otlp", "http/json", url, f"{HEADER}={key}", "false")
        env.update(zip(CLAUDE_NAMES, values, strict=True))
    if not env:
        del data["env"]
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def codex_settings(text: str, url: str, key: str | None, ca: str | None = None) -> str:
    """Return Codex's settings with [otel] metrics_exporter set or removed."""
    old = tomllib.loads(text)
    exporter = old.get("otel", {}).get("metrics_exporter")
    ours = HEADER in json.dumps(exporter, default=str)
    if not ours and not key:
        return text
    if not ours and exporter not in (None, "none"):
        raise ConnectError("Codex already sends metrics elsewhere; edit its settings by hand")
    others = {k: v for k, v in old.get("otel", {}).items() if k != "metrics_exporter"}
    if others:
        raise ConnectError("the Codex settings already use [otel]; edit them by hand")
    newline = "\r\n" if "\r\n" in text else "\n"
    # Only a table with this one key on one line is replaced.
    result = re.sub(
        r"(?:\r?\n)?^\[otel\][ \t]*\r?\n(?:metrics_exporter[^\r\n]*(?:\r?\n|\Z))?",
        "",
        text,
        flags=re.M,
    )
    if key:
        trust = f', tls = {{ "ca-certificate" = {json.dumps(ca)} }}' if ca else ""
        exporter = (
            f"metrics_exporter = {{ otlp-http = {{ endpoint = {json.dumps(url)}, "
            f'protocol = "json"{trust}, headers = {{ {json.dumps(HEADER)} = {json.dumps(key)} }} }} }}'
        )
        if result and not result.endswith("\n"):
            result += newline
        result += newline.join(["", "[otel]", exporter, ""])
    old.pop("otel", None)
    new = tomllib.loads(result)
    if bool(new.pop("otel", None)) != bool(key) or new != old:
        raise ConnectError("the Codex settings cannot be edited safely; edit them by hand")
    return result


def update(path: Path, change, url: str, key: str | None, ca=None) -> None:
    path = path.resolve()  # Keep a link to a file that is managed elsewhere.
    if not key and not path.exists():
        return
    before = path.read_bytes().decode() if path.exists() else ""
    after = change(before, url, key, ca)
    if after == before:
        return
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.exists() and HEADER not in before:  # The copy never holds a key.
        backup = path.with_name(path.name + ".bak-dashboard")
        if not backup.exists():
            fd = os.open(backup, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            with os.fdopen(fd, "wb") as out:
                out.write(before.encode())
    descriptor, temporary = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(after.encode())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def check(host: str, key: str, ca: str) -> None:
    """Pin trust to the supplied issuer. Never follow redirects or use a proxy."""
    try:
        context = ssl.create_default_context(cafile=ca)
    except OSError:
        raise ConnectError("cannot load the public issuer PEM") from None
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    conn = http.client.HTTPSConnection(host, PORT, context=context, timeout=10)
    try:
        conn.request("POST", "/v1/metrics", b"{}", {"Content-Type": "application/json", HEADER: key})
        response = conn.getresponse()
        if response.status == 403:
            raise ConnectError("the dashboard refused the key")
        if response.status != 200:
            raise ConnectError(f"the dashboard answered with status {response.status}")
    except ssl.SSLError:
        raise ConnectError("TLS verification failed, check the issuer, host name and clock") from None
    except (OSError, http.client.HTTPException):
        raise ConnectError("the dashboard cannot be reached at that name") from None
    finally:
        conn.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Report this computer's usage to the dashboard.")
    parser.add_argument("dashboard", help="name or address of the dashboard device")
    parser.add_argument("--remove", action="store_true", help="stop reporting")
    parser.add_argument("--ca", type=Path, required=True, help="trusted public issuer PEM")
    parser.add_argument("--only", choices=("codex", "claude"))
    args = parser.parse_args(argv)
    ca = str(args.ca.resolve())
    if not re.fullmatch(r"[A-Za-z0-9.-]+", args.dashboard):
        parser.error("the dashboard must be a host name or an IPv4 address")
    url = f"https://{args.dashboard}:{PORT}/v1/metrics"
    home = Path.home()
    try:
        key = None
        if not args.remove:
            key = (
                getpass.getpass("Key (hidden): ") if sys.stdin.isatty() else sys.stdin.readline()
            ).strip()
            if not re.fullmatch(r"[A-Za-z0-9_-]{32,256}", key):
                raise ConnectError("that is not a key from the dashboard")
            check(args.dashboard, key, ca)
            print("The dashboard accepted the key.")
        done = "set" if key else "removed"
    except (ConnectError, OSError, ValueError) as error:
        print(f"Stopped: {_reason(error)}", file=sys.stderr)
        return 1
    failed = False
    jobs = []
    if args.only != "codex":
        jobs.append(("Claude Code", home / ".claude" / "settings.json", claude_settings))
    if args.only != "claude":
        jobs.append(("Codex", home / ".codex" / "config.toml", codex_settings))
    for name, path, change in jobs:
        try:
            update(path, change, url, key, ca)
        except (ConnectError, OSError, ValueError) as error:
            print(f"{name}: not changed: {_reason(error)}", file=sys.stderr)
            failed = True
            continue
        print(f"{name}: {done}. {RESTART[name]}")
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
