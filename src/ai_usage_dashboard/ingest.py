"""Validate and store one NDJSON batch from a companion collector.

The first line is the header::

    {"schema_version": 1, "source": "...", "provider": "...", "batch_id": "..."}

Each later line is one record::

    {"type": "heartbeat", "observed_at_ms": int}
    {"type": "report", "observed_at_ms": int}
    {"type": "counter", "session": hex64, "sequence": int, "observed_at_ms": int,
     "category": str, "value": int, "model": str|null, "epoch_ms": int|null,
     "cost_micro_usd": int|null, "source": str (optional, equals the header)}
    {"type": "quota", "limit_id": str, "observed_at_ms": int, "percent_used": number,
     "window_seconds": int|null, "resets_at_ms": int|null, "plan": str|null}
    {"type": "balance", "field": "credits"|"saved_resets", "observed_at_ms": int,
     "value": str of 1 to 32 printable characters}

Token categories are input, cached_input, cache_write, output and
reasoning_output. Stored categories are disjoint, with one exception:
reasoning_output is a subset of output and is excluded from totals. A collector
whose source reports cached tokens inside its input count must subtract them.

``epoch_ms`` is the time at which the cumulative counter started. ``value`` and
``cost_micro_usd`` are cumulative for one (source, session, model, category).
A collector must attach a model's cost to one category only.

A source sends heartbeats only while it can observe token usage. A report record
is the time at which another computer last sent usage of this provider.
"""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass
from typing import BinaryIO

from .storage import record_heartbeat, record_report, set_reported_value, transaction

SCHEMA_VERSION = 1
MAX_BATCH_BYTES = 1_048_576
MAX_LINE_BYTES = 4096
MAX_RECORDS = 5000
MAX_FUTURE_MS = 300_000
MAX_COUNT = 10**15
GATEWAY_PROVIDER = "litellm"

CATEGORIES = ("input", "cached_input", "cache_write", "output", "reasoning_output")

_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,63}")
_SESSION = re.compile(r"[0-9a-f]{64}")

_HEADER_FIELDS = frozenset({"schema_version", "source", "provider", "batch_id"})
# type: (required fields, optional fields)
_RECORD_FIELDS = {
    "heartbeat": (frozenset({"type", "observed_at_ms"}), frozenset()),
    "report": (frozenset({"type", "observed_at_ms"}), frozenset()),
    "counter": (
        frozenset({"type", "session", "sequence", "observed_at_ms", "category", "value"}),
        frozenset({"model", "epoch_ms", "cost_micro_usd", "source"}),
    ),
    "quota": (
        frozenset({"type", "limit_id", "observed_at_ms", "percent_used"}),
        frozenset({"window_seconds", "resets_at_ms", "plan"}),
    ),
    "balance": (frozenset({"type", "field", "observed_at_ms", "value"}), frozenset()),
}
BALANCE_FIELDS = ("credits", "saved_resets")


class IngestError(ValueError):
    """The batch was rejected. The message never contains submitted data."""

    def __init__(self, line: int, reason: str) -> None:
        super().__init__(f"line {line}: {reason}")
        self.line = line
        self.reason = reason


@dataclass(frozen=True)
class Ack:
    batch_id: str
    accepted: int
    duplicates: int


def _reject_constant(_: str) -> None:
    raise ValueError


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError
    return result


def _parse_line(raw: bytes, line: int) -> dict[str, object]:
    try:
        value = json.loads(
            raw.decode("utf-8"),
            parse_constant=_reject_constant,
            object_pairs_hook=_unique_object,
        )
    except (ValueError, RecursionError):
        raise IngestError(line, "invalid JSON") from None
    if not isinstance(value, dict):
        raise IngestError(line, "expected a JSON object")
    return value


def _integer(record: dict, key: str, line: int, low: int, high: int) -> int:
    value = record.get(key)
    if type(value) is not int or not low <= value <= high:
        raise IngestError(line, f"invalid {key}")
    return value


def _name(record: dict, key: str, line: int) -> str:
    value = record.get(key)
    if not isinstance(value, str) or not _NAME.fullmatch(value):
        raise IngestError(line, f"invalid {key}")
    return value


def _text(record: dict, key: str, line: int, limit: int) -> str | None:
    value = record.get(key)
    if value is None:
        return None
    if not isinstance(value, str) or not 0 < len(value) <= limit or not value.isprintable():
        raise IngestError(line, f"invalid {key}")
    return value


