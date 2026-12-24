"""Rolling-window aggregation over (now - window, now].

None means not observed. Zero is returned only when collection was observed.
Money is held as integer micro-USD or Decimal, never accumulated as float.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal

from .ingest import CATEGORIES, GATEWAY_PROVIDER

HOUR_MS = 3_600_000
WINDOW_HOURS = (24, 120)
SPEND_BINS = 16

COMPLETE = "complete"
PARTIAL = "partial"
NONE = "none"


@dataclass(frozen=True)
class UsageTotals:
    coverage: str
    tokens: dict[str, int] | None
    total_tokens: int | None
    reported_cost_micro_usd: int | None
    cost_partial: bool
    event_count: int | None


@dataclass(frozen=True)
class ModelUsage:
    model: str | None
    totals: UsageTotals


@dataclass(frozen=True)
class ProviderUsage:
    provider: str
    totals: UsageTotals
    models: tuple[ModelUsage, ...]


@dataclass(frozen=True)
class UsageSummary:
    window_hours: int
    start_ms: int
    end_ms: int
    overall: UsageTotals
    providers: tuple[ProviderUsage, ...]


@dataclass(frozen=True)
class GatewayModel:
    model: str | None
    spend_usd: Decimal | None
    tokens: int | None
    requests: int
    average_cost_usd: Decimal | None


@dataclass(frozen=True)
class GatewaySummary:
    window_hours: int
    start_ms: int
    end_ms: int
    coverage: str
    spend_usd: Decimal | None
    tokens: int | None
    requests: int | None
    average_cost_usd: Decimal | None
    models: tuple[GatewayModel, ...]
    spend_series: tuple[Decimal, ...] | None
    partial: bool


@dataclass(frozen=True)
class Marker:
    percent: float | None
    awaiting_update: bool


@dataclass(frozen=True)
class Quota:
    source: str
    provider: str
    limit_id: str
    observed_at_ms: int
    percent_used: float
    window_seconds: int | None
    resets_at_ms: int | None
    plan: str | None
    marker: Marker


def _window_start(now_ms: int, window_hours: int) -> int:
    if window_hours not in WINDOW_HOURS:
        raise ValueError("window_hours must be 24 or 120")
    return now_ms - window_hours * HOUR_MS


def _source_state(
    intervals: list[tuple[int, int]], start: int, now_ms: int, gap_ms: int
) -> str:
    if any(first <= start and last >= now_ms - gap_ms for first, last in intervals):
        return COMPLETE
    if any(last > start and first <= now_ms for first, last in intervals):
        return PARTIAL
    return NONE


def _totals(rows: list[sqlite3.Row], coverage: str) -> UsageTotals:
    if coverage == NONE:
        return UsageTotals(NONE, None, None, None, False, None)
    tokens = dict.fromkeys(CATEGORIES, 0)
    events = set()
    costs = []
    costed = set()
    for row in rows:
        if not row["tokens"] and row["cost_micro_usd"] is None:
            continue
        tokens[row["category"]] += row["tokens"]
        event = (
            row["source"],
            row["session_hash"],
            row["counter_epoch"],
            row["sequence"],
            row["model"],
        )
        events.add(event)
        if row["cost_micro_usd"] is not None:
            costs.append(row["cost_micro_usd"])
            costed.add(event)
    return UsageTotals(
        coverage,
        tokens,
        sum(count for name, count in tokens.items() if name != "reasoning_output"),
        sum(costs) if costs else None,
        bool(costs) and len(costed) < len(events),
        len(events),
    )


def aggregate_usage(
    conn: sqlite3.Connection,
    now_ms: int,
    window_hours: int,
    gap_ms: int,
    expected_providers: Iterable[str] = (),
) -> UsageSummary:
    """Aggregate companion usage per provider and model.

    A provider is complete only if every source heard from in the window covers
    all of it. A source that stopped before the window, such as a collector that
    was replaced, does not count.
    """
    start = _window_start(now_ms, window_hours)
    events = conn.execute(
        "SELECT * FROM usage_event WHERE observed_at_ms > ? AND observed_at_ms <= ?",
        (start, now_ms),
    ).fetchall()
    sources: dict[str, dict[str, list[tuple[int, int]]]] = {}
    for row in conn.execute("SELECT * FROM coverage WHERE provider <> ?", (GATEWAY_PROVIDER,)):
        sources.setdefault(row["provider"], {}).setdefault(row["source"], []).append(
            (row["start_ms"], row["last_heartbeat_ms"])
        )

    names = set(expected_providers) | set(sources) | {row["provider"] for row in events}
    providers = []
    counted: list[sqlite3.Row] = []
    for provider in sorted(names):
        rows = [row for row in events if row["provider"] == provider]
        states = [
            _source_state(intervals, start, now_ms, gap_ms)
            for intervals in sources.get(provider, {}).values()
            if max(last for _, last in intervals) > start
        ]
        observed = any(state != NONE for state in states) or any(
            row["tokens"] or row["cost_micro_usd"] is not None for row in rows
        )
        if not observed:
            coverage = NONE
        elif (
            states
            and all(state == COMPLETE for state in states)
            and not any(row["uncounted"] for row in rows)
        ):
            coverage = COMPLETE
        else:
            coverage = PARTIAL
        if coverage != NONE:
            counted.extend(rows)
        models = []
        if coverage != NONE:
            for model in sorted({row["model"] for row in rows}):
                subset = [row for row in rows if row["model"] == model]
                models.append(ModelUsage(model or None, _totals(subset, coverage)))
        providers.append(ProviderUsage(provider, _totals(rows, coverage), tuple(models)))

    states = {item.totals.coverage for item in providers}
    if states <= {NONE}:
        overall = NONE
    elif states == {COMPLETE}:
        overall = COMPLETE
    else:
        overall = PARTIAL
    return UsageSummary(window_hours, start, now_ms, _totals(counted, overall), tuple(providers))


def _request_tokens(row: sqlite3.Row) -> int | None:
    if row["total_tokens"] is not None:
        return row["total_tokens"]
    if row["prompt_tokens"] is None or row["completion_tokens"] is None:
        return None
    return row["prompt_tokens"] + row["completion_tokens"]


def _gateway_figures(
    rows: list[sqlite3.Row],
) -> tuple[Decimal | None, int | None, Decimal | None, bool]:
    """Return spend, tokens, average cost and whether any value is missing."""
    spends = [Decimal(row["spend_usd"]) for row in rows if row["spend_usd"] is not None]
    counts = [value for value in map(_request_tokens, rows) if value is not None]
    partial = len(spends) < len(rows) or len(counts) < len(rows)
    spend = sum(spends, Decimal(0)) if spends or not rows else None
    tokens = sum(counts) if counts or not rows else None
    average = spend / len(rows) if rows and spend is not None else None
    return spend, tokens, average, partial


def aggregate_gateway(
    conn: sqlite3.Connection,
    now_ms: int,
    window_hours: int,
    gap_ms: int,
    gateway_id: str,
    scope_type: str,
    scope_id: str,
    coverage_source: str = GATEWAY_PROVIDER,
) -> GatewaySummary:
    """Aggregate LiteLLM spend for one scope.

    The poller records successful polls with storage.record_heartbeat, using
    coverage_source as the source and GATEWAY_PROVIDER as the provider.
    """
    start = _window_start(now_ms, window_hours)
    rows = conn.execute(
        "SELECT * FROM gateway_request WHERE gateway_id = ? AND scope_type = ? "
        "AND scope_id = ? AND observed_at_ms > ? AND observed_at_ms <= ?",
        (gateway_id, scope_type, scope_id, start, now_ms),
    ).fetchall()
    intervals = [
        (row[0], row[1])
        for row in conn.execute(
            "SELECT start_ms, last_heartbeat_ms FROM coverage WHERE source = ? AND provider = ?",
            (coverage_source, GATEWAY_PROVIDER),
        )
    ]
    coverage = _source_state(intervals, start, now_ms, gap_ms)
    if coverage == NONE and rows:
        coverage = PARTIAL
    if coverage == NONE:
        return GatewaySummary(
            window_hours, start, now_ms, NONE, None, None, None, None, (), None, False
        )

    spend, tokens, average, partial = _gateway_figures(rows)
    models = []
    for model in sorted({row["model"] for row in rows}):
        subset = [row for row in rows if row["model"] == model]
        model_spend, model_tokens, model_average, _ = _gateway_figures(subset)
        models.append(
            GatewayModel(model or None, model_spend, model_tokens, len(subset), model_average)
        )
    bins = [Decimal(0)] * SPEND_BINS
    for row in rows:
        if row["spend_usd"] is not None:
            # Bin i covers (start + i * width, start + (i + 1) * width].
            index = ((row["observed_at_ms"] - start) * SPEND_BINS - 1) // (now_ms - start)
            bins[index] += Decimal(row["spend_usd"])
    return GatewaySummary(
        window_hours,
        start,
        now_ms,
        coverage,
        spend,
        tokens,
        len(rows),
        average,
        tuple(models),
        tuple(bins),
        partial,
    )


def elapsed_marker(now_ms: int, resets_at_ms: int | None, duration_ms: int | None) -> Marker:
    """Return how far through its window an allowance is, as a percentage."""
    awaiting = resets_at_ms is not None and now_ms >= resets_at_ms
    if resets_at_ms is None or duration_ms is None or duration_ms <= 0:
        return Marker(None, awaiting)
    percent = 100 * (now_ms - (resets_at_ms - duration_ms)) / duration_ms
    return Marker(min(100.0, max(0.0, percent)), awaiting)


def latest_quotas(conn: sqlite3.Connection, now_ms: int) -> tuple[Quota, ...]:
    """Return the newest observation of each allowance, with its marker."""
    rows = conn.execute(
        "SELECT * FROM quota_observation AS q WHERE observed_at_ms = ("
        "SELECT MAX(observed_at_ms) FROM quota_observation AS n WHERE n.source = q.source "
        "AND n.provider = q.provider AND n.limit_id = q.limit_id) "
        "ORDER BY provider, limit_id, source"
    )
    result = []
    for row in rows:
        seconds = row["window_seconds"]
        marker = elapsed_marker(
            now_ms, row["resets_at_ms"], None if seconds is None else seconds * 1000
        )
        result.append(
            Quota(
                row["source"],
                row["provider"],
                row["limit_id"],
                row["observed_at_ms"],
                row["percent_used"],
                seconds,
                row["resets_at_ms"],
                row["plan"],
                marker,
            )
        )
    return tuple(result)


def source_status(conn: sqlite3.Connection) -> list[tuple[str, str, int]]:
    """Return (source, provider, last_heartbeat_ms) for staleness display."""
    rows = conn.execute(
        "SELECT source, provider, MAX(last_heartbeat_ms) FROM coverage "
        "GROUP BY source, provider ORDER BY source"
    )
    return [tuple(row) for row in rows]
