"""SQLite access: migrations, transactions, coverage, settings and pruning.

A connection belongs to one thread. Every function that records a time takes
it as a parameter, in UTC epoch milliseconds.
"""

from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from decimal import Decimal, InvalidOperation
from importlib import resources
from os import PathLike, fspath

from .config import ConfigError, DisplayConfig, validate_display_policy

DAY_MS = 86_400_000
_DISPLAY = "display"


def connect(path: str | PathLike[str], *, busy_timeout_ms: int = 5000) -> sqlite3.Connection:
    """Open the database in WAL mode and apply any pending migrations."""
    conn = sqlite3.connect(fspath(path), timeout=busy_timeout_ms / 1000, isolation_level=None)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute(f"PRAGMA busy_timeout = {int(busy_timeout_ms)}")
        conn.execute("PRAGMA foreign_keys = ON")
        _enable_wal(conn, busy_timeout_ms)
        conn.execute("PRAGMA synchronous = FULL")
        migrate(conn)
    except BaseException:
        conn.close()
        raise
    return conn


def _enable_wal(conn: sqlite3.Connection, busy_timeout_ms: int) -> None:
    # Changing the journal mode can report "locked" without using the busy
    # handler when two processes start together, so retry here.
    attempts = max(1, busy_timeout_ms // 20)
    for attempt in range(attempts):
        try:
            conn.execute("PRAGMA journal_mode = WAL").fetchone()
            return
        except sqlite3.OperationalError:
            if attempt == attempts - 1:
                raise
            time.sleep(0.02)


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """Run a BEGIN IMMEDIATE transaction, or join the one already open."""
    if conn.in_transaction:
        yield conn
        return
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise


def _migrations() -> list[tuple[int, str]]:
    folder = resources.files(__package__) / "migrations"
    found = [
        (int(entry.name.split("_", 1)[0]), entry.read_text(encoding="utf-8"))
        for entry in folder.iterdir()
        if entry.name.endswith(".sql")
    ]
    return sorted(found)


def _statements(script: str) -> Iterator[str]:
    buffer = ""
    for line in script.splitlines(keepends=True):
        buffer += line
        if sqlite3.complete_statement(buffer):
            yield buffer
            buffer = ""


def migrate(conn: sqlite3.Connection) -> None:
    """Apply pending migrations in one transaction.

    The version is read after the write lock is taken, so a second process
    that starts at the same time sees the finished schema.
    """
    migrations = _migrations()
    latest = migrations[-1][0]
    if conn.execute("PRAGMA user_version").fetchone()[0] == latest:
        return  # Avoid a write lock on every connection.
    with transaction(conn):
        current = conn.execute("PRAGMA user_version").fetchone()[0]
        if current > latest:
            raise RuntimeError("database schema is newer than this software")
        for version, script in migrations:
            if version <= current:
                continue
            for statement in _statements(script):
                conn.execute(statement)
            conn.execute(f"PRAGMA user_version = {version:d}")


def record_heartbeat(
    conn: sqlite3.Connection, source: str, provider: str, observed_at_ms: int, gap_ms: int
) -> bool:
    """Extend or create a coverage interval. Return False if already covered."""
    with transaction(conn):
        near = conn.execute(
            "SELECT start_ms, last_heartbeat_ms FROM coverage "
            "WHERE source = ? AND start_ms <= ? AND last_heartbeat_ms >= ?",
            (source, observed_at_ms + gap_ms, observed_at_ms - gap_ms),
        ).fetchall()
        if any(row[0] <= observed_at_ms <= row[1] for row in near):
            return False
        start = min([observed_at_ms] + [row[0] for row in near])
        last = max([observed_at_ms] + [row[1] for row in near])
        conn.executemany(
            "DELETE FROM coverage WHERE source = ? AND start_ms = ?",
            [(source, row[0]) for row in near],
        )
        conn.execute(
            "INSERT INTO coverage (source, start_ms, provider, last_heartbeat_ms) "
            "VALUES (?, ?, ?, ?)",
            (source, start, provider, last),
        )
        return True


def record_coverage(
    conn: sqlite3.Connection,
    source: str,
    provider: str,
    start_ms: int,
    end_ms: int,
    gap_ms: int,
) -> None:
    """Record a wholly observed period, merging intervals within gap_ms of it."""
    with transaction(conn):
        near = conn.execute(
            "SELECT start_ms, last_heartbeat_ms FROM coverage "
            "WHERE source = ? AND start_ms <= ? AND last_heartbeat_ms >= ?",
            (source, end_ms + gap_ms, start_ms - gap_ms),
        ).fetchall()
        conn.executemany(
            "DELETE FROM coverage WHERE source = ? AND start_ms = ?",
            [(source, row[0]) for row in near],
        )
        conn.execute(
            "INSERT INTO coverage (source, start_ms, provider, last_heartbeat_ms) "
            "VALUES (?, ?, ?, ?)",
            (
                source,
                min([start_ms] + [row[0] for row in near]),
                provider,
                max([end_ms] + [row[1] for row in near]),
            ),
        )


@dataclass(frozen=True)
class GatewayRecord:
    """One LiteLLM spend row. Absent cost or token values stay None."""

    request_id: str
    observed_at_ms: int
    model: str | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    total_tokens: int | None = None
    spend_usd: Decimal | None = None


def _spend_text(value: object) -> str | None:
    if value is None:
        return None
    try:
        amount = Decimal(str(value))
    except InvalidOperation:
        raise ValueError("invalid gateway spend") from None
    if not amount.is_finite() or amount < 0:
        raise ValueError("invalid gateway spend")
    return str(amount)


def upsert_gateway_requests(
    conn: sqlite3.Connection,
    gateway_id: str,
    scope_type: str,
    scope_id: str,
    records: Iterable[GatewayRecord],
    now_ms: int,
) -> int:
    """Insert or replace spend rows for one scope. Return the row count."""
    count = 0
    with transaction(conn):
        for record in records:
            if not record.request_id:
                raise ValueError("gateway request ID is required")
            for tokens in (record.prompt_tokens, record.completion_tokens, record.total_tokens):
                if tokens is not None and (type(tokens) is not int or not 0 <= tokens <= 10**15):
                    raise ValueError("invalid gateway token count")
            conn.execute(
                "INSERT INTO gateway_request (gateway_id, scope_type, scope_id, request_id, "
                "observed_at_ms, model, prompt_tokens, completion_tokens, total_tokens, "
                "spend_usd, ingested_at_ms) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT (gateway_id, scope_type, scope_id, request_id) DO UPDATE SET "
                "observed_at_ms = excluded.observed_at_ms, model = excluded.model, "
                "prompt_tokens = excluded.prompt_tokens, "
                "completion_tokens = excluded.completion_tokens, "
                "total_tokens = excluded.total_tokens, spend_usd = excluded.spend_usd, "
                "ingested_at_ms = excluded.ingested_at_ms",
                (
                    gateway_id,
                    scope_type,
                    scope_id,
                    record.request_id,
                    record.observed_at_ms,
                    record.model or "",
                    record.prompt_tokens,
                    record.completion_tokens,
                    record.total_tokens,
                    _spend_text(record.spend_usd),
                    now_ms,
                ),
            )
            count += 1
    return count


def get_setting(conn: sqlite3.Connection, name: str, default: object = None) -> object:
    """Return the saved value, or the supplied configuration default."""
    row = conn.execute("SELECT value FROM setting WHERE name = ?", (name,)).fetchone()
    return default if row is None else json.loads(row[0])


def _save_setting(conn: sqlite3.Connection, name: str, value: object, now_ms: int) -> None:
    conn.execute(
        "INSERT INTO setting (name, value, updated_at_ms) VALUES (?, ?, ?) "
        "ON CONFLICT (name) DO UPDATE SET value = excluded.value, "
        "updated_at_ms = excluded.updated_at_ms",
        (name, json.dumps(value, allow_nan=False), now_ms),
    )


def set_setting(conn: sqlite3.Connection, name: str, value: object, now_ms: int) -> None:
    """Save a dashboard setting. Display settings have their own function."""
    if name == _DISPLAY:
        raise ValueError("use set_display_settings for the display policy")
    _save_setting(conn, name, value, now_ms)


def clear_setting(conn: sqlite3.Connection, name: str) -> None:
    conn.execute("DELETE FROM setting WHERE name = ?", (name,))


def record_report(conn: sqlite3.Connection, provider: str, at_ms: int, now_ms: int) -> bool:
    """Keep the newest time another computer reported. Return False if it is not newer."""
    if at_ms <= (last_report(conn, provider) or 0):
        return False
    _save_setting(conn, f"last_report_{provider}", at_ms, now_ms)
    return True


def last_report(conn: sqlite3.Connection, provider: str) -> int | None:
    return get_setting(conn, f"last_report_{provider}")


def get_display_settings(conn: sqlite3.Connection, defaults: DisplayConfig) -> DisplayConfig:
    """Return the saved display policy, or the defaults if none is valid."""
    try:
        stored = get_setting(conn, _DISPLAY)
        return defaults if stored is None else validate_display_policy(stored)
    except (ConfigError, json.JSONDecodeError):
        return defaults


def set_display_settings(
    conn: sqlite3.Connection,
    changes: Mapping[str, object],
    defaults: DisplayConfig,
    now_ms: int,
) -> DisplayConfig:
    """Apply changes to the effective policy and save it as one validated set.

    Raise ConfigError, and keep the previous settings, if the result is invalid.
    """
    with transaction(conn):
        merged = asdict(get_display_settings(conn, defaults)) | dict(changes)
        policy = validate_display_policy(merged)
        _save_setting(conn, _DISPLAY, asdict(policy), now_ms)
    return policy


def clear_display_settings(conn: sqlite3.Connection) -> None:
    clear_setting(conn, _DISPLAY)


def set_manual_value(
    conn: sqlite3.Connection, provider: str, field: str, value: str, now_ms: int
) -> None:
    conn.execute(
        "INSERT INTO manual_value (provider, field, origin, value, updated_at_ms) "
        "VALUES (?, ?, 'manual', ?, ?) ON CONFLICT (provider, field, origin) "
        "DO UPDATE SET value = excluded.value, updated_at_ms = excluded.updated_at_ms",
        (provider, field, value, now_ms),
    )


def set_reported_value(
    conn: sqlite3.Connection, provider: str, field: str, value: str, observed_at_ms: int
) -> bool:
    """Keep the newest collector-reported value. Return False if it is not newer."""
    return bool(
        conn.execute(
            "INSERT INTO manual_value (provider, field, origin, value, updated_at_ms) "
            "VALUES (?, ?, 'reported', ?, ?) ON CONFLICT (provider, field, origin) "
            "DO UPDATE SET value = excluded.value, updated_at_ms = excluded.updated_at_ms "
            "WHERE excluded.updated_at_ms > manual_value.updated_at_ms",
            (provider, field, value, observed_at_ms),
        ).rowcount
    )


def _values(conn: sqlite3.Connection, origin: str) -> list[tuple[str, str, str, int]]:
    rows = conn.execute(
        "SELECT provider, field, value, updated_at_ms FROM manual_value "
        "WHERE origin = ? ORDER BY provider, field",
        (origin,),
    )
    return [tuple(row) for row in rows]


def get_manual_values(conn: sqlite3.Connection) -> list[tuple[str, str, str, int]]:
    """Return (provider, field, value, updated_at_ms) rows entered by hand."""
    return _values(conn, "manual")


def get_reported_values(conn: sqlite3.Connection) -> list[tuple[str, str, str, int]]:
    """Return (provider, field, value, observed_at_ms) rows from collectors."""
    return _values(conn, "reported")


def clear_manual_value(conn: sqlite3.Connection, provider: str, field: str) -> None:
    conn.execute(
        "DELETE FROM manual_value WHERE provider = ? AND field = ? AND origin = 'manual'",
        (provider, field),
    )


def prune(conn: sqlite3.Connection, now_ms: int, retention_days: int) -> int:
    """Delete history older than the retention period. Return the rows removed.

    Counter checkpoints are never deleted: no source signals the end of a
    session, and a lost checkpoint could count a session twice. The newest
    coverage interval of each source and the newest observation of each quota
    are kept. Manual values and settings are not touched.
    """
    if type(retention_days) is not int or retention_days < 5:
        raise ValueError("retention_days must be at least 5")
    cutoff = now_ms - retention_days * DAY_MS
    statements = (
        "DELETE FROM usage_event WHERE observed_at_ms < ?",
        "DELETE FROM gateway_request WHERE observed_at_ms < ?",
        "DELETE FROM quota_observation AS q WHERE q.observed_at_ms < ? AND EXISTS ("
        "SELECT 1 FROM quota_observation AS n WHERE n.source = q.source "
        "AND n.provider = q.provider AND n.limit_id = q.limit_id "
        "AND n.observed_at_ms > q.observed_at_ms)",
        "DELETE FROM coverage AS c WHERE c.last_heartbeat_ms < ? AND EXISTS ("
        "SELECT 1 FROM coverage AS n WHERE n.source = c.source AND n.start_ms > c.start_ms)",
    )
    with transaction(conn):
        return sum(conn.execute(sql, (cutoff,)).rowcount for sql in statements)