def _validate_record(record: dict, line: int, source: str, now_ms: int) -> dict:
    kind = record.get("type")
    if not isinstance(kind, str) or kind not in _RECORD_FIELDS:
        raise IngestError(line, "unknown record type")
    required, optional = _RECORD_FIELDS[kind]
    if set(record) - required - optional:
        raise IngestError(line, "unknown field")
    if required - set(record):
        raise IngestError(line, "missing field")
    observed = _integer(record, "observed_at_ms", line, 1, now_ms + MAX_FUTURE_MS)
    if kind == "counter":
        if "source" in record and record["source"] != source:
            raise IngestError(line, "source differs from header")
        session = record["session"]
        if not isinstance(session, str) or not _SESSION.fullmatch(session):
            raise IngestError(line, "invalid session")
        if not isinstance(record["category"], str) or record["category"] not in CATEGORIES:
            raise IngestError(line, "invalid category")
        _integer(record, "sequence", line, 0, MAX_COUNT)
        _integer(record, "value", line, 0, MAX_COUNT)
        if record.get("epoch_ms") is not None:
            _integer(record, "epoch_ms", line, 1, observed)
        if record.get("cost_micro_usd") is not None:
            _integer(record, "cost_micro_usd", line, 0, MAX_COUNT)
        _text(record, "model", line, 128)
    elif kind == "quota":
        _name(record, "limit_id", line)
        percent = record["percent_used"]
        if type(percent) not in (int, float) or not 0 <= percent <= 100:
            raise IngestError(line, "invalid percent_used")
        if record.get("window_seconds") is not None:
            _integer(record, "window_seconds", line, 1, 366 * 86400)
        if record.get("resets_at_ms") is not None:
            # A reset lies in the future by design, so only bound its size.
            _integer(record, "resets_at_ms", line, 1, now_ms + 400 * 86_400_000)
        _text(record, "plan", line, 64)
    elif kind == "balance":
        if not isinstance(record["field"], str) or record["field"] not in BALANCE_FIELDS:
            raise IngestError(line, "invalid field")
        if _text(record, "value", line, 32) is None:
            raise IngestError(line, "invalid value")
    return record


def _read_batch(stream: BinaryIO, now_ms: int) -> tuple[dict, list[dict]]:
    header: dict | None = None
    records: list[dict] = []
    total = 0
    line = 0
    while True:
        raw = stream.readline(MAX_LINE_BYTES + 1)
        if not raw:
            break
        line += 1
        total += len(raw)
        if total > MAX_BATCH_BYTES:
            raise IngestError(line, "batch too large")
        content = raw.removesuffix(b"\n")
        if len(content) > MAX_LINE_BYTES:
            raise IngestError(line, "line too long")
        if header is None:
            header = _parse_line(content, line)
            if set(header) != _HEADER_FIELDS:
                raise IngestError(line, "invalid header fields")
            if type(header["schema_version"]) is not int or header["schema_version"] != SCHEMA_VERSION:
                raise IngestError(line, "unsupported schema version")
            for key in ("source", "provider", "batch_id"):
                _name(header, key, line)
            if GATEWAY_PROVIDER in (header["source"], header["provider"]):
                raise IngestError(line, "reserved source or provider")
            continue
        if len(records) >= MAX_RECORDS:
            raise IngestError(line, "too many records")
        record = _parse_line(content, line)
        records.append(_validate_record(record, line, header["source"], now_ms))
    if header is None:
        raise IngestError(1, "empty batch")
    return header, records


def _coverage_start(
    conn: sqlite3.Connection, source: str, observed_ms: int, gap_ms: int
) -> int | None:
    """Return the start of the continuous coverage that reaches observed_ms."""
    row = conn.execute(
        "SELECT start_ms, last_heartbeat_ms FROM coverage "
        "WHERE source = ? AND start_ms <= ? ORDER BY start_ms DESC LIMIT 1",
        (source, observed_ms),
    ).fetchone()
    if row is None or observed_ms - row[1] > gap_ms:
        return None
    return row[0]


