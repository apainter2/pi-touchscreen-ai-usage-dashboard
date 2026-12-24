import gzip
import http.client
import json
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from test_companion_codex import CANARIES, MINUTE, NOW, CompanionCase

from ai_usage_companion import config, limits
from ai_usage_companion.claude import ClaudeCollector, Receiver, _Handler, statusline
from ai_usage_dashboard import storage

COMPANION = Path(__file__).resolve().parents[1] / "companion"


def point(kind, value, end, start=None, session="s1", model="example-model", **extra):
    attributes = {"session.id": session, "model": model, "user.email": CANARIES[1]} | extra
    if kind:
        attributes["type"] = kind
    number = {"asDouble": value} if isinstance(value, float) else {"asInt": str(value)}
    return number | {
        "startTimeUnixNano": str((start or end - 10_000) * 1_000_000),
        "timeUnixNano": str(end * 1_000_000),
        "attributes": [{"key": k, "value": {"stringValue": v}} for k, v in attributes.items()],
    }


def export(tokens=(), cost=(), temporality=1):
    metrics = [
        {"name": name, "sum": {"aggregationTemporality": temporality, "dataPoints": list(data)}}
        for name, data in (
            ("claude_code.token.usage", tokens),
            ("claude_code.cost.usage", cost),
        )
    ]
    return {"resourceMetrics": [{"scopeMetrics": [{"metrics": metrics}]}]}


