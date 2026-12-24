import io
import json
import logging
import os
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path

import test_support  # noqa: F401  (adds src to the path)

import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "companion"))

from ai_usage_companion.codex import CodexCollector, parse_line  # noqa: E402
from ai_usage_companion.state import QueueFull, State  # noqa: E402
from ai_usage_companion.transfer import Transfer, build_batch, next_delay  # noqa: E402
from ai_usage_dashboard import ingest, storage, windows  # noqa: E402

NOW = 1_800_000_000_000
MINUTE = 60_000
CANARIES = ("canary-prompt-text", "canary@example.invalid", "/canary/project/path")


def record(at, response="r1", thread="t1", model="example-model", **usage):
    values = {
        "input_tokens": 100,
        "cached_input_tokens": 30,
        "cache_write_input_tokens": 10,
        "output_tokens": 20,
        "reasoning_output_tokens": 5,
    } | usage
    values.setdefault("total_tokens", values["input_tokens"] + values["output_tokens"])
    payload = {"thread_id": thread, "response_id": response, "usage": values}
    if model:
        payload["model"] = model
    stamp = datetime.fromtimestamp(at / 1000, UTC).isoformat().replace("+00:00", "Z")
    item = {"timestamp": stamp, "type": "token_usage_record", "payload": payload}
    return json.dumps(item).encode() + b"\n"


def other():
    item = {"type": "response_item", "payload": {"text": " ".join(CANARIES)}}
    return json.dumps(item).encode() + b"\n"


class Server:
    """The real ingest function behind the SSH runner."""

    def __init__(self, path):
        self.conn = storage.connect(path)
        self.bodies = []
        self.lose_reply = False
        self.now = NOW

    def __call__(self, argv, body, timeout):
        self.bodies.append(body)
        try:
            ack = ingest.ingest_batch(self.conn, io.BytesIO(body), self.now, 300_000)
        except ingest.IngestError as error:
            return 1, b"", f"batch rejected: {error}".encode()
        if self.lose_reply:
            return 255, b"", b"connection closed"
        return 0, json.dumps({"ok": True, "batch_id": ack.batch_id}).encode(), b""


class CompanionCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.sessions = self.root / "sessions" / "2027"
        self.sessions.mkdir(parents=True)
        self.file = self.sessions / "rollout.jsonl"
        self.now = NOW
        self.state = self.open_state()
        self.server = Server(self.root / "server.sqlite3")
        self.addCleanup(self.server.conn.close)

    def open_state(self, **options):
        state = State(str(self.root / "state"), **options)
        self.addCleanup(state.close)
        return state

    def collector(self):
        return CodexCollector(self.state, str(self.root / "sessions"), 5, lambda: self.now)

    def transfer(self):
        return Transfer(
            self.state, "host.example", "/key", 5, lambda: self.now, runner=self.server
        )

    def write(self, *lines, mode="ab"):
        with open(self.file, mode) as handle:
            handle.write(b"".join(lines))
        os.utime(self.file, ns=(self.now * 1_000_000, self.now * 1_000_000))

    def scan_and_send(self):
        self.assertTrue(self.collector().scan())
        self.assertTrue(self.transfer().drain())

    def total(self):
        return self.server.conn.execute(
            "SELECT COALESCE(SUM(tokens), 0) FROM usage_event WHERE category <> 'reasoning_output'"
        ).fetchone()[0]