def _store_counter(
    conn: sqlite3.Connection,
    source: str,
    provider: str,
    record: dict,
    now_ms: int,
    gap_ms: int,
) -> bool:
    """Apply the counter rules to one sample. Return False if it is ignored."""
    key = (source, record["session"], record.get("model") or "", record["category"])
    observed = record["observed_at_ms"]
    value = record["value"]
    epoch = record.get("epoch_ms")
    cost = record.get("cost_micro_usd")
    previous = conn.execute(
        "SELECT * FROM counter_checkpoint "
        "WHERE source = ? AND session_hash = ? AND model = ? AND category = ?",
        key,
    ).fetchone()

    generation = 0
    full = False  # The whole cumulative value belongs to this sample.
    tokens = 0
    cost_delta = None
    uncounted = False
    new_epoch = epoch

    if previous is None:
        start = _coverage_start(conn, source, observed, gap_ms)
        full = epoch is not None and start is not None and epoch >= start
        uncounted = not full and (value > 0 or bool(cost))
    else:
        if previous["provider"] != provider:
            raise IngestError(1, "source belongs to another provider")
        old_epoch = previous["epoch_ms"]
        old_value = previous["value"]
        old_cost = previous["cost_micro_usd"]
        generation = previous["generation"]
        if observed <= previous["observed_at_ms"]:
            return False
        if epoch is not None and old_epoch is not None and epoch < old_epoch:
            return False
        changed = epoch is not None and (old_epoch is None or epoch > old_epoch)
        if changed and epoch >= previous["observed_at_ms"]:
            full = True
        else:
            if not changed:
                new_epoch = old_epoch
                if value < old_value:
                    if epoch is not None or old_epoch is not None:
                        return False
                    generation += 1
                    full = True
            if not full:
                # A new epoch that overlaps the last observation is doubtful,
                # so only the increase is counted.
                tokens = max(0, value - old_value)
                uncounted = changed and (old_epoch is not None or value < old_value)
                if cost is not None and old_cost is not None:
                    cost_delta = max(0, cost - old_cost)
                if not changed:
                    value = max(value, old_value)
                    if cost is None or (old_cost is not None and old_cost > cost):
                        cost = old_cost

    if full:
        tokens = value
        cost_delta = cost
        if cost is None:
            cost = 0

    if tokens or cost_delta or uncounted:
        inserted = conn.execute(
            "INSERT OR IGNORE INTO usage_event (source, session_hash, counter_epoch, sequence, "
            "model, category, provider, tokens, cost_micro_usd, uncounted, observed_at_ms, "
            "ingested_at_ms) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                source,
                record["session"],
                new_epoch if new_epoch is not None else -generation,
                record["sequence"],
                key[2],
                key[3],
                provider,
                tokens,
                cost_delta,
                int(uncounted),
                observed,
                now_ms,
            ),
        ).rowcount
        if not inserted:
            # A reused sequence number. Keep the checkpoint so that a later
            # sample still includes this usage.
            return False

    conn.execute(
        "INSERT OR REPLACE INTO counter_checkpoint (source, session_hash, model, category, "
        "provider, epoch_ms, generation, sequence, value, cost_micro_usd, observed_at_ms) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (*key, provider, new_epoch, generation, record["sequence"], value, cost, observed),
    )
    return True


def _store_quota(
    conn: sqlite3.Connection, source: str, provider: str, record: dict, now_ms: int
) -> bool:
    return bool(
        conn.execute(
            "INSERT OR IGNORE INTO quota_observation (source, provider, limit_id, "
            "observed_at_ms, percent_used, window_seconds, resets_at_ms, plan, ingested_at_ms) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                source,
                provider,
                record["limit_id"],
                record["observed_at_ms"],
                record["percent_used"],
                record.get("window_seconds"),
                record.get("resets_at_ms"),
                record.get("plan"),
                now_ms,
            ),
        ).rowcount
    )


def ingest_batch(conn: sqlite3.Connection, stream: BinaryIO, now_ms: int, gap_ms: int) -> Ack:
    """Store a whole batch or nothing. Return only after the commit.

    The stream is read and validated before the write lock is taken. Heartbeats
    are applied first, then quotas, then counters in observation order.
    """
    header, records = _read_batch(stream, now_ms)
    source, provider = header["source"], header["provider"]
    order = {"heartbeat": 0, "report": 1, "quota": 1, "balance": 1, "counter": 2}
    records.sort(
        key=lambda item: (order[item["type"]], item["observed_at_ms"], item.get("sequence", 0))
    )
    accepted = 0
    with transaction(conn):
        other = conn.execute(
            "SELECT 1 FROM coverage WHERE source = ? AND provider <> ? LIMIT 1",
            (source, provider),
        ).fetchone()
        if other:
            raise IngestError(1, "source belongs to another provider")
        for record in records:
            if record["type"] == "heartbeat":
                stored = record_heartbeat(
                    conn, source, provider, record["observed_at_ms"], gap_ms
                )
            elif record["type"] == "report":
                stored = record_report(conn, provider, record["observed_at_ms"], now_ms)
            elif record["type"] == "quota":
                stored = _store_quota(conn, source, provider, record, now_ms)
            elif record["type"] == "balance":
                stored = set_reported_value(
                    conn, provider, record["field"], record["value"], record["observed_at_ms"]
                )
            else:
                stored = _store_counter(conn, source, provider, record, now_ms, gap_ms)
            accepted += stored
    return Ack(header["batch_id"], accepted, len(records) - accepted)