class ClaudeTests(CompanionCase):
    def setUp(self):
        super().setUp()
        self.claude = ClaudeCollector(self.state, lambda: self.now, "pro")
        self.claude.start_coverage()

    def advance(self):
        self.now += MINUTE
        self.server.now = self.now

    def send(self):
        self.assertTrue(self.transfer().drain())

    def cost(self):
        return self.server.conn.execute("SELECT SUM(cost_micro_usd) FROM usage_event").fetchone()[0]

    def test_delta_re_export_counts_once(self):
        self.advance()
        payload = export(
            [point("input", 10, self.now), point("cacheRead", 4, self.now)],
            [point(None, 0.5, self.now)],
        )
        self.claude.ingest_metrics(payload)
        self.claude.ingest_metrics(payload)
        self.send()
        self.assertEqual(self.total(), 14)
        self.assertEqual(self.cost(), 500_000)

    def test_points_that_differ_only_in_another_attribute_both_count(self):
        start = self.now
        for temporality, values in ((1, (10, 20)), (2, (40, 50))):
            self.advance()
            payload = export(
                [
                    point("input", value, self.now, start, query_source=source)
                    for value, source in zip(values, ("main", "subagent"), strict=True)
                ],
                temporality=temporality,
            )
            self.claude.ingest_metrics(payload)
            self.claude.ingest_metrics(payload)
        self.send()
        self.assertEqual(self.total(), 120)

    def test_cumulative_values_are_differenced(self):
        start = self.now
        for value, cost in ((10, 0.1), (25, 0.3)):
            self.advance()
            self.claude.ingest_metrics(
                export(
                    [point("output", value, self.now, start)],
                    [point(None, cost, self.now, start)],
                    "AGGREGATION_TEMPORALITY_CUMULATIVE",
                )
            )
        self.send()
        self.assertEqual(self.total(), 25)
        self.assertEqual(self.cost(), 300_000)

    def test_usage_from_before_the_receiver_is_a_baseline(self):
        self.advance()
        self.claude.ingest_metrics(
            export([point("input", 999, self.now, NOW - 3_600_000)], temporality=2)
        )
        self.send()
        self.assertEqual(self.total(), 0)

    def test_receiver_accepts_gzip_and_keeps_no_other_attribute(self):
        receiver = Receiver("127.0.0.1", 0, self.claude)
        thread = threading.Thread(target=receiver.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(receiver.server_close)
        self.addCleanup(receiver.shutdown)

        def post(path, body, **headers):
            client = http.client.HTTPConnection("127.0.0.1", receiver.server_port, timeout=5)
            self.addCleanup(client.close)
            client.request("POST", path, body, {"Content-Type": "application/json"} | headers)
            return client.getresponse().status

        self.advance()
        body = json.dumps(
            export([point("input", 7, self.now, **{"prompt": CANARIES[0], "cwd": CANARIES[2]})])
        ).encode()
        self.assertEqual(
            post("/v1/metrics", gzip.compress(body), **{"Content-Encoding": "gzip"}), 200
        )
        self.assertEqual(post("/v1/logs", " ".join(CANARIES).encode()), 200)
        self.assertEqual(post("/v1/metrics", b"not json"), 400)
        self.assertEqual(post("/v1/metrics", body, Origin="http://example.invalid"), 403)
        stored = b"".join(p.read_bytes() for p in (self.root / "state").iterdir())
        self.send()
        self.assertEqual(self.total(), 7)
        for canary in CANARIES:
            self.assertNotIn(canary.encode(), stored + b"".join(self.server.bodies))

    def test_only_usage_from_another_computer_counts_as_a_report(self):
        def last():
            self.send()
            return storage.last_report(self.server.conn, "claude")

        self.advance()
        payload = export([point("input", 10, self.now)])
        self.claude.ingest_metrics(payload)
        self.claude.ingest_metrics({}, True)
        self.assertIsNone(last())
        self.claude.ingest_metrics(payload, True)
        self.assertEqual(last(), self.now)
        self.assertEqual(self.total(), 10)

    def test_other_computers_need_the_key(self):
        key = "k" * 40
        receiver = Receiver("127.0.0.1", 0, self.claude, key)
        self.addCleanup(receiver.server_close)
        for sender, allowed in (("127.0.0.1", True), ("192.0.2.20", True), ("8.8.8.8", False)):
            self.assertIs(receiver.verify_request(None, (sender, 50000)), allowed)
        closed = Receiver("127.0.0.1", 0, self.claude)
        self.addCleanup(closed.server_close)
        self.assertFalse(closed.verify_request(None, ("192.0.2.20", 50000)))
        self.assertFalse(closed.has_key(""))

        thread = threading.Thread(target=receiver.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(receiver.shutdown)

        def post(**headers):
            client = http.client.HTTPConnection("127.0.0.1", receiver.server_port, timeout=5)
            self.addCleanup(client.close)
            headers = {"Content-Type": "application/json"} | headers
            client.request("POST", "/v1/metrics", b"{}", headers)
            return client.getresponse().status

        self.assertEqual(post(Host="rebound.example.invalid"), 403)
        remote = mock.PropertyMock(return_value=("192.0.2.20", 50000))
        with mock.patch.object(_Handler, "client_address", remote, create=True):
            remote.__set__ = lambda *args: None
            self.assertEqual(post(), 403)
            self.assertEqual(post(**{"X-Report-Key": key[:-1]}), 403)
            self.assertEqual(post(**{"X-Report-Key": key, "Origin": "http://example.invalid"}), 403)
            self.assertEqual(
                post(**{"X-Report-Key": key, "Host": "dashboard.example.invalid"}), 200
            )
            with mock.patch.object(self.claude, "ingest_metrics") as ingest:
                post(**{"X-Report-Key": key})
            ingest.assert_called_once_with({}, True)

    def test_statusline_allowances_are_sent_once(self):
        directory = str(self.root / "state")
        raw = json.dumps(
            {
                "cwd": CANARIES[2],
                "rate_limits": {
                    "five_hour": {"used_percentage": 42, "resets_at": NOW // 1000 + 60},
                    "seven_day": {"used_percentage": 18, "resets_at": NOW // 1000 + 600},
                },
            }
        ).encode()
        self.assertEqual(statusline(raw, directory, self.now), "5h 42% · 7d 18%")
        self.claude.pick_up_statusline()
        statusline(raw, directory, self.now + 1000)
        self.claude.pick_up_statusline()
        self.assertEqual(
            self.state.query("SELECT COUNT(*) FROM queue WHERE kind = 'quota'"), [(2,)]
        )
        self.send()
        self.assertNotIn(CANARIES[2].encode(), b"".join(self.server.bodies))

    def test_statusline_garbage(self):
        directory = str(self.root / "state")
        for raw in (b"", b"nonsense", b"[]", b'{"rate_limits": 4}', b'{"rate_limits": {}}'):
            self.assertEqual(statusline(raw, directory, NOW), "")

    def test_statusline_command_never_fails(self):
        done = subprocess.run(
            [sys.executable, "-m", "ai_usage_companion", "statusline", "--config", "/absent"],
            input=b"garbage",
            capture_output=True,
            cwd=COMPANION,
            timeout=10,
            check=False,
        )
        self.assertEqual((done.returncode, done.stdout, done.stderr), (0, b"\n", b""))


class LimitsTests(CompanionCase):
    def fake(self, body):
        path = self.root / "fake-codex"
        path.write_text(f"#!{sys.executable}\nimport json, sys, time\n{body}\n")
        path.chmod(0o755)
        return str(path)

    def test_reads_limits_with_only_the_allowed_methods(self):
        log = self.root / "methods"
        reply = {
            "rateLimits": {
                "limitId": "codex",
                "planType": "pro",
                "primary": {"usedPercent": 12, "windowDurationMins": 300, "resetsAt": None},
                "secondary": None,
                "credits": {"hasCredits": True, "unlimited": True, "balance": None},
            },
            "rateLimitResetCredits": {"availableCount": 2},
            "accountId": "canary-account",
        }
        binary = self.fake(
            f"""
for line in sys.stdin:
    message = json.loads(line)
    open({str(log)!r}, "a").write(message["method"] + "\\n")
    if message.get("id") == 1:
        print(json.dumps({{"id": 1, "result": {{}}}}), flush=True)
    if message.get("id") == 2:
        print(json.dumps({{"id": 2, "result": json.loads({json.dumps(reply)!r})}}), flush=True)
"""
        )
        records = limits.records_from(limits.read_rate_limits(binary, 10), NOW)
        self.assertEqual(records[0]["limit_id"], "codex-300m")
        self.assertEqual([r.get("value") for r in records[1:]], ["Unlimited", "2"])
        self.assertNotIn("canary-account", json.dumps(records))
        self.assertEqual(
            log.read_text().split(), ["initialize", "initialized", "account/rateLimits/read"]
        )

    def test_hanging_app_server_is_stopped(self):
        started = time.monotonic()
        self.assertIsNone(limits.read_rate_limits(self.fake("time.sleep(60)"), 0.5))
        self.assertLess(time.monotonic() - started, 10)


class CompanionConfigTests(unittest.TestCase):
    def test_local_transfer_excludes_ssh(self):
        local = {"local_config": "/etc/example/dashboard.toml"}
        self.assertEqual(config.parse({"transfer": local}).local_config, local["local_config"])
        for bad in (local | {"ssh_target": "host.example"}, {"local_config": "relative.toml"}):
            with self.assertRaises(config.ConfigError):
                config.parse({"transfer": bad})

    def test_example_loads_and_unknown_keys_fail(self):
        self.assertEqual(config.load(COMPANION / "companion.example.toml").listen_port, 4318)
        transfer = {"ssh_target": "host.example", "identity_file": "/key"}
        with self.assertRaises(config.ConfigError):
            config.parse({"transfer": transfer | {"extra": 1}})
        with self.assertRaises(config.ConfigError):
            config.parse({"transfer": transfer, "claude": {"listen_host": "0.0.0.0"}})
        with self.assertRaises(config.ConfigError):
            config.parse({"transfer": transfer, "claude": {"key_file": "relative"}})
        shared = {"listen_host": "0.0.0.0", "key_file": "/etc/example/key"}
        parsed = config.parse({"transfer": transfer, "claude": shared})
        self.assertEqual(parsed.key_file, "/etc/example/key")

    def test_key_file_must_hold_a_long_key(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "key"
            with self.assertRaises(config.ConfigError):
                config.read_key(str(path))
            for text, valid in (("a" * 40 + "\n", True), ("short", False), ("a b" * 20, False)):
                path.write_text(text)
                if valid:
                    self.assertEqual(config.read_key(str(path)), text.strip())
                else:
                    with self.assertRaises(config.ConfigError):
                        config.read_key(str(path))

    def test_ssh_target_cannot_be_an_option(self):
        transfer = {"ssh_target": "host.example", "identity_file": "/key"}
        with self.assertRaises(config.ConfigError):
            config.parse({"transfer": transfer | {"ssh_target": "-oProxyCommand=x"}})


if __name__ == "__main__":
    unittest.main()
