#!/usr/bin/env python3
"""Serve the real page with synthetic data and a fixed clock.

This is for documentation and layout checks only. All values are invented and
the database is temporary. Scenarios: online, offline, reset, many, stale, empty.
"""

import argparse
import dataclasses
import io
import json
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from ai_usage_dashboard import currency, storage  # noqa: E402
from ai_usage_dashboard.config import CollectorTimes, Config, CurrencyConfig, LiteLLMConfig, ServerConfig, StorageConfig  # noqa: E402
from ai_usage_dashboard.gateway import GatewayPoller  # noqa: E402
from ai_usage_dashboard.ingest import ingest_batch  # noqa: E402
from ai_usage_dashboard.server import DashboardServer  # noqa: E402

HOUR = 3_600_000
NOW = int(datetime(2030, 1, 9, 14, 30, tzinfo=UTC).timestamp() * 1000)
MODELS = {
    "codex": [("gpt-6-sol", 5), ("gpt-6-luna", 9), ("gpt-6-astra", 1)],
    "claude": [("claude-opus-5-6", 3), ("claude-sonnet-5-6", 6), ("claude-haiku-5-5", 8)],
}


def batch(conn, provider, records, now):
    lines = [{"schema_version": 1, "source": f"example-{provider}", "provider": provider, "batch_id": "demo"}]
    text = "\n".join(json.dumps(item) for item in lines + records).encode()
    ingest_batch(conn, io.BytesIO(text), now, 300_000)


def seed(conn, scenario, now):
    observed = now - (3 * HOUR if scenario == "stale" else 60_000)
    storage.record_coverage(conn, "example-codex", "codex", now - 130 * HOUR, observed, 300_000)
    storage.record_coverage(conn, "example-claude", "claude", now - 130 * HOUR, observed, 300_000)
    limits = {"codex": ((68, 1.5), (42, 89.5)), "claude": ((84, 0.5), (56, 41.5))}
    for number, (provider, models) in enumerate(MODELS.items()):
        records = []
        for (percent, left), (name, seconds) in zip(
            limits[provider], (("five_hour", 18_000), ("weekly", 604_800))
        ):
            resets = now + int(left * HOUR)
            if scenario == "reset" and provider == "claude" and name == "five_hour":
                percent, resets = 0, now + 5 * HOUR - 60_000
            records.append(
                {"type": "quota", "limit_id": name, "observed_at_ms": observed, "percent_used": percent,
                 "window_seconds": seconds, "resets_at_ms": resets, "plan": "plus" if number == 0 else "pro"}
            )
        records.append({"type": "report", "observed_at_ms": observed - number * 25 * 60_000})
        if provider == "codex":
            for field, value in (("credits", "125"), ("saved_resets", "2")):
                records.append({"type": "balance", "field": field, "observed_at_ms": observed, "value": value})
        shown = models if scenario == "many" else models[:2]
        for index, (model, weight) in enumerate(shown):
            session = f"{number * 10 + index + 1:064x}"
            totals = dict.fromkeys(("input", "cached_input", "cache_write", "output"), 0)
            for step in range(118):
                at = now - (118 - step) * HOUR
                scale = weight * (1 + (step * 7 + index * 3) % 11)
                for category, size in zip(totals, (310, 1450, 90 if number else 0, 120)):
                    totals[category] += scale * size
                    records.append(
                        {"type": "counter", "session": session, "sequence": step, "observed_at_ms": at,
                         "epoch_ms": now - 119 * HOUR, "category": category, "value": totals[category], "model": model}
                    )
        batch(conn, provider, records, now)
    storage.set_manual_value(conn, "claude", "credits", "$8.50" if scenario == "dollars" else "£8.50", now - HOUR)


def transport(scenario, now):
    def fetch(url, headers, timeout, limit):
        parts = urlsplit(url)
        if scenario == "offline":
            raise TimeoutError
        if parts.path.endswith("/health/readiness"):
            return 200, b'{"status": "healthy"}'
        page = int(parse_qs(parts.query)["page"][0])
        names = ["example-large", "example-small"]
        if scenario == "many":
            names += ["example-provider/very-long-model-name-instruct", "example-tiny"]
        rows = [
            {"request_id": f"r{index}",
             "startTime": datetime.fromtimestamp((now - index * 17 * 60_000 - 1000) / 1000, UTC).isoformat(),
             "model": names[index % len(names)], "prompt_tokens": 1800 + index % 7 * 140,
             "completion_tokens": 300 + index % 5 * 60, "total_tokens": 2100 + index % 7 * 140 + index % 5 * 60,
             "spend": (0.004 + index % 13 * 0.0011) * (200 if scenario == "pounds" else 1)}
            for index in range(420)
        ]
        size = 200
        body = {"data": rows[(page - 1) * size : page * size], "total_pages": 3, "total_is_capped": False}
        return 200, json.dumps(body).encode()

    return fetch


def build(scenario, port, folder):
    path = str(Path(folder) / "demo.sqlite3")
    key = Path(folder) / "example.key"
    key.write_text("example")
    key.chmod(0o600)
    config = dataclasses.replace(
        Config(),
        server=ServerConfig(port=port),
        storage=StorageConfig(database=path),
        collector=CollectorTimes(300, 60),
        litellm=LiteLLMConfig(base_url="https://gateway.example.invalid", scope_id="example", credential_file=str(key)),
    )
    conn = storage.connect(path)
    if scenario != "dollars":
        config = dataclasses.replace(config, currency=CurrencyConfig("GBP"))
        storage.set_setting(conn, currency.SETTING, {"code": "GBP", "rate": "0.750000", "date": "2030-01-09"}, NOW)
    if scenario != "empty":
        seed(conn, scenario, NOW)
    conn.close()
    poller = GatewayPoller(config.litellm, path, transport=transport(scenario, NOW), clock_ms=lambda: NOW)
    poller.check_readiness()
    if scenario != "offline":
        poller.poll_spend()
    return DashboardServer(
        config, poller, lambda client, server: True, clock_ms=lambda: NOW,
        display_state=lambda: {"state": "normal", "brightness_percent": 100},
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scenario", default="online", choices=("online", "offline", "reset", "many", "stale", "empty", "pounds", "dollars"))
    parser.add_argument("--port", type=int, default=8790)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as folder:
        build(args.scenario, args.port, folder).serve_forever()


if __name__ == "__main__":
    main()
