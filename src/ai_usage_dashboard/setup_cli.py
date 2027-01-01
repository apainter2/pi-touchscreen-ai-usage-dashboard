"""Administer the dashboard on the device: a menu with matching subcommands.

Run as "sudo ai-usage-dashboard-setup". The gateway key is read only with a
hidden prompt and is never printed. The report key, which other computers need,
is shown by the "computers" command only.
"""

from __future__ import annotations

import argparse
import ipaddress
import getpass
import grp
import json
import os
import pwd
import re
import secrets
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import tomllib
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path
from urllib.parse import urlencode

from . import __version__, gateway, storage
from .config import CURRENCIES, Config, ConfigError, is_lan_http, parse_config

CONFIG_PATH = "/etc/ai-usage-dashboard/dashboard.toml"
SERVICE_ACCOUNT = "dashboard"
REPORT_GROUP = "dashboard-receiver"
CONFIG_GROUP = "dashboard-config"  # Every service that reads the configuration.
SERVICE = "ai-usage-dashboard.service"
RECEIVER = "ai-usage-receiver.service"
CONNECT_SCRIPT = "/opt/ai-usage-dashboard/current/scripts/connect_pc.py"
PROVIDERS = ("codex", "claude")
FIELDS = ("credits", "saved_resets")
RESTART_NOTE = f"The change takes effect after {SERVICE} restarts."
LAN_HTTP_WARNING = (
    "This address is not encrypted. Anyone able to watch this network can read the gateway key."
)

MENU = """
1  Service status
2  LiteLLM base URL
3  Reporting scope
4  Enter or replace the gateway key
5  Remove the gateway key
6  Test the gateway
7  Manual credits and saved resets
8  Device label
9  Display settings
10 Diagnostics
11 Currency
12 Connect other computers
0  Exit"""


class SetupError(Exception):
    """A request that cannot be carried out. The message holds no secret."""


def edit_toml(text: str, section: str, changes: dict[str, str | bool]) -> str:
    """Set string or boolean values in one table, keeping comments and other lines."""
    lines = text.splitlines(keepends=True)
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n"
    header = re.compile(r"\s*\[\s*([^\[\]]+?)\s*\]\s*(#.*)?$")
    start = None
    end = len(lines)
    for index, line in enumerate(lines):
        match = header.match(line.rstrip("\r\n"))
        if match:
            if start is not None:
                end = index
                break
            if match[1] == section:
                start = index + 1
    if start is None:
        lines.append(f"\n[{section}]\n")
        start = end = len(lines)
    for key, value in changes.items():
        encoded = json.dumps(value, ensure_ascii=False)
        pattern = re.compile(
            rf"""(\s*{key}\s*=\s*)("(?:[^"\\]|\\.)*"|'[^']*'|[^#\r\n]*?)(\s*(?:#.*)?)(\r?\n)?$"""
        )
        for index in range(start, end):
            match = pattern.match(lines[index])
            if match:
                lines[index] = match[1] + encoded + match[3] + (match[4] or "")
                break
        else:
            lines.insert(start, f"{key} = {encoded}\n")
            end += 1
    return "".join(lines)


def _default_chown(path: int | str, uid: int, gid: int) -> None:
    if os.geteuid() == 0:
        os.chown(path, uid, gid)


def _systemctl(argv: list[str]) -> tuple[int, str]:
    done = subprocess.run(argv, capture_output=True, text=True, timeout=60, check=False)
    return done.returncode, done.stdout.strip()


