"""Command line entry point: serve the dashboard, ingest one batch or run the display service."""

from __future__ import annotations

import argparse
import json
import logging
import os
import pwd
import signal
import socket
import sqlite3
import sys
import threading
import time
from dataclasses import asdict, replace
from pathlib import Path

from . import display, storage
from .config import Config, ConfigError, collector_times, load_config
from .control import ControlServer
from .currency import RateUpdater
from .gateway import GatewayPoller
from .ingest import IngestError, ingest_batch
from .peer import is_kiosk_peer
from .server import DashboardServer

PRUNE_SECONDS = 86_400

_log = logging.getLogger("ai_usage_dashboard")


def _now_ms() -> int:
    return time.time_ns() // 1_000_000


def _uid(account: str) -> int | None:
    try:
        return pwd.getpwnam(account).pw_uid
    except KeyError:
        return None


def sd_notify(message: str) -> None:
    address = os.environ.get("NOTIFY_SOCKET")
    if not address:
        return
    if address.startswith("@"):
        address = "\0" + address[1:]
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
            sock.sendto(message.encode(), address)
    except OSError:
        _log.warning("service manager notification failed")


def _watchdog_interval() -> float:
    try:
        return max(1.0, int(os.environ["WATCHDOG_USEC"]) / 2_000_000)
    except (KeyError, ValueError):
        return 30.0


def _prune(config: Config) -> None:
    try:
        conn = storage.connect(config.storage.database)
        try:
            storage.prune(conn, _now_ms(), config.storage.retention_days)
        finally:
            conn.close()
    except sqlite3.Error:
        _log.warning("pruning failed")


def serve(config: Config) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    stop = threading.Event()
    for number in (signal.SIGTERM, signal.SIGINT):
        signal.signal(number, lambda *_: stop.set())
    storage.connect(config.storage.database).close()

    def load_policy() -> dict:
        conn = storage.connect(config.storage.database)
        try:
            return asdict(storage.get_display_settings(conn, config.display))
        finally:
            conn.close()

    kiosk_uid = _uid(config.kiosk.account)
    display_uid = _uid(config.kiosk.display_account)
    if kiosk_uid is None:
        _log.warning("kiosk account not found: display changes are refused")
    if display_uid is None:
        _log.warning("display account not found: the display service is refused")
    poller = GatewayPoller(
        config.litellm, config.storage.database, config.collection.gap_after_seconds
    )
    control = ControlServer(config.server.control_socket, display_uid, load_policy)
    server = DashboardServer(
        config,
        poller,
        lambda client, local: is_kiosk_peer(client, local, kiosk_uid),
        display_state=control.state,
        display_changed=control.notify,
    )
    workers = [
        threading.Thread(target=server.serve_forever, daemon=True),
        threading.Thread(target=control.run, daemon=True),
        threading.Thread(target=poller.run, args=(stop,), daemon=True),
    ]
    if config.currency.code != "USD":
        rates = RateUpdater(config.currency.code, config.storage.database, _now_ms)
        workers.append(threading.Thread(target=rates.run, args=(stop,), daemon=True))
    for worker in workers:
        worker.start()
    sd_notify("READY=1")
    interval = _watchdog_interval()
    prune_due = 0.0
    failed = False
    while not stop.is_set():
        if not all(worker.is_alive() for worker in workers):
            _log.error("a worker stopped unexpectedly")
            failed = True
            break
        if time.monotonic() >= prune_due:
            _prune(config)
            prune_due = time.monotonic() + PRUNE_SECONDS
        sd_notify("WATCHDOG=1")
        stop.wait(interval)
    sd_notify("STOPPING=1")
    stop.set()
    poller.wake()
    control.stop()
    if workers[0].is_alive():
        server.shutdown()
    server.server_close()
    for worker in workers[1:]:
        worker.join(5)
    return int(failed)


def ingest(config: Config) -> int:
    conn = storage.connect(config.storage.database)
    try:
        ack = ingest_batch(
            conn, sys.stdin.buffer, _now_ms(), 1000 * config.collection.gap_after_seconds
        )
    finally:
        conn.close()
    print(json.dumps({"ok": True} | asdict(ack)), flush=True)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ai_usage_dashboard")
    parser.add_argument("command", choices=("serve", "ingest", "display"))
    parser.add_argument("--config", required=True)
    parser.add_argument(
        "--restore", action="store_true", help="display only: restore brightness and exit"
    )
    args = parser.parse_args(argv)
    if args.restore and args.command != "display":
        parser.error("--restore applies to the display command only")
    os.umask(0o007)  # The backend and ingest share the database through a group.
    try:
        config = load_config(args.config)
        if args.command == "display":
            if args.restore:
                return display.restore(config)
            return display.run(config, sd_notify, _watchdog_interval())
        if args.command == "ingest":
            return ingest(config)
        times = collector_times(Path(args.config).with_name("collector.toml"))
        return serve(replace(config, collector=times))
    except ConfigError as error:
        print(f"configuration error: {error}", file=sys.stderr)
        return 2
    except IngestError as error:
        print(f"batch rejected: {error}", file=sys.stderr)
        return 1
    except (OSError, sqlite3.Error, RuntimeError, TypeError) as error:
        print(f"failed: {type(error).__name__}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
