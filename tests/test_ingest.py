import io
import sqlite3
import unittest

from test_support import GAP, HOUR, NOW, DatabaseCase, batch, counter, heartbeat
from ai_usage_dashboard import ingest

CANARY = "CANARY-9f31"
T0 = NOW - HOUR


class CounterRuleTests(DatabaseCase):
    def test_first_sample_without_epoch_is_baseline_and_partial(self):
        self.send(heartbeat(T0), counter(T0 + 10, 500))
        self.assertEqual(self.counted(), 0)
        self.assertEqual(self.conn.execute("SELECT uncounted FROM usage_event").fetchone()[0], 1)
        self.send(counter(T0 + 20, 530))
        self.assertEqual(self.counted(), 30)

    def test_first_sample_epoch_relative_to_coverage(self):
        self.send(heartbeat(T0), counter(T0 + 10, 100, epoch_ms=T0))
        self.assertEqual(self.counted(), 100)
        self.send(counter(T0 + 20, 100, epoch_ms=T0 - 1, session="b" * 64))
        self.assertEqual(self.counted(), 100)

    def test_first_sample_after_coverage_lapsed_is_baseline(self):
        self.send(heartbeat(T0))
        self.send(counter(T0 + GAP + 1, 100, epoch_ms=T0 + 1))
        self.assertEqual(self.counted(), 0)

    def test_duplicate_batch_replay(self):
        records = (heartbeat(T0), counter(T0 + 10, 100, epoch_ms=T0))
        first = self.send(*records)
        second = self.send(*records)
        self.assertEqual((first.accepted, first.duplicates), (2, 0))
        self.assertEqual((second.accepted, second.duplicates), (0, 2))
        self.assertEqual(self.counted(), 100)

    def test_reordered_samples(self):
        self.send(heartbeat(T0), counter(T0 + 30, 300, epoch_ms=T0))
        ack = self.send(counter(T0 + 20, 200, epoch_ms=T0))
        self.assertEqual(ack.duplicates, 1)
        self.assertEqual(self.counted(), 300)

    def test_reordered_within_one_batch(self):
        self.send(
            heartbeat(T0),
            counter(T0 + 30, 300, epoch_ms=T0),
            counter(T0 + 20, 200, epoch_ms=T0),
        )
        self.assertEqual(self.counted(), 300)

    def test_decrease_without_epoch_starts_new_counter(self):
        self.send(counter(T0, 100))
        self.send(counter(T0 + 10, 40))
        self.assertEqual(self.counted(), 40)
        self.send(counter(T0 + 20, 50))
        self.assertEqual(self.counted(), 50)

    def test_decrease_within_declared_epoch_is_ignored(self):
        self.send(heartbeat(T0), counter(T0 + 10, 100, epoch_ms=T0))
        self.send(counter(T0 + 20, 40, epoch_ms=T0))
        self.send(counter(T0 + 30, 110, epoch_ms=T0))
        self.assertEqual(self.counted(), 110)

    def test_new_epoch_higher_than_old_value(self):
        self.send(heartbeat(T0), counter(T0 + 10, 100, epoch_ms=T0))
        self.send(counter(T0 + 30, 150, epoch_ms=T0 + 20))
        self.assertEqual(self.counted(), 250)
        ack = self.send(counter(T0 + 40, 999, epoch_ms=T0))
        self.assertEqual(ack.duplicates, 1)

    def test_overlapping_new_epoch_counts_only_increase(self):
        self.send(heartbeat(T0), counter(T0 + 10, 100, epoch_ms=T0))
        self.send(counter(T0 + 30, 120, epoch_ms=T0 + 1))
        self.assertEqual(self.counted(), 120)

    def test_cumulative_cost(self):
        self.send(heartbeat(T0), counter(T0 + 10, 100, epoch_ms=T0, cost_micro_usd=7))
        self.send(counter(T0 + 20, 200, epoch_ms=T0, cost_micro_usd=10))
        total = self.conn.execute("SELECT SUM(cost_micro_usd) FROM usage_event").fetchone()[0]
        self.assertEqual(total, 10)


