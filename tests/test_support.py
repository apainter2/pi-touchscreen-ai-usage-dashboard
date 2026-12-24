"""Synthetic helpers shared by the tests."""

from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from ai_usage_dashboard import ingest, storage  # noqa: E402

HOUR = 3_600_000
NOW = 1_800_000_000_000
GAP = 300_000
SESSION = "a" * 64


def heartbeat(at):
    return {"type": "heartbeat", "observed_at_ms": at}


def counter(at, value, **extra):
    record = {
        "type": "counter",
        "session": SESSION,
        "sequence": at,
        "observed_at_ms": at,
        "model": "example-model",
        "category": "input",
        "value": value,
    }
    return record | extra


def batch(*records, source="example-source", provider="example-provider"):
    header = {"schema_version": 1, "source": source, "provider": provider, "batch_id": "b1"}
    return b"".join(json.dumps(item).encode() + b"\n" for item in (header, *records))


class DatabaseCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "usage.sqlite3"
        self.conn = self.open()

    def open(self):
        conn = storage.connect(self.path)
        self.addCleanup(conn.close)
        return conn

    def send(self, *records, now=NOW, **header):
        return ingest.ingest_batch(self.conn, io.BytesIO(batch(*records, **header)), now, GAP)

    def cover(self, start, end, source="example-source", provider="example-provider"):
        for at in [*range(start, end, GAP), end]:
            storage.record_heartbeat(self.conn, source, provider, at, GAP)

    def counted(self):
        return self.conn.execute("SELECT COALESCE(SUM(tokens), 0) FROM usage_event").fetchone()[0]
