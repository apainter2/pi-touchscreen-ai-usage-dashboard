import unittest
from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from test_support import GAP, HOUR, NOW, DatabaseCase, counter, heartbeat
from ai_usage_dashboard import storage, windows

PROVIDER = "example-provider"
START = NOW - 24 * HOUR


class UsageWindowTests(DatabaseCase):
    def event(self, at, tokens=1, category="input", uncounted=0, cost=None):
        self.conn.execute(
            "INSERT INTO usage_event VALUES (?, ?, 0, ?, 'm', ?, ?, ?, ?, ?, ?, ?)",
            ("example-source", "a" * 64, at, category, PROVIDER, tokens, cost, uncounted, at, at),
        )

    def usage(self, now=NOW, hours=24):
        return windows.aggregate_usage(self.conn, now, hours, GAP)

    def test_boundaries_to_the_millisecond(self):
        for at, tokens in ((START, 1), (START + 1, 10), (NOW, 100), (NOW + 1, 1000)):
            self.event(at, tokens)
        self.assertEqual(self.usage().overall.total_tokens, 110)
        self.assertEqual(self.usage(hours=120).overall.total_tokens, 111)
        with self.assertRaises(ValueError):
            self.usage(hours=48)

    def test_dst_changes_do_not_alter_window_length(self):
        zone = ZoneInfo("Europe/London")
        for day in ((2026, 10, 25), (2027, 3, 28)):
            with self.subTest(day=day):
                now = int(datetime(*day, 12, tzinfo=zone).timestamp() * 1000)
                self.conn.execute("DELETE FROM usage_event")
                self.event(now - 24 * HOUR, 1)
                self.event(now - 24 * HOUR + 1, 10)
                summary = self.usage(now=now)
                self.assertEqual(summary.end_ms - summary.start_ms, 24 * HOUR)
                self.assertEqual(summary.overall.total_tokens, 10)

    def test_reasoning_is_excluded_from_total(self):
        self.event(NOW - 2, 100, "output")
        self.event(NOW - 1, 40, "reasoning_output")
        totals = self.usage().overall
        self.assertEqual(totals.total_tokens, 100)
        self.assertEqual(totals.tokens["reasoning_output"], 40)

    def test_zero_versus_null(self):
        empty = windows.aggregate_usage(self.conn, NOW, 24, GAP, [PROVIDER])
        self.assertEqual(empty.overall.coverage, "none")
        self.assertIsNone(empty.overall.total_tokens)
        self.assertIsNone(empty.providers[0].totals.tokens)
        self.cover(START, NOW)
        observed = self.usage()
        self.assertEqual(observed.overall.coverage, "complete")
        self.assertEqual(observed.overall.total_tokens, 0)
        self.assertIsNone(observed.overall.reported_cost_micro_usd)

    def test_gap_and_late_backlog(self):
        self.cover(START, NOW - 3 * HOUR)
        self.cover(NOW - HOUR, NOW)
        self.assertEqual(self.usage().overall.coverage, "partial")
        self.cover(NOW - 3 * HOUR, NOW - 2 * HOUR)
        self.assertEqual(self.usage().overall.coverage, "partial")
        self.cover(NOW - 2 * HOUR, NOW - HOUR)
        self.assertEqual(self.usage().overall.coverage, "complete")

    def test_one_missing_source_makes_provider_partial(self):
        self.cover(START, NOW)
        self.cover(START - 2 * HOUR, START + 1, source="second-source")
        self.assertEqual(self.usage().overall.coverage, "partial")

    def test_a_source_that_stopped_before_the_window_does_not_count(self):
        self.cover(START - 2 * HOUR, START, source="replaced-source")
        self.assertEqual(self.usage().overall.coverage, "none")
        self.cover(START, NOW)
        self.assertEqual(self.usage().overall.coverage, "complete")
        self.assertEqual(self.usage(hours=120).overall.coverage, "partial")

    def test_uncounted_baseline_marks_partial(self):
        self.cover(START, NOW)
        self.send(counter(NOW - 10, 500))
        summary = self.usage()
        self.assertEqual(summary.overall.coverage, "partial")
        self.assertEqual(summary.overall.total_tokens, 0)
        self.assertEqual(summary.overall.event_count, 0)

    def test_models_and_cost(self):
        self.send(
            heartbeat(NOW - 100),
            counter(NOW - 50, 100, epoch_ms=NOW - 100, cost_micro_usd=25),
            counter(NOW - 50, 5, epoch_ms=NOW - 100, category="output"),
            counter(NOW - 40, 7, epoch_ms=NOW - 100, model=None),
        )
        provider = self.usage().providers[0]
        self.assertEqual([row.model for row in provider.models], [None, "example-model"])
        self.assertEqual(provider.totals.total_tokens, 112)
        self.assertEqual(provider.totals.reported_cost_micro_usd, 25)
        self.assertEqual(provider.totals.event_count, 2)
        self.assertTrue(provider.totals.cost_partial)


class GatewayWindowTests(DatabaseCase):
    def put(self, *records):
        storage.upsert_gateway_requests(self.conn, "g", "key", "k", records, NOW)

    def summary(self):
        return windows.aggregate_gateway(self.conn, NOW, 24, GAP, "g", "key", "k")

    def test_none_and_zero(self):
        self.assertEqual(self.summary().coverage, "none")
        self.assertIsNone(self.summary().spend_usd)
        self.assertIsNone(self.summary().requests)
        self.cover(START, NOW, source="litellm", provider="litellm")
        summary = self.summary()
        self.assertEqual((summary.spend_usd, summary.tokens, summary.requests), (0, 0, 0))
        self.assertIsNone(summary.average_cost_usd)
        self.assertEqual(len(summary.spend_series), 16)
        self.assertEqual(windows.aggregate_usage(self.conn, NOW, 24, GAP).providers, ())

    def test_nulls_average_and_series(self):
        record = storage.GatewayRecord
        self.put(
            record("r1", START + 1, "m1", total_tokens=10, spend_usd=Decimal("0.0000001")),
            record("r2", NOW, "m1", 3, 4, None, Decimal("0.2")),
            record("r3", NOW - 1, "m2"),
        )
        summary = self.summary()
        self.assertTrue(summary.partial)
        self.assertEqual(summary.spend_usd, Decimal("0.2000001"))
        self.assertEqual(summary.tokens, 17)
        self.assertEqual(summary.requests, 3)
        self.assertEqual(summary.average_cost_usd, Decimal("0.2000001") / 3)
        self.assertEqual(summary.spend_series[0], Decimal("0.0000001"))
        self.assertEqual(summary.spend_series[15], Decimal("0.2"))
        self.assertIsNone(summary.models[1].spend_usd)
        self.assertIsNone(summary.models[1].tokens)


class MarkerTests(unittest.TestCase):
    def test_clamping(self):
        cases = [
            ((0, 100, 100), (0.0, False)),
            ((50, 100, 100), (50.0, False)),
            ((0, 500, 100), (0.0, False)),
            ((100, 100, 100), (100.0, True)),
            ((900, 100, 100), (100.0, True)),
            ((50, None, 100), (None, False)),
            ((50, 100, None), (None, False)),
            ((150, 100, None), (None, True)),
        ]
        for arguments, expected in cases:
            with self.subTest(arguments=arguments):
                marker = windows.elapsed_marker(*arguments)
                self.assertEqual((marker.percent, marker.awaiting_update), expected)


if __name__ == "__main__":
    unittest.main()
