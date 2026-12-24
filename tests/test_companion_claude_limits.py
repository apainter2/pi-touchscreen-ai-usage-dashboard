"""Claude allowance reads, with a fake Claude Code program."""

import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "companion"))

from ai_usage_companion import claude_limits  # noqa: E402

NOW = 1_893_500_000_000
REPORT = {
    "session": {"total_cost_usd": 0},
    "rate_limits": {
        "limits": [
            {"kind": "session", "percent": 29, "resets_at": "2030-01-01T14:00:00+00:00"},
            {"kind": "weekly_scoped", "percent": 80, "resets_at": None},
            {"kind": "weekly_all", "percent": 23.5, "resets_at": None},
        ]
    },
}


class ClaudeLimitsTests(unittest.TestCase):
    def program(self, body: str) -> str:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = os.path.join(folder.name, "claude")
        Path(path).write_text(f"#!{sys.executable}\n{body}\n")
        os.chmod(path, 0o755)
        return path

    def test_reads_only_the_account_windows(self):
        message = json.dumps({"type": "assistant", "usage_report": REPORT})
        body = (
            "import os, sys\n"
            "assert sys.argv[1:3] == ['-p', '/usage']\n"
            "assert os.environ['CLAUDE_CODE_ENABLE_TELEMETRY'] == '0'\n"
            f"print('noise'); print({message!r})"
        )
        report = claude_limits.read_usage_report(self.program(body))
        records = claude_limits.records_from(report, NOW, "pro")
        self.assertEqual(
            [(r["limit_id"], r["percent_used"], r["window_seconds"]) for r in records],
            [("five_hour", 29, 18_000), ("seven_day", 23.5, 604_800)],
        )
        self.assertEqual(records[0]["resets_at_ms"], 1_893_506_400_000)
        self.assertIsNone(records[1]["resets_at_ms"])

    def test_failures_give_no_reading(self):
        self.assertIsNone(claude_limits.read_usage_report("/nonexistent/claude"))
        self.assertIsNone(claude_limits.read_usage_report(self.program("print('{}')")))
        started = time.monotonic()
        slow = self.program("import time; time.sleep(30)")
        self.assertIsNone(claude_limits.read_usage_report(slow, timeout=0.5))
        self.assertLess(time.monotonic() - started, 5)

    def test_unexpected_shapes_are_ignored(self):
        for limits in (None, [], {"limits": None}, {"limits": [1, {"kind": []}, {"kind": "session"}]}):
            self.assertEqual(claude_limits.records_from({"rate_limits": limits}, NOW, None), [])


if __name__ == "__main__":
    unittest.main()
