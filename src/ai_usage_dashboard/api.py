"""Build the sanitised JSON served to the page.

Nothing here includes a URL, a scope ID, a source or account name, or a path.
Money is served as a decimal string.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from dataclasses import asdict
from decimal import Decimal

from . import __version__, currency, pricing, storage
from .config import Config, ConfigError, DisplayConfig
from .gateway import GatewayPoller
from .ingest import GATEWAY_PROVIDER
from .windows import NONE, aggregate_gateway, aggregate_usage, latest_quotas

PROVIDERS = ("codex", "claude")
ALLOWANCES = {"five_hour": 18_000, "weekly": 604_800}
BALANCES = ("credits", "saved_resets")
EDITABLE = ("always_on", "dim_after_minutes", "off_after_minutes", "normal_percent", "dim_percent")
_EIGHT_PLACES = Decimal("0.00000001")


def _money(value: Decimal | None) -> str | None:
    return None if value is None else f"{value.quantize(_EIGHT_PLACES):f}"


def _micro(value: int | None) -> str | None:
    return None if value is None else f"{Decimal(value).scaleb(-6):f}"


def _cost(rows: list[sqlite3.Row]) -> tuple[int | None, bool]:
    """Return the micro-USD estimate and whether anything is left out of it.

    A source that reports cost for a counter is believed. Otherwise each stored
    delta is priced as one request.
    """
    counters: dict[tuple, list[sqlite3.Row]] = {}
    for row in rows:
        key = (row["source"], row["session_hash"], row["counter_epoch"], row["model"])
        counters.setdefault(key, []).append(row)
    amounts: list[int | None] = []
    for key, group in counters.items():
        reported = [r["cost_micro_usd"] for r in group if r["cost_micro_usd"] is not None]
        if reported:
            amounts.append(sum(reported))
            continue
        requests: dict[int, dict[str, int]] = {}
        for row in group:
            tokens = requests.setdefault(row["sequence"], {})
            tokens[row["category"]] = tokens.get(row["category"], 0) + row["tokens"]
        amounts.extend(
            pricing.estimate_micro_usd(key[3], tokens)
            for tokens in requests.values()
            if any(tokens.values())
        )
    known = [amount for amount in amounts if amount is not None]
    partial = len(known) < len(amounts) or any(row["uncounted"] for row in rows)
    if not known and (amounts or partial):
        return None, partial
    return sum(known), partial


def _usage(provider_usage, rows: list[sqlite3.Row]) -> dict:
    totals = provider_usage.totals
    if totals.coverage == NONE:
        cost, partial = None, False
    else:
        cost, partial = _cost(rows)
    models = []
    for item in provider_usage.models:
        name = item.model or ""
        model_cost, model_partial = _cost([row for row in rows if row["model"] == name])
        models.append(
            {
                "model": item.model,
                "total_tokens": item.totals.total_tokens,
                "tokens": item.totals.tokens,
                "estimated_cost_usd": _micro(model_cost),
                "cost_partial": model_partial,
            }
        )
    return {
        "coverage": totals.coverage,
        "total_tokens": totals.total_tokens,
        "estimated_cost_usd": _micro(cost),
        "cost_partial": partial,
        "models": models,
    }


def _balance(manual: tuple | None, reported: tuple | None) -> dict | None:
    """A reported value wins unless the manual one is newer."""
    if manual is None and reported is None:
        return None
    use_manual = reported is None or (manual is not None and manual[1] > reported[1])
    value, updated = manual if use_manual else reported
    return {"value": value, "manual": use_manual, "updated_at_ms": updated}


def _provider(conn, config, provider, usage, rows, quotas, now_ms) -> dict:
    mine = sorted(
        (item for item in quotas if item.provider == provider),
        key=lambda item: item.observed_at_ms,
    )
    result: dict = {"plan": next((q.plan for q in reversed(mine) if q.plan), None)}
    stale_ms = 1000 * config.collection.stale_after_seconds
    for name, seconds in ALLOWANCES.items():
        matching = [item for item in mine if item.window_seconds == seconds]
        newest = matching[-1] if matching else None
        result[name] = newest and {
            "percent_used": newest.percent_used,
            "resets_at_ms": newest.resets_at_ms,
            "window_seconds": newest.window_seconds,
            "marker_percent": newest.marker.percent,
            "awaiting_update": newest.marker.awaiting_update,
            "observed_at_ms": newest.observed_at_ms,
            "stale": now_ms - newest.observed_at_ms > stale_ms,
        }
    manual = {(p, f): (v, at) for p, f, v, at in storage.get_manual_values(conn)}
    reported = {(p, f): (v, at) for p, f, v, at in storage.get_reported_values(conn)}
    for field in BALANCES:
        result[field] = _balance(manual.get((provider, field)), reported.get((provider, field)))
    result["usage"] = _usage(usage, rows)
    seen = [item.observed_at_ms for item in mine]
    seen += [at for (p, _), (_, at) in reported.items() if p == provider]
    heartbeat = conn.execute(
        "SELECT MAX(last_heartbeat_ms) FROM coverage WHERE provider = ?", (provider,)
    ).fetchone()[0]
    seen += [] if heartbeat is None else [heartbeat]
    result["last_observed_ms"] = max(seen, default=None)
    result["last_report_ms"] = storage.last_report(conn, provider)
    return result


def _litellm(conn, config, poller: GatewayPoller, now_ms: int, window_hours: int) -> dict:
    status = poller.snapshot()
    result = {
        "visible": status.visible,
        "readiness": status.readiness,
        "spend_state": status.spend_state,
        "checked_at_ms": status.checked_at_ms,
        "coverage": NONE,
        "partial": False,
        "spend_usd": None,
        "total_tokens": None,
        "requests": None,
        "average_cost_usd": None,
        "series": None,
        "models": [],
    }
    if not poller.enabled:
        return result
    summary = aggregate_gateway(
        conn,
        now_ms,
        window_hours,
        poller.gap_ms,
        poller.gateway_id,
        config.litellm.scope_type,
        config.litellm.scope_id,
        poller.coverage_source,
    )
    series = summary.spend_series
    result.update(
        coverage=summary.coverage,
        partial=summary.partial,
        spend_usd=_money(summary.spend_usd),
        total_tokens=summary.tokens,
        requests=summary.requests,
        average_cost_usd=_money(summary.average_cost_usd),
        series=None if series is None else [_money(value) for value in series],
        models=[
            {
                "model": item.model,
                "spend_usd": _money(item.spend_usd),
                "total_tokens": item.tokens,
                "requests": item.requests,
                "average_cost_usd": _money(item.average_cost_usd),
            }
            for item in summary.models
        ],
    )
    return result


def build_dashboard(
    conn: sqlite3.Connection,
    config: Config,
    poller: GatewayPoller,
    now_ms: int,
    window_hours: int,
) -> dict:
    gap_ms = 1000 * config.collection.gap_after_seconds
    usage = aggregate_usage(conn, now_ms, window_hours, gap_ms, PROVIDERS)
    events = conn.execute(
        "SELECT * FROM usage_event WHERE observed_at_ms > ? AND observed_at_ms <= ?",
        (usage.start_ms, now_ms),
    ).fetchall()
    quotas = latest_quotas(conn, now_ms)
    providers = {}
    for item in usage.providers:
        if item.provider in PROVIDERS:
            rows = [row for row in events if row["provider"] == item.provider]
            providers[item.provider] = _provider(
                conn, config, item.provider, item, rows, quotas, now_ms
            )
    successes = [
        conn.execute(
            "SELECT MAX(last_heartbeat_ms) FROM coverage WHERE provider <> ?", (GATEWAY_PROVIDER,)
        ).fetchone()[0],
        poller.snapshot().last_success_ms,
        *(item.observed_at_ms for item in quotas),
    ]
    last = max((value for value in successes if value is not None), default=None)
    return {
        "version": __version__,
        "now_ms": now_ms,
        "window_hours": window_hours,
        "device_label": config.server.device_label,
        "last_success_ms": last,
        "stale": last is None or now_ms - last > 1000 * config.collection.stale_after_seconds,
        "currency": currency.current(conn, config.currency.code),
        "refresh_seconds": {
            "limits": config.collector.limits_seconds,
            "usage": config.collector.usage_seconds,
            "litellm": config.litellm.spend_interval_seconds,
        },
        "providers": providers,
        "litellm": _litellm(conn, config, poller, now_ms, window_hours),
    }


def display_view(
    conn: sqlite3.Connection, defaults: DisplayConfig, state: dict | None, editable: bool
) -> dict:
    policy = asdict(storage.get_display_settings(conn, defaults))
    return {name: policy[name] for name in EDITABLE} | {
        "editable": editable,
        "state": state,
    }


def change_display(
    conn: sqlite3.Connection, defaults: DisplayConfig, changes: object, now_ms: int
) -> None:
    """Apply a kiosk change. Raise ConfigError if it is not allowed or not valid."""
    if not isinstance(changes, Mapping) or not changes or set(changes) - set(EDITABLE):
        raise ConfigError("only these settings can be changed: " + ", ".join(EDITABLE))
    storage.set_display_settings(conn, changes, defaults, now_ms)