class Setup:
    def __init__(
        self,
        config_path: str = CONFIG_PATH,
        key_path: str | None = None,
        service_account: str = SERVICE_ACCOUNT,
        *,
        ask: Callable[[str], str] = input,
        ask_secret: Callable[[str], str] = getpass.getpass,
        say: Callable[[str], None] = print,
        chown: Callable[[object, int, int], None] = _default_chown,
        run: Callable[[list[str]], tuple[int, str]] = _systemctl,
        transport: gateway.Transport = gateway.http_transport,
        clock_ms: Callable[[], int] = lambda: time.time_ns() // 1_000_000,
    ) -> None:
        self.config_path = Path(config_path)
        self._key_path = key_path
        self.service_account = service_account
        self.ask = ask
        self.ask_secret = ask_secret
        self.say = say
        self.chown = chown
        self.run = run
        self.transport = transport
        self.clock_ms = clock_ms

    # Files

    def config(self) -> Config:
        return parse_config(tomllib.loads(self.config_path.read_text(encoding="utf-8")))

    def key_path(self) -> Path:
        return Path(self._key_path or self.config().litellm.credential_file)

    def _account(self) -> tuple[int, int]:
        try:
            uid = pwd.getpwnam(self.service_account).pw_uid
        except KeyError:
            uid = -1
        try:
            gid = grp.getgrnam(self.service_account).gr_gid
        except KeyError:
            gid = -1
        if os.geteuid() == 0 and (uid < 0 or gid < 0):
            raise SetupError("the service account does not exist")
        return uid, gid

    def _config_group(self) -> int:
        try:
            return grp.getgrnam(CONFIG_GROUP).gr_gid
        except KeyError:
            if os.geteuid() == 0:
                raise SetupError("the configuration group does not exist") from None
            return -1

    def _replace(self, path: Path, data: bytes, mode: int, uid: int, gid: int) -> None:
        descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=".setup-")
        try:
            with os.fdopen(descriptor, "wb") as handle:
                os.fchmod(handle.fileno(), mode)
                self.chown(handle.fileno(), uid, gid)
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)

    def change(self, section: str, changes: dict[str, str | bool]) -> None:
        """Edit the configuration, validating the whole result before replacing."""
        text = self.config_path.read_text(encoding="utf-8")
        expected = tomllib.loads(text)
        expected.setdefault(section, {}).update(changes)
        updated = edit_toml(text, section, changes)
        try:
            data = tomllib.loads(updated)
        except tomllib.TOMLDecodeError:
            data = None
        if data != expected:
            raise SetupError("this file layout cannot be edited safely; edit it by hand")
        parse_config(data)
        self._replace(self.config_path, updated.encode(), 0o640, 0, self._config_group())

    def database(self) -> sqlite3.Connection:
        path = self.config().storage.database
        # A database created by root would be unusable by the service.
        if not os.path.exists(path):
            raise SetupError("no database yet; start the dashboard service first")
        return storage.connect(path)

    # Actions

    def status(self) -> None:
        self.say(f"version: {__version__}")
        code, state = self.run(["systemctl", "is-active", SERVICE])
        self.say(f"{SERVICE}: {state if code == 0 or state else 'unknown'}")
        code, state = self.run(["systemctl", "is-active", RECEIVER])
        self.say(f"{RECEIVER}: {state if code == 0 or state else 'unknown'}")
        self.collectors()

    def collectors(self) -> None:
        """Show how long ago each provider was last observed, and nothing else."""
        try:
            conn = self.database()
        except SetupError:
            self.say("collectors: no data yet")
            return
        try:
            for provider in PROVIDERS:
                last = conn.execute(
                    "SELECT MAX(last_heartbeat_ms) FROM coverage WHERE provider = ?", (provider,)
                ).fetchone()[0]
                age = "never observed"
                if last is not None:
                    age = f"observed {max(0, self.clock_ms() - last) // 60000} minutes ago"
                self.say(f"collector {provider}: {age}")
        finally:
            conn.close()

    def show_endpoints(self) -> None:
        base = self.config().litellm.base_url.rstrip("/")
        if not base:
            self.say("LiteLLM is disabled.")
            return
        self.say(f"Readiness endpoint: {base}/health/readiness")
        self.say(f"Spend endpoint: {base}/spend/logs/v2")

    def set_url(self, url: str, allow_lan_http: bool = False) -> None:
        url = url.strip()
        if url and not self.config().litellm.scope_id:
            raise SetupError("set the reporting scope before the base URL")
        if is_lan_http(url) and not allow_lan_http:
            raise SetupError("plain HTTP to a local address must be allowed explicitly")
        changes: dict[str, str | bool] = {"base_url": url}
        allowed = is_lan_http(url)
        if allowed != self.config().litellm.allow_lan_http:
            changes["allow_lan_http"] = allowed
        self.change("litellm", changes)
        self.show_endpoints()

    def set_scope(self, scope_type: str, scope_id: str) -> None:
        self.say("The scope is the identity being measured, not the credential that reads it.")
        self.change("litellm", {"scope_type": scope_type, "scope_id": scope_id.strip()})
        self.say("Reporting scope saved.")

    def set_key(self) -> None:
        value = self.ask_secret("Gateway key (hidden): ").strip()
        if not 0 < len(value) <= 4096 or not all(32 < ord(char) < 127 for char in value):
            raise SetupError("the key must be printable ASCII without spaces")
        uid, gid = self._account()
        self._replace(self.key_path(), value.encode() + b"\n", 0o600, uid, gid)
        self.say("Key saved. It is used from the next spend check.")

    def remove_key(self) -> None:
        self.key_path().unlink(missing_ok=True)
        self.say("Key removed from this device. This does not revoke it at the gateway.")

    def test(self) -> None:
        config = self.config()
        litellm = config.litellm
        if not litellm.base_url:
            self.say("readiness: disabled")
            self.say("read access: disabled")
            return
        poller = gateway.GatewayPoller(litellm, config.storage.database, transport=self.transport)
        self.say(f"readiness: {poller.check_readiness()}")
        key = gateway._read_credential(str(self.key_path()))
        if key is None:
            self.say("read access: key_missing")
            return
        now = self.clock_ms()
        query = {
            "start_date": gateway._sql_time(now - 3_600_000),
            "end_date": gateway._sql_time(now),
            "page": 1,
            "page_size": 1,
            "api_key" if litellm.scope_type == "key" else "user_id": litellm.scope_id,
        }
        failure, payload = poller._fetch(
            f"{litellm.base_url.rstrip('/')}/spend/logs/v2?{urlencode(query)}",
            {"Authorization": f"Bearer {key}"},
            [0],
        )
        if failure is None and not (
            isinstance(payload, dict) and isinstance(payload.get("data"), list)
        ):
            failure = gateway.INCOMPLETE
        self.say(f"read access: {failure or 'ok'}")

    def manual(self, action: str, provider: str, field: str, value: str = "") -> None:
        if provider not in PROVIDERS or field not in FIELDS:
            raise SetupError("unknown provider or field")
        value = value.strip()
        if action == "set" and not (0 < len(value) <= 32 and value.isprintable()):
            raise SetupError("the value must be 1 to 32 printable characters")
        conn = self.database()
        try:
            if action == "set":
                storage.set_manual_value(conn, provider, field, value, self.clock_ms())
            else:
                storage.clear_manual_value(conn, provider, field)
        finally:
            conn.close()
        self.say("Saved. The page shows it at its next refresh.")

    def set_label(self, label: str) -> None:
        label = label.strip()
        if not 0 < len(label) <= 64 or not label.isprintable():
            raise SetupError("the label must be 1 to 64 printable characters")
        self.change("server", {"device_label": label})
        self.say("Device label saved.")

    def set_currency(self, code: str) -> None:
        self.change("currency", {"code": code.strip().upper()})
        self.say("Currency saved. Costs stay stored in USD and are converted for display.")

    def _issue_certificate(self, name: str, gid: int) -> None:
        """Sign one server certificate. Never retain the signing key."""
        try:
            san = f"IP:{ipaddress.IPv4Address(name)}"
        except ValueError:
            if len(name) > 253 or not all(
                re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?", part)
                for part in name.split(".")
            ):
                raise SetupError("use one DNS name or IPv4 address") from None
            san = f"DNS:{name}"
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)

            def openssl(*args):
                subprocess.run(
                    ["openssl", *args], cwd=folder, check=True, timeout=30,
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                )

            pair = ["-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes"]
            openssl("req", "-x509", *pair, "-days", "1100", "-subj", "/CN=Telemetry issuer",
                    "-keyout", "issuer.key", "-out", "issuer.pem", "-addext",
                    "basicConstraints=critical,CA:TRUE,pathlen:0", "-addext",
                    "keyUsage=critical,keyCertSign,cRLSign")
            openssl("req", "-new", *pair, "-subj", "/CN=Telemetry receiver",
                    "-keyout", "server.key", "-out", "request")
            (folder / "extensions").write_text(
                "basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\n"
                f"extendedKeyUsage=serverAuth\nsubjectAltName={san}\n"
            )
            openssl("x509", "-req", "-in", "request", "-CA", "issuer.pem", "-CAkey",
                    "issuer.key", "-CAcreateserial", "-days", "1095", "-extfile",
                    "extensions", "-out", "server.pem")
            openssl("verify", "-CAfile", "issuer.pem", "server.pem")
            for filename in ("server.key", "server.pem", "issuer.pem"):
                mode = 0o640 if filename == "server.key" else 0o644
                self._replace(self.config_path.with_name(filename),
                              (folder / filename).read_bytes(), mode, 0, gid)

    def computers(self, new_key=False, off=False, tls_name=None) -> None:
        """Let other computers report usage with a key, and show how to connect one."""
        path = self.config_path.with_name("collector.toml")
        key_path = self.config_path.with_name("report-key")
        text = path.read_text(encoding="utf-8")
        if off:
            changes = {"listen_host": "127.0.0.1"}
        else:
            changes = {"listen_host": "0.0.0.0", "key_file": str(key_path)}
        expected = tomllib.loads(text)
        expected.setdefault("claude", {}).update(changes)
        updated = edit_toml(text, "claude", changes)
        if tomllib.loads(updated) != expected:
            raise SetupError("this file layout cannot be edited safely; edit it by hand")
        group = self._config_group()
        if not off:
            try:
                gid = grp.getgrnam(REPORT_GROUP).gr_gid
            except KeyError:
                raise SetupError("install the receiver account first") from None
            files = [path.with_name(n) for n in ("issuer.pem", "server.pem", "server.key")]
            if tls_name is not None or not any(f.exists() for f in files):
                self._issue_certificate(tls_name if tls_name is not None else socket.gethostname(), gid)
                new_key = True  # Retire any key sent by an earlier HTTP installation.
            elif not all(f.is_file() for f in files):
                raise SetupError("incomplete certificate set, use computers --tls-name HOST")
        if not off and (new_key or not key_path.exists()):
            key = secrets.token_urlsafe(32).encode() + b"\n"
            self._replace(key_path, key, 0o640, 0, gid)
        if updated != text:
            self._replace(path, updated.encode(), 0o640, 0, group)
        # Always restart: an earlier restart may have failed after the files changed.
        code, _ = self.run(["systemctl", "restart", RECEIVER])
        if code:
            raise SetupError(f"{RECEIVER} did not restart, so the old key may still work; try again")
        if off:
            key_path.unlink(missing_ok=True)
            self.say("Other computers can no longer report usage.")
            return
        login = f"{os.environ.get('SUDO_USER', 'USER')}@{socket.gethostname()}"
        self.say("On the computer to connect, copy the public issuer and script over SSH:")
        self.say(f"  scp {login}:{CONNECT_SCRIPT} connect_pc.py")
        self.say(f"  scp {login}:{path.with_name('issuer.pem')} issuer.pem")
        self.say("  python3 connect_pc.py HOST --ca issuer.pem  # use the certificate name")
        self.say(f"It asks for this key: {key_path.read_text(encoding='ascii').strip()}")
        self.say("Anyone with the key can send usage figures. It gives no other access.")
        if new_key:
            self.say("The old key no longer works. Connect every computer again.")

    def display(self, changes: dict[str, object], reset: bool = False) -> None:
        defaults = self.config().display
        conn = self.database()
        try:
            if reset:
                storage.clear_display_settings(conn)
            elif changes:
                storage.set_display_settings(conn, changes, defaults, self.clock_ms())
            policy = asdict(storage.get_display_settings(conn, defaults))
        finally:
            conn.close()
        for name, value in policy.items():
            self.say(f"{name}: {value}")
        if reset or changes:
            self.say("Saved. The panel applies it within a few seconds.")

    def diagnostics(self) -> None:
        """Print states and counts. No key, scope ID, URL or address."""
        try:
            config = self.config()
        except (ConfigError, tomllib.TOMLDecodeError, UnicodeDecodeError, OSError):
            self.say("configuration: invalid or unreadable")
            return
        litellm = config.litellm
        self.say("configuration: valid")
        self.say(f"LiteLLM base URL: {'set' if litellm.base_url else 'not set'}")
        self.say(f"scope type: {litellm.scope_type}")
        self.say(f"scope ID: {'set' if litellm.scope_id else 'not set'}")
        try:
            mode = self.key_path().stat().st_mode
            self.say(f"key file: {'mode too open' if mode & 0o077 else 'present'}")
        except FileNotFoundError:
            self.say("key file: absent")
        except OSError:
            self.say("key file: unreadable")
        self.status()
        try:
            conn = self.database()
        except SetupError:
            self.say("database: absent")
            return
        try:
            for table in ("usage_event", "quota_observation", "gateway_request", "coverage"):
                count = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                self.say(f"rows in {table}: {count}")
        finally:
            conn.close()

    def restart(self) -> None:
        code, _ = self.run(["systemctl", "restart", SERVICE])
        self.say("Service restarted." if code == 0 else "Restart failed.")

    def offer_restart(self) -> None:
        self.say(RESTART_NOTE)
        if self.ask(f"Restart {SERVICE} now? [y/N] ").strip().lower() in ("y", "yes"):
            self.restart()

    # Menu

    def _display_menu(self) -> None:
        self.display({})
        if self.ask("Reset to defaults? [y/N] ").strip().lower() in ("y", "yes"):
            self.display({}, reset=True)
            return
        changes: dict[str, object] = {}
        answer = self.ask("Always on? [y/n, blank keeps] ").strip().lower()
        if answer in ("y", "n"):
            changes["always_on"] = answer == "y"
        for name in ("dim_after_minutes", "off_after_minutes", "normal_percent", "dim_percent"):
            answer = self.ask(f"{name} [blank keeps] ").strip()
            if answer:
                if not answer.isdecimal():
                    raise SetupError(f"{name} must be a whole number")
                changes[name] = int(answer)
        if changes:
            self.display(changes)

    def _choose(self, choice: str) -> None:
        if choice == "1":
            self.status()
        elif choice == "2":
            self.show_endpoints()
            url = self.ask("New base URL [blank keeps, - disables] ").strip()
            if url:
                allowed = False
                if is_lan_http(url):
                    self.say(LAN_HTTP_WARNING)
                    allowed = self.ask("Allow it? [y/N] ").strip().lower() in ("y", "yes")
                self.set_url("" if url == "-" else url, allowed)
                self.offer_restart()
        elif choice == "3":
            self.say("The scope is the identity being measured, not the reading credential.")
            scope_type = self.ask("Scope type [key/user, blank cancels] ").strip()
            if scope_type:
                scope_id = self.ask("Identity to measure: ")
                self.set_scope(scope_type, scope_id)
                self.offer_restart()
        elif choice == "4":
            self.set_key()
        elif choice == "5":
            if self.ask("Remove the key? [y/N] ").strip().lower() in ("y", "yes"):
                self.remove_key()
        elif choice == "6":
            self.test()
        elif choice == "7":
            action = self.ask("set or clear [blank cancels] ").strip()
            if action in ("set", "clear"):
                provider = self.ask("Provider [codex/claude] ").strip()
                field = self.ask("Field [credits/saved_resets] ").strip()
                value = self.ask("Value: ") if action == "set" else ""
                self.manual(action, provider, field, value)
        elif choice == "8":
            label = self.ask("Device label [blank cancels] ").strip()
            if label:
                self.set_label(label)
                self.offer_restart()
        elif choice == "9":
            self._display_menu()
        elif choice == "10":
            self.diagnostics()
        elif choice == "11":
            code = self.ask(f"Currency [{'/'.join(CURRENCIES)}, blank cancels] ").strip()
            if code:
                self.set_currency(code)
                self.offer_restart()
        elif choice == "12":
            answer = self.ask("show, new or off [blank cancels] ").strip()
            if answer in ("show", "new", "off"):
                self.computers(new_key=answer == "new", off=answer == "off")
        else:
            self.say("Unknown choice.")

    def guard(self, action: Callable[[], None]) -> bool:
        """Run one action and report a failure without repeating any value."""
        try:
            action()
            return True
        except (SetupError, ConfigError) as error:
            self.say(f"Not changed: {error}")
        except PermissionError:
            self.say("Permission denied. Run with sudo.")
        except (OSError, sqlite3.Error, ValueError, TypeError, subprocess.SubprocessError) as error:
            self.say(f"Failed: {type(error).__name__}")
        return False

    def menu(self) -> int:
        while True:
            self.say(MENU)
            try:
                choice = self.ask("Choice: ").strip()
                if choice == "0":
                    return 0
                self.guard(lambda: self._choose(choice))
            except (EOFError, KeyboardInterrupt):
                return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ai-usage-dashboard-setup")
    parser.add_argument("--config", default=CONFIG_PATH)
    parser.add_argument("--key-file")
    parser.add_argument("--service-account", default=SERVICE_ACCOUNT)
    parser.add_argument("--restart", action="store_true", help="restart after the change")
    commands = parser.add_subparsers(dest="command")
    for name in ("status", "endpoints", "set-key", "remove-key", "test", "diagnostics"):
        commands.add_parser(name)
    url = commands.add_parser("set-url")
    url.add_argument("url")
    url.add_argument("--allow-lan-http", action="store_true", help="accept plain HTTP on the LAN")
    scope = commands.add_parser("set-scope")
    scope.add_argument("scope_type", choices=("key", "user"))
    scope.add_argument("scope_id")
    manual = commands.add_parser("manual")
    manual.add_argument("action", choices=("set", "clear"))
    manual.add_argument("provider", choices=PROVIDERS)
    manual.add_argument("field", choices=FIELDS)
    manual.add_argument("value", nargs="?", default="")
    commands.add_parser("label").add_argument("label")
    commands.add_parser("currency").add_argument("code", choices=CURRENCIES)
    computers = commands.add_parser("computers", help="connect computers that report usage")
    choice = computers.add_mutually_exclusive_group()
    choice.add_argument("--new-key", action="store_true", help="replace the key")
    choice.add_argument("--tls-name", help="replace certificate and key for this DNS name or IPv4")
    choice.add_argument("--off", action="store_true", help="accept no other computer")
    display = commands.add_parser("display")
    display.add_argument("--always-on", choices=("on", "off"))
    for name in ("--dim-after", "--off-after", "--normal-percent", "--dim-percent"):
        display.add_argument(name, type=int)
    display.add_argument("--reset", action="store_true")
    return parser