class CodexTests(CompanionCase):
    def test_subsets_are_subtracted(self):
        row = parse_line(record(NOW))
        self.assertEqual(
            row.tokens,
            {
                "input": 60,
                "cached_input": 30,
                "cache_write": 10,
                "output": 20,
                "reasoning_output": 5,
            },
        )

    def test_inconsistent_rows_are_counted(self):
        self.assertIs(parse_line(record(NOW, cached_input_tokens=200)), False)
        self.assertIs(parse_line(record(NOW, total_tokens=1)), False)
        self.assertIsNone(parse_line(other()))
        self.write(record(NOW - MINUTE, total_tokens=1))
        self.scan_and_send()
        self.assertEqual(self.state.get("inconsistent"), 1)
        self.assertEqual(self.total(), 0)

    def test_backfill_counts_everything_with_complete_coverage(self):
        start = NOW - 5 * 86_400_000
        self.write(
            record(start - MINUTE, "old"),
            record(start + MINUTE, "r1"),
            record(NOW - MINUTE, "r2"),
        )
        self.scan_and_send()
        self.assertEqual(self.total(), 240)
        summary = windows.aggregate_usage(self.server.conn, NOW, 120, 300_000, ("codex",))
        self.assertEqual(summary.providers[0].totals.coverage, windows.COMPLETE)
        self.assertEqual(summary.providers[0].totals.event_count, 2)

    def test_partial_line_waits_and_restart_does_not_double_count(self):
        second = record(NOW - MINUTE, "r2")
        self.write(record(NOW - 2 * MINUTE), second[:40])
        self.scan_and_send()
        self.assertEqual(self.total(), 120)
        self.state = self.open_state()
        self.write(second[40:])
        self.scan_and_send()
        self.assertEqual(self.total(), 240)

    def test_truncation_and_duplicate_response(self):
        self.write(record(NOW - 3 * MINUTE), record(NOW - 2 * MINUTE, "r2"))
        self.scan_and_send()
        self.now += MINUTE
        self.server.now = self.now
        self.write(record(NOW - 3 * MINUTE), mode="wb")
        self.scan_and_send()
        self.assertEqual(self.total(), 240)

    def test_two_models_and_a_missing_model_in_one_thread(self):
        self.write(
            record(NOW - 3 * MINUTE, "r1", model="model-a"),
            record(NOW - 2 * MINUTE, "r2", model="model-b"),
            record(NOW - MINUTE, "r3", model=None),
        )
        self.scan_and_send()
        rows = self.server.conn.execute(
            "SELECT model, SUM(tokens) FROM usage_event WHERE category = 'output' "
            "GROUP BY model ORDER BY model"
        ).fetchall()
        self.assertEqual([tuple(r) for r in rows], [("", 20), ("model-a", 20), ("model-b", 20)])

    def test_gap_is_filled_after_sleep(self):
        self.write(record(NOW - MINUTE))
        self.scan_and_send()
        self.now += 3_600_000
        self.server.now = self.now
        self.write(record(self.now - 30 * MINUTE, "r2", thread="t2"))
        self.scan_and_send()
        self.assertEqual(self.total(), 240)

    def test_canaries_never_leave_the_session_file(self):
        stream = io.StringIO()
        handler = logging.StreamHandler(stream)
        logging.getLogger().addHandler(handler)
        self.addCleanup(logging.getLogger().removeHandler, handler)
        self.write(other(), record(NOW - MINUTE, model=CANARIES[1]))
        self.assertTrue(self.collector().scan())
        stored = b"".join(p.read_bytes() for p in (self.root / "state").iterdir())
        self.assertTrue(self.transfer().drain())
        everything = stored + b"".join(self.server.bodies) + stream.getvalue().encode()
        for text in (*CANARIES, str(self.file), "rollout"):
            self.assertNotIn(text.encode(), everything)

    def test_state_files_are_private(self):
        self.assertEqual((self.root / "state").stat().st_mode & 0o777, 0o700)
        self.assertEqual((self.root / "state" / "state.sqlite3").stat().st_mode & 0o777, 0o600)


class TransferTests(CompanionCase):
    def test_lost_acknowledgement_then_replay(self):
        self.write(record(NOW - MINUTE))
        self.assertTrue(self.collector().scan())
        self.server.lose_reply = True
        self.assertFalse(self.transfer().drain())
        self.assertGreater(self.state.queue_length(), 0)
        self.server.lose_reply = False
        self.assertTrue(self.transfer().drain())
        self.assertEqual(self.state.queue_length(), 0)
        self.assertEqual(self.total(), 120)

    def test_rejected_batch_is_set_aside(self):
        self.state.enqueue("codex", [{"type": "nonsense"}])
        self.assertTrue(self.transfer().drain())
        self.assertEqual(self.state.queue_length(), 0)
        self.assertEqual(self.state.get("rejected"), 1)

    def test_heartbeats_lead_and_batches_are_bounded(self):
        self.state.enqueue("codex", [{"type": "balance"}])
        self.state.enqueue("codex", [{"type": "heartbeat", "observed_at_ms": 1}] * 4500)
        _, body, ids = build_batch(self.state, "codex")
        self.assertEqual(len(ids), 4000)
        self.assertIn(b"heartbeat", body.splitlines()[1])

    def test_full_queue_drops_heartbeats_then_refuses(self):
        self.state = self.open_state(queue_limit=2)
        self.state.enqueue("codex", [{"type": "heartbeat"}, {"type": "counter"}])
        self.state.enqueue("codex", [{"type": "counter"}])
        self.assertEqual(self.state.query("SELECT DISTINCT kind FROM queue"), [("counter",)])
        with self.assertRaises(QueueFull):
            self.state.enqueue("codex", [{"type": "counter"}])
        self.assertEqual(self.state.queue_length(), 2)

    def test_backoff_is_bounded(self):
        self.assertEqual(next_delay(60, 0), 60)
        self.assertEqual(next_delay(60, 1), 120)
        self.assertEqual(next_delay(60, 20), 300)


if __name__ == "__main__":
    unittest.main()
