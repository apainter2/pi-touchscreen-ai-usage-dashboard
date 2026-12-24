"""Estimate the list price of one request from the versioned price table.

A price in USD per million tokens equals a price in micro-USD per token. The
categories are disjoint. Reasoning output is a subset of output and is never
added.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from decimal import ROUND_HALF_UP, Decimal
from functools import cache
from importlib import resources

CATEGORIES = ("input", "cached_input", "cache_write", "output")

_DATE_SUFFIX = re.compile(r"-\d{8}$")


@cache
def table() -> dict:
    text = (resources.files(__package__) / "pricing.json").read_text(encoding="utf-8")
    return json.loads(text)


def estimate_micro_usd(
    model: str | None, tokens: Mapping[str, int], *, combined: bool = False
) -> int | None:
    """Return the estimate, or None if the model or a used category is unpriced.

    Combined counts cover several requests of unknown size, so the higher rates
    for long requests are left out and the estimate is a lower bound.
    """
    if not model:
        return None
    models = table()["models"]
    entry = models.get(model) or models.get(_DATE_SUFFIX.sub("", model))
    if entry is None:
        return None
    counts = [tokens.get(name, 0) for name in CATEGORIES]
    prompt = sum(counts[:3])
    long = not combined and "long_above" in entry and prompt > entry["long_above"]
    total = Decimal(0)
    for count, rate in zip(counts, entry["long_rates" if long else "rates"]):
        if not count:
            continue
        if rate is None:
            return None
        total += count * Decimal(rate)
    return int(total.quantize(Decimal(1), rounding=ROUND_HALF_UP))