class ValidationTests(DatabaseCase):
    def rejected(self, data):
        with self.assertRaises(ingest.IngestError) as caught:
            ingest.ingest_batch(self.conn, io.BytesIO(data), NOW, GAP)
        for table in ("coverage", "usage_event", "counter_checkpoint", "quota_observation"):
            count = self.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            self.assertEqual(count, 0, table)
        return str(caught.exception)

    def test_unknown_fields_and_values_are_not_echoed(self):
        quota = {"type": "quota", "limit_id": "w", "observed_at_ms": T0, "percent_used": 1}
        cases = [
            counter(T0, 1) | {CANARY: 1},
            counter(T0, 1) | {"prompt": CANARY},
            counter(T0, 1, session=CANARY),
            counter(T0, 1, category=CANARY),
            counter(T0, 1, source=CANARY),
            counter(T0, CANARY),
            {"type": CANARY},
            quota | {"limit_id": CANARY + "/x"},
            heartbeat(CANARY),
        ]
        for record in cases:
            with self.subTest(record=sorted(record)):
                self.assertNotIn(CANARY, self.rejected(batch(record)))
        self.assertNotIn(CANARY, self.rejected(batch() + CANARY.encode()))

    def test_invalid_values(self):
        quota = {"type": "quota", "limit_id": "w", "observed_at_ms": T0, "percent_used": 1}
        cases = [
            counter(T0, -1),
            counter(T0, True),
            counter(T0, 1.5),
            counter(T0, 1, session="A" * 64),
            counter(T0, 1, epoch_ms=T0 + 1),
            heartbeat(NOW + 300_001),
            quota | {"percent_used": 101},
            quota | {"percent_used": -1},
        ]
        for record in cases:
            with self.subTest(record=record):
                self.rejected(batch(record))

    def test_non_finite_and_duplicate_keys(self):
        for line in (
            b'{"type":"quota","limit_id":"w","observed_at_ms":1,"percent_used":NaN}',
            b'{"type":"quota","limit_id":"w","observed_at_ms":1,"percent_used":1e999}',
            b'{"type":"heartbeat","observed_at_ms":1,"observed_at_ms":2}',
            b"[" * 4000,
            b"\xff",
        ):
            with self.subTest(line=line[:30]):
                self.rejected(batch() + line + b"\n")

    def test_future_tolerance_boundary(self):
        self.assertEqual(self.send(heartbeat(NOW + 300_000)).accepted, 1)

    def test_bad_last_line_stores_nothing(self):
        self.rejected(batch(heartbeat(T0), counter(T0, 1)) + b"not json\n")

    def test_database_failure_rolls_back_whole_batch(self):
        self.conn.execute(
            "CREATE TEMP TRIGGER fail BEFORE INSERT ON counter_checkpoint "
            "BEGIN SELECT RAISE(ABORT, 'synthetic failure'); END"
        )
        with self.assertRaises(sqlite3.DatabaseError):
            self.send(heartbeat(T0), counter(T0 + 10, 100, epoch_ms=T0))
        for table in ("coverage", "usage_event"):
            count = self.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            self.assertEqual(count, 0, table)

    def test_line_limit(self):
        self.assertIn("line too long", self.rejected(batch() + b" " * 4097 + b"\n"))
        padded = b'{"type":"heartbeat","observed_at_ms":1}'.ljust(4096) + b"\n"
        ack = ingest.ingest_batch(self.conn, io.BytesIO(batch() + padded), NOW, GAP)
        self.assertEqual(ack.accepted, 1)

    def test_total_size_limit(self):
        line = b'{"type":"heartbeat","observed_at_ms":1}'.ljust(4000) + b"\n"
        self.assertIn("batch too large", self.rejected(batch() + line * 270))

    def test_row_limit(self):
        data = batch(*[heartbeat(T0)] * (ingest.MAX_RECORDS + 1))
        self.assertIn("too many records", self.rejected(data))

    def test_string_length_limits(self):
        self.rejected(batch(counter(T0, 1, model="m" * 129)))
        self.rejected(batch(source="s" * 65))

    def test_header(self):
        self.rejected(b"")
        self.rejected(batch().replace(b'"schema_version": 1', b'"schema_version": 2'))
        self.rejected(batch(source="litellm"))

    def test_source_keeps_its_provider(self):
        self.send(heartbeat(T0))
        with self.assertRaises(ingest.IngestError):
            self.send(heartbeat(T0 + 1), provider="other-provider")


if __name__ == "__main__":
    unittest.main()
