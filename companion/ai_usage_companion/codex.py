"""Read token usage records from Codex session files.

The files are opened read only and never locked. Only lines that are token usage
records are parsed. No other line is kept, logged or returned.
"""

from __future__ import annotations

import json
import os
import stat
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from .state import QueueFull, State, clean_model

MARKER = b'"token_usage_record"'
LINE_LIMIT = 1 << 20
DAY_MS = 86_400_000
HEARTBEAT_STEP_MS = 240_000
HEARTBEAT_LIVE_MS = 60_000
MAX_GAP_FILL_MS = 31 * DAY_MS
MAX_FUTURE_MS = 300_000
DIRTY_SCANS_BEFORE_COMMIT = 3
MAX_COUNT = 10**15

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


@dataclass(frozen=True)
class Usage:
    observed_ms: int
    thread_id: str
    response_id: str
    model: str | None
    tokens: dict[str, int]


def _timestamp_ms(value: object) -> int | None:
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value)
        if moment.tzinfo is None:
            return None
        return (moment - _EPOCH) // timedelta(milliseconds=1)
    except (ValueError, OverflowError):
        return None


def parse_line(line: bytes) -> Usage | bool | None:
    """Return a Usage, False for a rejected record, or None for any other line."""
    if MARKER not in line:
        return None
    try:
        item = json.loads(line)
    except (ValueError, RecursionError):
        return False
    if not isinstance(item, dict) or item.get("type") != "token_usage_record":
        return None
    payload = item.get("payload")
    if not isinstance(payload, dict) or not isinstance(payload.get("usage"), dict):
        return False
    observed = _timestamp_ms(item.get("timestamp"))
    thread, response = payload.get("thread_id"), payload.get("response_id")
    if observed is None or observed <= 0:
        return False
    if not isinstance(thread, str) or not thread or not isinstance(response, str) or not response:
        return False
    usage = payload["usage"]
    values = {
        "input_tokens": usage.get("input_tokens"),
        "output_tokens": usage.get("output_tokens"),
        "total_tokens": usage.get("total_tokens"),
        "cached_input_tokens": usage.get("cached_input_tokens", 0),
        "cache_write_input_tokens": usage.get("cache_write_input_tokens", 0),
        "reasoning_output_tokens": usage.get("reasoning_output_tokens", 0),
    }
    if not all(type(v) is int and 0 <= v <= MAX_COUNT for v in values.values()):
        return False
    cached, written = values["cached_input_tokens"], values["cache_write_input_tokens"]
    plain = values["input_tokens"] - cached - written
    if (
        plain < 0
        or values["reasoning_output_tokens"] > values["output_tokens"]
        or values["total_tokens"] != values["input_tokens"] + values["output_tokens"]
    ):
        return False
    return Usage(
        observed,
        thread,
        response,
        clean_model(payload.get("model")),
        {
            "input": plain,
            "cached_input": cached,
            "cache_write": written,
            "output": values["output_tokens"],
            "reasoning_output": values["reasoning_output_tokens"],
        },
    )


def read_new_lines(path: str, position: int) -> tuple[list[Usage], int, int]:
    """Return (usage rows, rejected count, new position). A partial line waits."""
    rows: list[Usage] = []
    rejected = 0
    with open(path, "rb") as handle:
        handle.seek(position)
        oversized = False
        while chunk := handle.readline(LINE_LIMIT):
            if not chunk.endswith(b"\n"):
                if len(chunk) == LINE_LIMIT:
                    oversized = True
                    continue
                break
            if not oversized:
                result = parse_line(chunk)
                if result is False:
                    rejected += 1
                elif result is not None:
                    rows.append(result)
            oversized = False
            position = handle.tell()
    return rows, rejected, position


