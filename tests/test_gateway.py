import json
import secrets
import os
import socket
import ssl
import threading
import unittest
from datetime import UTC, datetime
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from test_support import HOUR, NOW, DatabaseCase
from ai_usage_dashboard import gateway, windows
from ai_usage_dashboard.config import LiteLLMConfig

KEY = secrets.token_urlsafe(32)
BASE = "https://gateway.example.invalid"


def stamp(at_ms):
    return datetime.fromtimestamp(at_ms / 1000, UTC).isoformat()


def row(request_id, at_ms, spend=0.25, **extra):
    return {
        "request_id": request_id,
        "startTime": stamp(at_ms),
        "model": "example-model",
        "total_tokens": 10,
        "spend": spend,
        "messages": "CANARY-message",
    } | extra


class Fake:
    """A transport serving canned pages."""

    def __init__(self):
        self.ready = (200, {"status": "healthy"})
        self.pages = [[]]
        self.capped = False
        self.spend_status = 200
        self.error = None
        self.calls = []

    def __call__(self, url, headers, timeout, max_bytes):
        self.calls.append((url, dict(headers)))
        if self.error:
            raise self.error
        parts = urlsplit(url)
        if parts.path.endswith("/health/readiness"):
            return self.ready[0], json.dumps(self.ready[1]).encode()
        page = int(parse_qs(parts.query)["page"][0])
        data = self.pages[page - 1] if page <= len(self.pages) else []
        payload = {
            "data": data,
            "total_pages": 1 if self.capped else len(self.pages),
            "total_is_capped": self.capped,
        }
        return self.spend_status, json.dumps(payload).encode()


class PollerCase(DatabaseCase):
    def setUp(self):
        super().setUp()
        self.key_file = self.path.with_name("litellm.key")
        self.key_file.write_text(KEY + "\n")
        os.chmod(self.key_file, 0o600)
        self.fake = Fake()
        self.now = NOW

    def poller(self, **changes):
        values = {
            "base_url": BASE,
            "credential_file": str(self.key_file),
            "scope_id": "example-scope",
        } | changes
        return gateway.GatewayPoller(
            LiteLLMConfig(**values),
            str(self.path),
            transport=self.fake,
            clock_ms=lambda: self.now,
        )

    def stored(self):
        rows = self.conn.execute(
            "SELECT request_id, spend_usd FROM gateway_request ORDER BY request_id"
        )
        return [tuple(item) for item in rows]

    def coverage(self, poller):
        return [
            tuple(item)
            for item in self.conn.execute(
                "SELECT start_ms, last_heartbeat_ms FROM coverage WHERE source = ?",
                (poller.coverage_source,),
            )
        ]


