"""The long-running collector, its single-instance lock and the status report."""

from __future__ import annotations

import fcntl
import ipaddress
import logging
import os
import ssl
import threading
import time
from collections.abc import Callable
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from . import claude_limits
from .claude import ClaudeCollector, Receiver
from .codex import CodexCollector
from .codex_metrics import CodexMetrics
from .config import Config, ConfigError, read_key
from .limits import read_rate_limits, records_from, resolve_binary
from .state import DATABASE, State
from .transfer import Transfer, next_delay

SCAN_SECONDS = 30
TICK_SECONDS = 10

_log = logging.getLogger(__name__)


def now_ms() -> int:
    return time.time_ns() // 1_000_000


class AlreadyRunning(RuntimeError):
    pass


@contextmanager
def instance_lock(directory: str):
    os.makedirs(directory, mode=0o700, exist_ok=True)
    descriptor = os.open(os.path.join(directory, "lock"), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise AlreadyRunning from None
        yield
    finally:
        os.close(descriptor)


class Service:
    def __init__(self, config: Config, clock_ms: Callable[[], int] = now_ms) -> None:
        self.config = config
        self.clock_ms = clock_ms
        self.state = State(config.state_directory)
        self.codex = self.claude = None
        if config.codex_enabled:
            self.codex = CodexCollector(
                self.state, config.sessions_dir, config.backfill_days, clock_ms
            )
        if config.claude_enabled:
            self.claude = ClaudeCollector(self.state, clock_ms, config.plan)
        self.transfer = Transfer(
            self.state,
            config.ssh_target,
            config.identity_file,
            config.timeout,
            clock_ms,
            local_config=config.local_config,
        )

    def read_limits(self) -> bool:
        binary = resolve_binary(self.config.codex_binary)
        result = None if binary is None else read_rate_limits(binary)
        now = self.clock_ms()
        if result is not None:
            self.state.enqueue("codex", records_from(result, now))
        self.state.set("last_limits", {"at_ms": now, "ok": result is not None})
        return result is not None

    def read_claude_limits(self) -> bool:
        report = claude_limits.read_usage_report(self.config.claude_binary)
        now = self.clock_ms()
        records = claude_limits.records_from(report, now, self.config.plan) if report else []
        self.state.enqueue("claude", records)
        self.state.set("last_claude_limits", {"at_ms": now, "ok": bool(records)})
        return bool(records)

    def once(self) -> bool:
        if self.codex:
            self.codex.scan()
            self.read_limits()
        if self.claude:
            self.claude.pick_up_statusline()
            if self.config.claude_binary:
                self.read_claude_limits()
        return self.transfer.drain()

    def _claude_tick(self) -> None:
        if self.receiver_up:
            self.claude.tick()
        self.claude.pick_up_statusline()

    def run(self, stop: threading.Event) -> None:
        def every(seconds: int, action: Callable[[], object]) -> None:
            while not stop.is_set():
                try:
                    action()
                except Exception as error:  # Log the type only, never the message.
                    _log.warning("collection failed: %s", type(error).__name__)
                stop.wait(seconds)

        workers = []
        receiver = None
        self.receiver_up = False
        self.state.set("receiver", "disabled")
        if self.claude:
            try:
                key = None
                tls = None
                if not ipaddress.ip_address(self.config.listen_host).is_loopback:
                    key = read_key(self.config.key_file)
                    folder = Path(self.config.key_file).parent
                    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
                    tls.minimum_version = ssl.TLSVersion.TLSv1_2
                    tls.load_cert_chain(folder / "server.pem", folder / "server.key", password="")
                receiver = Receiver(
                    self.config.listen_host,
                    self.config.listen_port,
                    self.claude,
                    key,
                    CodexMetrics(self.state, self.clock_ms) if self.codex else None,
                    tls=tls,
                )
            except (OSError, ConfigError):
                _log.error("the receiver could not listen")
                self.state.set("receiver", "failed")
            else:
                self.receiver_up = True
                self.claude.start_coverage()
                self.state.set("receiver", "listening")
                workers.append(threading.Thread(target=receiver.serve_forever, daemon=True))
            workers.append(
                threading.Thread(target=every, args=(TICK_SECONDS, self._claude_tick), daemon=True)
            )
        if self.claude and self.config.claude_binary:
            workers.append(
                threading.Thread(
                    target=every,
                    args=(self.config.claude_limits_interval_seconds, self.read_claude_limits),
                    daemon=True,
                )
            )
        if self.codex:
            for seconds, action in (
                (SCAN_SECONDS, self.codex.scan),
                (self.config.limits_interval_seconds, self.read_limits),
            ):
                workers.append(
                    threading.Thread(target=every, args=(seconds, action), daemon=True)
                )
        for worker in workers:
            worker.start()
        failures = 0
        try:
            stop.wait(2)
            while not stop.is_set():
                try:
                    failures = 0 if self.transfer.drain() else failures + 1
                except Exception as error:
                    _log.warning("transfer failed: %s", type(error).__name__)
                    failures += 1
                stop.wait(next_delay(self.config.interval_seconds, failures))
        finally:
            stop.set()
            if receiver:
                if self.receiver_up:
                    receiver.shutdown()
                receiver.server_close()
                self.state.set("receiver", "stopped")


def _when(value: object) -> str:
    if type(value) is not int:
        return "never"
    return datetime.fromtimestamp(value / 1000, UTC).strftime("%Y-%m-%d %H:%M:%SZ")


def status(config: Config) -> str:
    """Return a report with times, states and counts only."""
    if not os.path.exists(os.path.join(config.state_directory, DATABASE)):
        return "no state yet"
    try:
        with instance_lock(config.state_directory):
            running = False
    except AlreadyRunning:
        running = True
    state = State(config.state_directory)
    try:
        lines = [f"service: {'running' if running else 'not running'}"]
        for label, key in (
            ("last scan", "last_scan"),
            ("last Codex limits read", "last_limits"),
            ("last Claude limits read", "last_claude_limits"),
        ):
            entry = state.get(key)
            text = "never"
            if entry:
                text = f"{_when(entry['at_ms'])} ({'ok' if entry['ok'] else 'failed'})"
            lines.append(f"{label}: {text}")
        receiver = state.get("receiver", "stopped") if running else "stopped"
        lines += [
            f"receiver: {receiver}",
            f"queue length: {state.queue_length()}",
            f"last acknowledgement: {_when(state.get('last_ack_ms'))}",
            f"rejected batches: {state.get('rejected', 0)}",
            f"inconsistent records: {state.get('inconsistent', 0)}",
        ]
        return "\n".join(lines)
    finally:
        state.close()
