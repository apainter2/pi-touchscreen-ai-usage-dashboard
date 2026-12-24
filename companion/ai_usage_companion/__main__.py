"""Command line entry point: run, once, status and statusline."""

from __future__ import annotations

import argparse
import logging
import os
import signal
import sqlite3
import sys
import threading

from . import config as configuration

STATUSLINE_DEADLINE = 0.8
MAX_STATUSLINE_BYTES = 65536


def _statusline(argv: list[str]) -> int:
    """Always exit 0 quickly and never print an error."""
    text = ""
    try:
        signal.signal(signal.SIGALRM, lambda *_: os._exit(0))
        signal.setitimer(signal.ITIMER_REAL, STATUSLINE_DEADLINE)
        os.umask(0o077)
        from .claude import statusline
        from .service import now_ms

        path = argv[argv.index("--config") + 1]
        settings = configuration.load(path)
        raw = sys.stdin.buffer.read(MAX_STATUSLINE_BYTES)
        text = statusline(raw, settings.state_directory, now_ms())
    except BaseException:
        pass
    try:
        sys.stdout.buffer.write(text.encode() + b"\n")
        sys.stdout.flush()
    except BaseException:
        pass
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["statusline"]:
        return _statusline(argv)
    parser = argparse.ArgumentParser(prog="ai_usage_companion")
    parser.add_argument("command", choices=("run", "once", "status", "statusline"))
    parser.add_argument("--config", required=True)
    args = parser.parse_args(argv)
    os.umask(0o077)
    from .service import AlreadyRunning, Service, instance_lock, status

    try:
        settings = configuration.load(args.config)
        if args.command == "status":
            print(status(settings))
            return 0
        logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
        with instance_lock(settings.state_directory):
            service = Service(settings)
            if args.command == "once":
                sent = service.once()
                print("sent" if sent else "transfer failed")
                return 0 if sent else 1
            stop = threading.Event()
            for number in (signal.SIGTERM, signal.SIGINT):
                signal.signal(number, lambda *_: stop.set())
            service.run(stop)
            return 0
    except configuration.ConfigError as error:
        print(f"configuration error: {error}", file=sys.stderr)
        return 2
    except AlreadyRunning:
        print("another instance is running", file=sys.stderr)
        return 1
    except (OSError, sqlite3.Error) as error:
        print(f"failed: {type(error).__name__}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
