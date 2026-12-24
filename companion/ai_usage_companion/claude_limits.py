"""Read Claude plan allowances with the "/usage" command of Claude Code.

"/usage" is answered by Claude Code itself: it sends no message to a model. The
usage_report field is documented as experimental, so any other shape is treated
as no reading. Only the percentages and reset times are kept.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
from datetime import datetime

TIMEOUT_SECONDS = 60.0
KINDS = {"session": ("five_hour", 18_000), "weekly_all": ("seven_day", 604_800)}
ARGUMENTS = (
    "-p", "/usage", "--output-format", "stream-json", "--verbose", "--no-session-persistence",
)


def read_usage_report(binary: str, timeout: float = TIMEOUT_SECONDS) -> dict | None:
    """Return the usage report, or None on any failure or timeout."""
    # These reads must not appear in the collected metrics.
    environment = os.environ | {"CLAUDE_CODE_ENABLE_TELEMETRY": "0"}
    try:
        process = subprocess.Popen(
            [binary, *ARGUMENTS],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=environment,
            start_new_session=True,
        )
    except OSError:
        return None
    try:
        output, _ = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        output = b""
    finally:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except OSError:
            pass
        process.communicate()
    return find_report(output)


def find_report(output: bytes) -> dict | None:
    for line in output.splitlines():
        if b'"usage_report"' not in line:
            continue
        try:
            message = json.loads(line)
        except (ValueError, RecursionError):
            continue
        report = message.get("usage_report") if isinstance(message, dict) else None
        if isinstance(report, dict):
            return report
    return None


def _reset_ms(value: object, now_ms: int) -> int | None:
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return None
    if moment.tzinfo is None:
        return None
    result = int(moment.timestamp() * 1000)
    return result if 0 < result <= now_ms + 399 * 86_400_000 else None


def records_from(report: dict, now_ms: int, plan: str | None) -> list[dict]:
    limits = report.get("rate_limits")
    rows = limits.get("limits") if isinstance(limits, dict) else None
    records = []
    seen = set()
    for row in rows if isinstance(rows, list) else []:
        kind = row.get("kind") if isinstance(row, dict) else None
        if not isinstance(kind, str) or kind not in KINDS or kind in seen:
            continue
        used = row.get("percent")
        if type(used) not in (int, float) or not 0 <= used:
            continue
        seen.add(kind)
        name, seconds = KINDS[kind]
        records.append(
            {
                "type": "quota",
                "limit_id": name,
                "observed_at_ms": now_ms,
                "percent_used": min(used, 100),
                "window_seconds": seconds,
                "resets_at_ms": _reset_ms(row.get("resets_at"), now_ms),
                "plan": plan,
            }
        )
    return records