class GatewayTests(PollerCase):
    def test_untrusted_certificate_is_not_offline(self):
        self.fake.error = ssl.SSLCertVerificationError("untrusted")
        self.assertEqual(self.poller().check_readiness(), "invalid_address")
        self.assertEqual(len(self.fake.calls), 1)

    def test_readiness_states(self):
        for reply, expected in (
            ((200, {"status": "connected"}), "online"),
            ((200, {"status": "unhealthy"}), "offline"),
            ((404, {}), "unsupported"),
            ((302, {}), "invalid_address"),
        ):
            with self.subTest(reply=reply):
                self.fake.ready = reply
                self.assertEqual(self.poller().check_readiness(), expected)
        self.assertNotIn("Authorization", self.fake.calls[0][1])

    def test_one_retry_per_check(self):
        self.fake.error = ConnectionRefusedError()
        self.assertEqual(self.poller().check_readiness(), "offline")
        self.assertEqual(len(self.fake.calls), 2)

    def test_offline_gateway_is_checked_again_soon(self):
        poller = self.poller()
        clock = [1000.0]
        poller._monotonic = lambda: clock[0]
        self.fake.error = OSError("network is unreachable")
        self.assertEqual(poller.tick(), gateway.OFFLINE_RETRY_SECONDS)
        clock[0] += gateway.OFFLINE_RETRY_SECONDS
        self.fake.error = None
        poller.tick()
        self.assertEqual(poller.snapshot().readiness, "online")
        self.assertEqual(poller._readiness_due - clock[0], 600)

    def test_concurrent_checks_share_one_request(self):
        release = threading.Event()
        entered = threading.Event()
        inner = self.fake

        def slow(*args):
            entered.set()
            release.wait(5)
            return inner(*args)

        poller = self.poller()
        poller._transport = slow
        threads = [threading.Thread(target=poller.check_readiness)]
        threads[0].start()
        entered.wait(5)
        threads.append(threading.Thread(target=poller.check_readiness))
        threads[1].start()
        threads[1].join(0.2)
        release.set()
        for thread in threads:
            thread.join(5)
        self.assertEqual(len(inner.calls), 1)

    def test_disabled(self):
        poller = self.poller(base_url="")
        self.assertEqual(poller.check_readiness(), "disabled")
        self.assertEqual(poller.poll_spend(), "disabled")
        self.assertEqual(self.fake.calls, [])

    def test_backfill_query_and_coverage(self):
        inside = NOW - HOUR
        self.fake.pages = [[row("r1", inside), row("old", NOW - gateway.BACKFILL_MS - 1)]]
        poller = self.poller()
        self.assertEqual(poller.poll_spend(), "online")
        url, headers = self.fake.calls[0]
        query = parse_qs(urlsplit(url).query)
        self.assertEqual(query["api_key"], ["example-scope"])
        self.assertEqual(headers["Authorization"], f"Bearer {KEY}")
        self.assertEqual(self.stored(), [("r1", "0.25")])
        self.assertEqual(self.coverage(poller), [(NOW - gateway.BACKFILL_MS, NOW)])

    def test_naive_timestamp_is_utc_and_user_scope(self):
        naive = stamp(NOW - HOUR).removesuffix("+00:00")
        self.fake.pages = [[row("r1", 0, startTime=naive)]]
        self.poller(scope_type="user").poll_spend()
        self.assertIn("user_id=example-scope", self.fake.calls[0][0])
        at = self.conn.execute("SELECT observed_at_ms FROM gateway_request").fetchone()[0]
        self.assertEqual(at, NOW - HOUR)

    def test_capped_pagination_reads_until_empty(self):
        self.fake.capped = True
        self.fake.pages = [[row(f"r{n}", NOW - HOUR)] for n in range(3)]
        self.assertEqual(self.poller().poll_spend(), "online")
        self.assertEqual(len(self.stored()), 3)
        self.assertEqual(len(self.fake.calls), 4)

    def test_correction_upserts(self):
        poller = self.poller()
        for spend in (0.25, 0.75):
            self.fake.pages = [[row("r1", NOW - 1000, spend)]]
            poller.poll_spend()
        self.assertEqual(self.stored(), [("r1", "0.75")])

    def test_absent_values_stay_null(self):
        self.fake.pages = [[{"request_id": "r1", "startTime": stamp(NOW - 1000)}]]
        self.poller().poll_spend()
        self.assertEqual(self.stored(), [("r1", None)])

    def test_unreadable_row_is_incomplete_without_coverage(self):
        self.fake.pages = [[row("r1", NOW - 1000), {"startTime": "bad"}]]
        poller = self.poller()
        self.assertEqual(poller.poll_spend(), "incomplete")
        self.assertEqual(self.coverage(poller), [])

    def test_offline_then_recovery_refreshes_from_last_good(self):
        poller = self.poller()
        poller.poll_spend()
        self.fake.error = TimeoutError()
        self.now = NOW + 6 * HOUR
        self.assertEqual(poller.poll_spend(), "offline")
        self.assertEqual(self.coverage(poller), [(NOW - gateway.BACKFILL_MS, NOW)])
        self.fake.error = None
        self.fake.pages = [[row("late", NOW + HOUR)]]
        self.assertEqual(poller.poll_spend(), "online")
        self.assertEqual(self.stored(), [("late", "0.25")])
        self.assertEqual(self.coverage(poller), [(NOW - gateway.BACKFILL_MS, self.now)])

    def test_scope_change_is_not_zero(self):
        self.poller().poll_spend()
        other = self.poller(scope_id="other-scope")
        summary = windows.aggregate_gateway(
            self.conn,
            NOW,
            24,
            other.gap_ms,
            other.gateway_id,
            "key",
            "other-scope",
            other.coverage_source,
        )
        self.assertEqual(summary.coverage, "none")
        self.assertIsNone(summary.spend_usd)

    def test_key_states(self):
        for status, expected in ((401, "key_rejected"), (403, "key_rejected"), (405, "unsupported")):
            with self.subTest(status=status):
                self.fake.spend_status = status
                self.assertEqual(self.poller().poll_spend(), expected)
        os.chmod(self.key_file, 0o640)
        self.assertEqual(self.poller().poll_spend(), "key_missing")
        self.key_file.unlink()
        self.assertEqual(self.poller().poll_spend(), "key_missing")

    def test_canary_never_logged_or_exposed(self):
        self.fake.error = ValueError(f"Invalid header {KEY}")
        poller = self.poller()
        with self.assertLogs("ai_usage_dashboard.gateway", "INFO") as logs:
            poller.check_readiness()
            poller.poll_spend()
        text = "\n".join(logs.output) + repr(poller) + repr(poller.snapshot())
        self.assertNotIn("CANARY", text)
        self.assertNotIn(KEY, text)

    def test_spend_decimal_is_exact(self):
        self.fake.pages = [[row("r1", NOW - 1000, 0.1)]]
        self.poller().poll_spend()
        self.assertEqual(Decimal(self.stored()[0][1]), Decimal("0.1"))


class RedirectTests(PollerCase):
    def serve(self, handler):
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server.server_address[1]

    def test_redirect_does_not_leak_the_key(self):
        leaked = []

        class Target(BaseHTTPRequestHandler):
            def do_GET(self):
                leaked.append(self.headers.get("Authorization"))
                self.send_response(200)
                self.end_headers()

            def log_message(self, *args):
                pass

        target = self.serve(Target)

        class Redirect(Target):
            def do_GET(self):
                self.send_response(302)
                self.send_header("Location", f"http://localhost:{target}/redirect-target")
                self.end_headers()

        self.fake = gateway.http_transport
        poller = self.poller(base_url=f"http://127.0.0.1:{self.serve(Redirect)}")
        self.assertEqual(poller.poll_spend(), "invalid_address")
        self.assertEqual(leaked, [])

    def test_refused_connection_is_offline(self):
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        self.fake = gateway.http_transport
        poller = self.poller(base_url=f"http://127.0.0.1:{port}")
        self.assertEqual(poller.check_readiness(), "offline")


if __name__ == "__main__":
    unittest.main()
