import json
import unittest

from test_companion_codex import CANARIES, MINUTE, CompanionCase

from ai_usage_companion.codex_metrics import CodexMetrics
from ai_usage_dashboard import storage


def turn(end, model="gpt-6-sol", name="codex.turn.token_usage", temporality=1, **counts):
    points = []
    for kind, value in counts.items():
        attributes = {
            "token_type": kind,
            "model": model,
            "originator": "codex_desktop",
            "extra": CANARIES[0],
        }
        points.append(
            {
                "startTimeUnixNano": str((end - 10_000) * 1_000_000),
                "timeUnixNano": str(end * 1_000_000),
                "count": "1",
                "sum": float(value),
                "attributes": [
                    {"key": k, "value": {"stringValue": v}} for k, v in attributes.items()
                ],
            }
        )
    histogram = {"aggregationTemporality": temporality, "dataPoints": points}
    metric = {"name": name, "histogram": histogram}
    return {"resourceMetrics": [{"scopeMetrics": [{"metrics": [metric]}]}]}


class CodexMetricsTests(CompanionCase):
    def setUp(self):
        super().setUp()
        self.metrics = CodexMetrics(self.state, lambda: self.now)
        self.scan_and_send()
        self.now += MINUTE
        self.server.now = self.now

    def rows(self):
        self.scan_and_send()
        return {
            row["category"]: (row["tokens"], row["cost_micro_usd"], row["uncounted"])
            for row in self.server.conn.execute("SELECT * FROM usage_event")
        }

    def test_turn_is_split_priced_and_counted_once(self):
        payload = turn(
            self.now,
            total=1_010_000,
            input=1_000_000,
            cached_input=900_000,
            cache_write_input=0,
            output=10_000,
            reasoning_output=4_000,
        )
        self.metrics.ingest_metrics(payload)
        self.metrics.ingest_metrics(payload)
        # Standard rates: 100000 * 2 + 900000 * 0.20 + 10000 * 10, not the long ones.
        self.assertEqual(
            self.rows(),
            {
                "input": (100_000, None, 0),
                "cached_input": (900_000, None, 0),
                "output": (10_000, 480_000, 0),
                "reasoning_output": (4_000, None, 0),
            },
        )

    def test_other_and_inconsistent_samples_are_left_out(self):
        for payload in (
            turn(self.now, name="codex.turn.v2.token_usage", input=5),
            turn(self.now, temporality=2, input=5),
            turn(self.now, input=5, cached_input=6),
            turn(self.now, input=0, output=0),
            turn(self.now + 3_600_000, input=5),
            {"resourceMetrics": [None, {"scopeMetrics": 1}]},
            [],
        ):
            self.metrics.ingest_metrics(payload)
        self.assertEqual(self.rows(), {})
        self.assertEqual(self.state.get("inconsistent"), 2)

    def test_unpriced_model_keeps_its_tokens(self):
        self.metrics.ingest_metrics(turn(self.now, model="example-model", input=5, output=2))
        self.assertEqual(self.rows(), {"input": (5, None, 0), "output": (2, None, 0)})

    def test_a_turn_from_another_computer_counts_as_a_report(self):
        def last():
            self.scan_and_send()
            return storage.last_report(self.server.conn, "codex")

        self.metrics.ingest_metrics(turn(self.now, input=5))
        self.metrics.ingest_metrics({}, True)
        self.assertIsNone(last())
        self.metrics.ingest_metrics(turn(self.now, input=6), True)
        self.assertEqual(last(), self.now)

    def test_other_attributes_are_not_stored(self):
        self.metrics.ingest_metrics(turn(self.now, input=5))
        stored = b"".join(p.read_bytes() for p in (self.root / "state").iterdir())
        self.assertNotIn(CANARIES[0].encode(), stored)
        self.assertNotIn(b"codex_desktop", stored + json.dumps(self.rows()).encode())


if __name__ == "__main__":
    unittest.main()
