import io
import tempfile
import threading
import unittest
from pathlib import Path

from test_support import GAP, HOUR, NOW, DatabaseCase, batch, counter, heartbeat
from ai_usage_dashboard import ingest, storage
from ai_usage_dashboard.config import ConfigError, DisplayConfig

DAY = 24 * HOUR
TABLES = {
    "usage_event",
    "counter_checkpoint",
    "quota_observation",
    "gateway_request",
    "coverage",
    "manual_value",
    "setting",
}


class StorageTests(DatabaseCase):
    def test_schema_and_pragmas(self):
        names = {
            row[0] for row in self.conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        self.assertEqual(names, TABLES)
        self.assertEqual(self.conn.execute("PRAGMA journal_mode").fetchone()[0], "wal")
        self.assertEqual(self.conn.execute("PRAGMA foreign_keys").fetchone()[0], 1)
        self.assertEqual(self.conn.execute("PRAGMA busy_timeout").fetchone()[0], 5000)
        self.open()  # Migrating again is harmless.

    def test_newer_schema_is_refused(self):
        self.conn.execute("PRAGMA user_version = 99")
        with self.assertRaises(RuntimeError):
            storage.connect(self.path)

    def test_coverage_merges_and_splits(self):
        for at in (NOW, NOW + GAP, NOW + 3 * GAP):
            storage.record_heartbeat(self.conn, "s", "p", at, GAP)
        rows = self.conn.execute("SELECT start_ms, last_heartbeat_ms FROM coverage ORDER BY 1")
        self.assertEqual(
            [tuple(row) for row in rows], [(NOW, NOW + GAP), (NOW + 3 * GAP, NOW + 3 * GAP)]
        )
        storage.record_heartbeat(self.conn, "s", "p", NOW + 2 * GAP, GAP)
        rows = self.conn.execute("SELECT start_ms, last_heartbeat_ms FROM coverage").fetchall()
        self.assertEqual([tuple(row) for row in rows], [(NOW, NOW + 3 * GAP)])

    def test_display_settings_precedence(self):
        defaults = DisplayConfig()
        self.assertEqual(storage.get_display_settings(self.conn, defaults), defaults)
        storage.set_display_settings(self.conn, {"dim_percent": 40}, defaults, NOW)
        self.assertEqual(storage.get_display_settings(self.conn, defaults).dim_percent, 40)
        with self.assertRaises(ConfigError):
            storage.set_display_settings(
                self.conn, {"dim_percent": 50, "off_after_minutes": 10}, defaults, NOW
            )
        self.assertEqual(storage.get_display_settings(self.conn, defaults).dim_percent, 40)
        storage.clear_display_settings(self.conn)
        self.assertEqual(storage.get_display_settings(self.conn, defaults), defaults)
        with self.assertRaises(ValueError):
            storage.set_setting(self.conn, "display", {}, NOW)

    def test_generic_setting_precedence(self):
        self.assertEqual(storage.get_setting(self.conn, "window", 24), 24)
        storage.set_setting(self.conn, "window", 120, NOW)
        self.assertEqual(storage.get_setting(self.conn, "window", 24), 120)
        storage.clear_setting(self.conn, "window")
        self.assertEqual(storage.get_setting(self.conn, "window", 24), 24)

    def test_pruning(self):
        old = NOW - 40 * DAY
        quota = {"type": "quota", "limit_id": "weekly", "percent_used": 5}
        self.send(heartbeat(old - 2 * DAY), now=old)
        self.send(
            heartbeat(old),
            counter(old, 10, epoch_ms=old),
            quota | {"observed_at_ms": old - 1},
            quota | {"observed_at_ms": old},
            now=old,
        )
        storage.set_manual_value(self.conn, "example-provider", "balance", "1", old)
        storage.set_setting(self.conn, "window", 120, old)
        storage.upsert_gateway_requests(
            self.conn, "g", "key", "k", [storage.GatewayRecord("r1", old)], old
        )
        storage.prune(self.conn, NOW, 30)

        def count(table):
            return self.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]

        self.assertEqual(count("usage_event"), 0)
        self.assertEqual(count("gateway_request"), 0)
        self.assertEqual(count("counter_checkpoint"), 1)
        self.assertEqual(count("quota_observation"), 1)
        self.assertEqual(count("coverage"), 1)
        self.assertEqual(count("manual_value"), 1)
        self.assertEqual(count("setting"), 1)
        with self.assertRaises(ValueError):
            storage.prune(self.conn, NOW, 4)

    def test_gateway_upsert_replaces(self):
        for spend in ("0.5", "0.75"):
            record = storage.GatewayRecord("r1", NOW, spend_usd=spend)
            storage.upsert_gateway_requests(self.conn, "g", "key", "k", [record], NOW)
        rows = self.conn.execute("SELECT spend_usd FROM gateway_request").fetchall()
        self.assertEqual([row[0] for row in rows], ["0.75"])


class ConcurrencyTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "usage.sqlite3"

    def run_pair(self, work):
        errors = []
        barrier = threading.Barrier(2)

        def run(index):
            try:
                barrier.wait()
                work(index)
            except Exception as error:  # Reported in the main thread.
                errors.append(error)

        threads = [threading.Thread(target=run, args=(index,)) for index in (0, 1)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30)
        self.assertEqual(errors, [])

    def test_concurrent_migration_start(self):
        self.run_pair(lambda _: storage.connect(self.path).close())

    def test_concurrent_writers(self):
        storage.connect(self.path).close()

        def write(index):
            conn = storage.connect(self.path)
            try:
                for step in range(25):
                    data = batch(heartbeat(NOW - step * 1000), source=f"source-{index}")
                    ingest.ingest_batch(conn, io.BytesIO(data), NOW, GAP)
            finally:
                conn.close()

        self.run_pair(write)
        conn = storage.connect(self.path)
        self.addCleanup(conn.close)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM coverage").fetchone()[0], 2)


class ConnectionLockTests(unittest.TestCase):
    def test_connect_needs_no_write_lock_when_schema_is_current(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "usage.sqlite3"
            writer = storage.connect(path)
            writer.execute("BEGIN IMMEDIATE")
            try:
                storage.connect(path, busy_timeout_ms=50).close()
            finally:
                writer.execute("ROLLBACK")
                writer.close()


if __name__ == "__main__":
    unittest.main()
