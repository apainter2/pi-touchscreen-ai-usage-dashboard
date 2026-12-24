"""Durable private state: the outgoing queue, counters and scan positions.

Only hashes, counts, timestamps, model names and allowance figures are stored.
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager

DATABASE = "state.sqlite3"
QUEUE_LIMIT = 200_000
CATEGORIES = ("input", "cached_input", "cache_write", "output", "reasoning_output")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS file (
    path TEXT PRIMARY KEY, inode INTEGER, size INTEGER, mtime_ns INTEGER, position INTEGER);
CREATE TABLE IF NOT EXISTS seen (hash TEXT PRIMARY KEY) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS session (
    hash TEXT PRIMARY KEY, epoch_ms INTEGER, sequence INTEGER, last_ms INTEGER);
CREATE TABLE IF NOT EXISTS counter (
    session TEXT, model TEXT, category TEXT, value INTEGER,
    PRIMARY KEY (session, model, category));
CREATE TABLE IF NOT EXISTS stream (hash TEXT PRIMARY KEY, value REAL, time_ns INTEGER);
CREATE TABLE IF NOT EXISTS queue (
    id INTEGER PRIMARY KEY AUTOINCREMENT, provider TEXT, kind TEXT, body TEXT);
CREATE INDEX IF NOT EXISTS queue_order ON queue (provider, kind, id);
CREATE TABLE IF NOT EXISTS quarantine (id INTEGER PRIMARY KEY AUTOINCREMENT, body BLOB);
"""


class QueueFull(Exception):
    """The queue holds its limit and no heartbeat is left to drop."""


class State:
    def __init__(self, directory: str, queue_limit: int = QUEUE_LIMIT) -> None:
        os.makedirs(directory, mode=0o700, exist_ok=True)
        os.chmod(directory, 0o700)
        path = os.path.join(directory, DATABASE)
        os.close(os.open(path, os.O_CREAT | os.O_RDWR, 0o600))
        os.chmod(path, 0o600)
        self.queue_limit = queue_limit
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(
            path, timeout=10, isolation_level=None, check_same_thread=False
        )
        self.conn.execute("PRAGMA journal_mode = WAL").fetchone()
        self.conn.execute("PRAGMA synchronous = FULL")
        self.conn.executescript(_SCHEMA)
        with self.transaction():
            for key, value in (
                ("install_id", secrets.token_hex(4)),
                ("salt", secrets.token_hex(32)),
            ):
                self.conn.execute(
                    "INSERT OR IGNORE INTO meta VALUES (?, ?)", (key, json.dumps(value))
                )
        self._salt = self.get("salt")

    def close(self) -> None:
        with self._lock:
            self.conn.close()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            if self.conn.in_transaction:
                yield self.conn
                return
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                yield self.conn
                self.conn.execute("COMMIT")
            except BaseException:
                if self.conn.in_transaction:
                    self.conn.execute("ROLLBACK")
                raise

    def query(self, sql: str, parameters: tuple = ()) -> list[tuple]:
        with self._lock:
            return self.conn.execute(sql, parameters).fetchall()

    def get(self, key: str, default: object = None) -> object:
        rows = self.query("SELECT value FROM meta WHERE key = ?", (key,))
        return json.loads(rows[0][0]) if rows else default

    def set(self, key: str, value: object) -> None:
        with self.transaction() as conn:
            conn.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)", (key, json.dumps(value)))

    def bump(self, key: str, amount: int = 1) -> None:
        if amount:
            with self.transaction():
                self.set(key, self.get(key, 0) + amount)

    def hash(self, *parts: object) -> str:
        text = "\0".join([self._salt, *(str(part) for part in parts)])
        return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()

    def first_sight(self, digest: str) -> bool:
        with self.transaction() as conn:
            return bool(
                conn.execute("INSERT OR IGNORE INTO seen VALUES (?)", (digest,)).rowcount
            )

    def source(self, provider: str) -> str:
        return f"{provider}-{self.get('install_id')}"

    def queue_length(self) -> int:
        return self.query("SELECT COUNT(*) FROM queue")[0][0]

    def enqueue(self, provider: str, records: list[dict]) -> None:
        """Append records. Over the limit, drop old heartbeats, then refuse."""
        if not records:
            return
        with self.transaction() as conn:
            counters = conn.execute(
                "SELECT 1 FROM queue WHERE kind <> 'heartbeat' LIMIT 1"
            ).fetchone()
            conn.executemany(
                "INSERT INTO queue (provider, kind, body) VALUES (?, ?, ?)",
                [
                    (provider, record["type"], json.dumps(record, separators=(",", ":")))
                    for record in records
                ],
            )
            excess = self.queue_length() - self.queue_limit
            if excess <= 0:
                return
            excess -= conn.execute(
                "DELETE FROM queue WHERE id IN (SELECT id FROM queue "
                "WHERE kind = 'heartbeat' ORDER BY id LIMIT ?)",
                (excess,),
            ).rowcount
            # One oversized commit is allowed into a queue without data records,
            # so that a large first backfill cannot stall for ever.
            if excess > 0 and counters:
                raise QueueFull

    def add_usage(
        self,
        session: str,
        model: str | None,
        tokens: dict[str, int],
        observed_ms: int,
        epoch_ms: int,
        cost_micro: int | None = None,
        cost_changed: bool = False,
    ) -> list[dict]:
        """Add one response to the cumulative counters. Return the changed records.

        epoch_ms applies only to a session seen for the first time.
        """
        with self.transaction() as conn:
            row = conn.execute(
                "SELECT epoch_ms, sequence, last_ms FROM session WHERE hash = ?", (session,)
            ).fetchone()
            epoch, sequence, last = row or (epoch_ms, 0, 0)
            observed = max(observed_ms, epoch, last + 1)
            sequence += 1
            records = []
            for category in CATEGORIES:
                amount = tokens.get(category, 0)
                priced = category == "output" and cost_changed
                if amount <= 0 and not priced:
                    continue
                key = (session, model or "", category)
                stored = conn.execute(
                    "SELECT value FROM counter WHERE session = ? AND model = ? AND category = ?",
                    key,
                ).fetchone()
                value = (stored[0] if stored else 0) + max(0, amount)
                conn.execute("INSERT OR REPLACE INTO counter VALUES (?, ?, ?, ?)", (*key, value))
                record = {
                    "type": "counter",
                    "session": session,
                    "sequence": sequence,
                    "observed_at_ms": observed,
                    "category": category,
                    "value": value,
                    "model": model,
                    "epoch_ms": epoch,
                }
                if category == "output" and cost_micro is not None:
                    record["cost_micro_usd"] = cost_micro
                records.append(record)
            conn.execute(
                "INSERT OR REPLACE INTO session VALUES (?, ?, ?, ?)",
                (session, epoch, sequence, observed if records else last),
            )
        return records


_MODEL_CHARACTERS = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._:-/[]"
)


def clean_model(value: object) -> str | None:
    """Keep only values shaped like a model name."""
    if isinstance(value, str) and 0 < len(value) <= 128 and set(value) <= _MODEL_CHARACTERS:
        return value
    return None
