"""Read Codex allowances through "codex app-server".

Exactly two requests are sent: initialize and account/rateLimits/read. Nothing
that changes the account is ever called. Replies are never logged.
"""

from __future__ import annotations

import glob
import json
import os
import re
import selectors
import signal
import subprocess
import time

from . import __version__

TIMEOUT_SECONDS = 40.0
MAX_OUTPUT_BYTES = 4 * 1_048_576

_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,47}")


def resolve_binary(pattern: str) -> str | None:
    """Expand a glob to its newest match. A plain name is returned unchanged."""
    if not any(char in pattern for char in "*?["):
        return pattern
    matches = []
    for path in glob.glob(pattern):
        try:
            matches.append((os.path.getmtime(path), path))
        except OSError:
            continue
    return max(matches)[1] if matches else None


def _send(process: subprocess.Popen, message: dict) -> None:
    process.stdin.write(json.dumps(message).encode() + b"\n")
    process.stdin.flush()


def _exchange(process: subprocess.Popen, deadline: float) -> dict | None:
    _send(
        process,
        {
            "id": 1,
            "method": "initialize",
            "params": {
                "clientInfo": {
                    "name": "ai_usage_dashboard",
                    "title": None,
                    "version": __version__,
                },
                "capabilities": None,
            },
        },
    )
    buffer = b""
    total = 0
    waiting = 1
    with selectors.DefaultSelector() as selector:
        selector.register(process.stdout.fileno(), selectors.EVENT_READ)
        while (remaining := deadline - time.monotonic()) > 0:
            if not selector.select(remaining):
                break
            data = os.read(process.stdout.fileno(), 65536)
            total += len(data)
            if not data or total > MAX_OUTPUT_BYTES:
                break
            *lines, buffer = (buffer + data).split(b"\n")
            for line in lines:
                try:
                    message = json.loads(line)
                except (ValueError, RecursionError):
                    continue
                if (
                    not isinstance(message, dict)
                    or "method" in message
                    or message.get("id") != waiting
                ):
                    continue
                result = message.get("result")
                if not isinstance(result, dict):
                    return None
                if waiting == 2:
                    return result
                _send(process, {"method": "initialized", "params": {}})
                _send(process, {"id": 2, "method": "account/rateLimits/read"})
                waiting = 2
    return None


def read_rate_limits(binary: str, timeout: float = TIMEOUT_SECONDS) -> dict | None:
    """Return the result object, or None on any failure or timeout."""
    deadline = time.monotonic() + timeout
    try:
        process = subprocess.Popen(
            [binary, "app-server"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError:
        return None
    try:
        return _exchange(process, deadline)
    except OSError:
        return None
    finally:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except OSError:
            pass
        for pipe in (process.stdin, process.stdout):
            try:
                pipe.close()
            except OSError:
                pass
        try:
            process.wait(5)
        except subprocess.TimeoutExpired:
            pass


def _integer(value: object, low: int, high: int) -> int | None:
    return value if type(value) is int and low <= value <= high else None


def _balance(field: str, value: str, now_ms: int) -> dict:
    return {"type": "balance", "field": field, "observed_at_ms": now_ms, "value": value}


def records_from(result: dict, now_ms: int) -> list[dict]:
    """Build quota and balance records from the allowlisted fields only."""
    records: list[dict] = []
    by_id = result.get("rateLimitsByLimitId")
    entry = by_id.get("codex") if isinstance(by_id, dict) else None
    if not isinstance(entry, dict):
        entry = result.get("rateLimits")
    if isinstance(entry, dict):
        limit = entry.get("limitId")
        if not isinstance(limit, str) or not _NAME.fullmatch(limit):
            limit = "codex"
        plan = entry.get("planType")
        if not isinstance(plan, str) or not _NAME.fullmatch(plan):
            plan = None
        for name in ("primary", "secondary"):
            window = entry.get(name)
            if not isinstance(window, dict):
                continue
            used = window.get("usedPercent")
            if type(used) not in (int, float) or not used >= 0:
                continue
            minutes = _integer(window.get("windowDurationMins"), 1, 366 * 1440)
            resets = _integer(window.get("resetsAt"), 1, (now_ms + 399 * 86_400_000) // 1000)
            records.append(
                {
                    "type": "quota",
                    "limit_id": f"{limit}-{minutes}m" if minutes else f"{limit}-{name}",
                    "observed_at_ms": now_ms,
                    "percent_used": min(used, 100),
                    "window_seconds": minutes * 60 if minutes else None,
                    "resets_at_ms": resets * 1000 if resets else None,
                    "plan": plan,
                }
            )
        credits = entry.get("credits")
        if isinstance(credits, dict):
            text = "Unlimited" if credits.get("unlimited") is True else credits.get("balance")
            if isinstance(text, str) and 0 < len(text) <= 32 and text.isprintable():
                records.append(_balance("credits", text, now_ms))
    resets_left = result.get("rateLimitResetCredits")
    if isinstance(resets_left, dict):
        count = _integer(resets_left.get("availableCount"), 0, 10**9)
        if count is not None:
            records.append(_balance("saved_resets", str(count), now_ms))
    return records