class CodexCollector:
    def __init__(
        self,
        state: State,
        sessions_dir: str,
        backfill_days: int,
        clock_ms: Callable[[], int],
    ) -> None:
        self.state = state
        self.sessions_dir = sessions_dir
        self.backfill_days = backfill_days
        self.clock_ms = clock_ms

    def _files(self) -> tuple[list[str], bool]:
        errors: list[OSError] = []
        found = []
        if not os.path.isdir(self.sessions_dir):
            return [], False
        for folder, _, names in os.walk(self.sessions_dir, onerror=errors.append):
            found += [os.path.join(folder, n) for n in names if n.endswith(".jsonl")]
        return sorted(found), not errors

    def scan(self) -> bool:
        """Read appended records and queue them. Return True for a complete scan."""
        now = self.clock_ms()
        start = self.state.get("codex_backfill_start")
        if start is None:
            start = now - self.backfill_days * DAY_MS
            self.state.set("codex_backfill_start", start)

        paths, clean = self._files()
        rows: list[Usage] = []
        positions = []
        rejected = 0
        for path in paths:
            try:
                info = os.stat(path)
                if not stat.S_ISREG(info.st_mode):
                    continue
                digest = self.state.hash("path", path)
                known = self.state.query(
                    "SELECT inode, size, mtime_ns, position FROM file WHERE path = ?", (digest,)
                )
                position = 0
                if known:
                    inode, size, mtime, position = known[0]
                    if (inode, size, mtime) == (info.st_ino, info.st_size, info.st_mtime_ns):
                        continue
                    if inode != info.st_ino or info.st_size < position:
                        position = 0
                elif info.st_mtime_ns // 1_000_000 < start:
                    continue
                found, bad, position = read_new_lines(path, position)
            except FileNotFoundError:
                continue
            except OSError:
                clean = False
                continue
            rows += found
            rejected += bad
            positions.append((digest, info.st_ino, info.st_size, info.st_mtime_ns, position))

        try:
            ok = self._commit(rows, positions, rejected, clean, start, now)
        except QueueFull:
            ok = False
        self.state.set("last_scan", {"at_ms": now, "ok": ok})
        return ok

    def _heartbeats(self, last: int | None, start: int, now: int) -> tuple[list[dict], int]:
        points = []
        if last is None:
            points.append(start)
            last = start
        last = max(last, now - MAX_GAP_FILL_MS)
        while now - last > HEARTBEAT_STEP_MS:
            last += HEARTBEAT_STEP_MS
            points.append(last)
        if now - last >= HEARTBEAT_LIVE_MS:
            points.append(now)
            last = now
        return [{"type": "heartbeat", "observed_at_ms": at} for at in points], last

    def _commit(self, rows, positions, rejected, clean, start, now) -> bool:
        """Apply one scan atomically.

        Counters never go without the heartbeats that cover them, unless a file
        stays unreadable. Then they are sent and the history is left partial.
        """
        last = self.state.get("codex_heartbeat")
        if not clean:
            streak = self.state.get("codex_dirty", 0) + 1
            self.state.set("codex_dirty", streak)
            if last is None or streak < DIRTY_SCANS_BEFORE_COMMIT:
                return False
        with self.state.transaction() as conn:
            records: list[dict] = []
            if clean:
                records, last = self._heartbeats(last, start, now)
                self.state.set("codex_heartbeat", last)
                self.state.set("codex_dirty", 0)
            for row in sorted(rows, key=lambda item: item.observed_ms):
                if row.observed_ms < start:
                    continue
                if row.observed_ms > now + MAX_FUTURE_MS:
                    rejected += 1
                    continue
                if not self.state.first_sight(self.state.hash("response", row.response_id)):
                    continue
                records += self.state.add_usage(
                    self.state.hash("codex", row.thread_id),
                    row.model,
                    row.tokens,
                    row.observed_ms,
                    row.observed_ms,
                )
            conn.executemany("INSERT OR REPLACE INTO file VALUES (?, ?, ?, ?, ?)", positions)
            self.state.bump("inconsistent", rejected)
            self.state.enqueue("codex", records)
        return clean