def main(argv: list[str] | None = None, **dependencies: object) -> int:
    args = _parser().parse_args(argv)
    os.umask(0o007)
    setup = Setup(args.config, args.key_file, args.service_account, **dependencies)
    if args.command is None:
        return setup.menu()
    restart_needed = args.command in ("set-url", "set-scope", "label", "currency")
    if args.command == "display":
        given = {
            "always_on": None if args.always_on is None else args.always_on == "on",
            "dim_after_minutes": args.dim_after,
            "off_after_minutes": args.off_after,
            "normal_percent": args.normal_percent,
            "dim_percent": args.dim_percent,
        }
        changes = {name: value for name, value in given.items() if value is not None}
        action = lambda: setup.display(changes, args.reset)  # noqa: E731
    else:
        action = {
            "status": setup.status,
            "endpoints": setup.show_endpoints,
            "set-key": setup.set_key,
            "remove-key": setup.remove_key,
            "test": setup.test,
            "diagnostics": setup.diagnostics,
            "set-url": lambda: setup.set_url(args.url, args.allow_lan_http),
            "set-scope": lambda: setup.set_scope(args.scope_type, args.scope_id),
            "manual": lambda: setup.manual(args.action, args.provider, args.field, args.value),
            "label": lambda: setup.set_label(args.label),
            "currency": lambda: setup.set_currency(args.code),
            "computers": lambda: setup.computers(args.new_key, args.off, args.tls_name),
        }[args.command]
    if not setup.guard(action):
        return 1
    if restart_needed:
        if args.restart:
            setup.restart()
        else:
            setup.say(f"{RESTART_NOTE} Run: systemctl restart {SERVICE}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
