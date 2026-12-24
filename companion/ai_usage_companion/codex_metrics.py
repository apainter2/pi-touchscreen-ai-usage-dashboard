"""Codex usage from its OpenTelemetry token metric, for computers that report in.

Codex sends one total per turn and model. Only the token counts, the model and
the times are kept. The other attributes are used, hashed, to tell samples apart.
"""

from __future__ import annotations

import json
from collections.abc import Callable

from .claude import _DELTA, MAX_FUTURE_MS, _items, _nanos, _number
from .state import State, clean_model

METRIC = "codex.turn.token_usage"
_KINDS = ("input", "cached_input", "cache_write_input", "output", "reasoning_output")


def _text_attributes(point: dict) -> dict[str, str]:
    found = {}
    for item in _items(point, "attributes"):
        if isinstance(item, dict) and isinstance(item.get("key"), str):
            value = item.get("value")
            if isinstance(value, dict) and isinstance(value.get("stringValue"), str):
                found[item["key"]] = value["stringValue"]
    return found


def extract_turns(payload: object) -> list[tuple[str | None, int, str, dict[str, int]]]:
    """Return (model, end_ns, identity, counts) for each group of token samples."""
    groups: dict[str, tuple[str | None, int, dict[str, int]]] = {}
    for resource in _items(payload, "resourceMetrics"):
        for scope in _items(resource, "scopeMetrics"):
            for metric in _items(scope, "metrics"):
                if not isinstance(metric, dict) or metric.get("name") != METRIC:
                    continue
                histogram = metric.get("histogram")
                if (
                    not isinstance(histogram, dict)
                    or histogram.get("aggregationTemporality") not in _DELTA
                ):
                    continue
                for point in _items(histogram, "dataPoints"):
                    if not isinstance(point, dict):
                        continue
                    found = _text_attributes(point)
                    kind = found.pop("token_type", None)
                    value = _number({"asDouble": point.get("sum")})
                    start = _nanos(point.get("startTimeUnixNano"))
                    end = _nanos(point.get("timeUnixNano"))
                    if kind not in _KINDS or value is None or not start or not end:
                        continue
                    identity = json.dumps([start, end, sorted(found.items())])
                    group = groups.setdefault(identity, (clean_model(found.get("model")), end, {}))
                    group[2][kind] = round(value)
    return [(model, end, identity, counts) for identity, (model, end, counts) in groups.items()]


def _categories(counts: dict[str, int]) -> dict[str, int] | None:
    """Split the prompt into separate parts. Return None if they do not add up."""
    cached, written = counts.get("cached_input", 0), counts.get("cache_write_input", 0)
    output, reasoning = counts.get("output", 0), counts.get("reasoning_output", 0)
    plain = counts.get("input", 0) - cached - written
    if plain < 0 or reasoning > output:
        return None
    return {
        "input": plain,
        "cached_input": cached,
        "cache_write": written,
        "output": output,
        "reasoning_output": reasoning,
    }


def _estimate(model: str | None, tokens: dict[str, int]) -> int | None:
    """Price a turn here, because its size says nothing about its single requests."""
    try:
        from ai_usage_dashboard.pricing import estimate_micro_usd
    except ImportError:  # A separate companion leaves the price to the dashboard.
        return None
    return estimate_micro_usd(model, tokens, combined=True)


class CodexMetrics:
    def __init__(self, state: State, clock_ms: Callable[[], int]) -> None:
        self.state = state
        self.clock_ms = clock_ms

    def ingest_metrics(self, payload: object, remote: bool = False) -> None:
        """Commit one export, from another computer if remote. Raise if it cannot be stored."""
        now = self.clock_ms()
        turns = extract_turns(payload)
        with self.state.transaction():
            records: list[dict] = []
            for model, end, identity, counts in sorted(turns, key=lambda item: item[1]):
                tokens = _categories(counts)
                observed = end // 1_000_000
                if tokens is None or observed > now + MAX_FUTURE_MS:
                    self.state.bump("inconsistent")
                    continue
                digest = self.state.hash("codex-metric", identity)
                if not any(tokens.values()) or not self.state.first_sight(digest):
                    continue
                cost = _estimate(model, tokens)
                records += self.state.add_usage(
                    digest, model, tokens, observed, observed, cost, cost is not None
                )
            if remote and turns:
                records.append({"type": "report", "observed_at_ms": now})
            self.state.enqueue("codex", records)
