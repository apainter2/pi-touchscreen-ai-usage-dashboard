import http.client
import json
import os
import socket
import subprocess
import sys
import threading
import unittest
from pathlib import Path

from test_support import DatabaseCase, batch, heartbeat
from ai_usage_dashboard import gateway, peer, server
from ai_usage_dashboard.config import Config, LiteLLMConfig, ServerConfig, StorageConfig

SRC = str(Path(__file__).resolve().parents[1] / "src")
STATIC = {"/": ("text/html; charset=utf-8", b"<!doctype html>")}


class ServerCase(DatabaseCase):
    def start(self, *, kiosk=True, litellm=LiteLLMConfig(), transport=None, **options):
        config = Config(
            server=ServerConfig(port=0),
            storage=StorageConfig(database=str(self.path)),
            litellm=litellm,
        )
        extra = {"transport": transport} if transport else {}
        poller = gateway.GatewayPoller(litellm, str(self.path), **extra)
        self.changed = []
        check = kiosk if callable(kiosk) else lambda client, local: kiosk
        app = server.DashboardServer(
            config,
            poller,
            check,
            static=STATIC,
            display_changed=lambda: self.changed.append(True),
            **options,
        )
        threading.Thread(target=app.serve_forever, daemon=True).start()
        self.addCleanup(app.server_close)
        self.addCleanup(app.shutdown)
        self.port = app.server_address[1]
        return app

    def request(self, method, path, body=None, **headers):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        self.addCleanup(connection.close)
        connection.request(method, path, body, headers)
        response = connection.getresponse()
        return response.status, dict(response.getheaders()), response.read()

    def post(self, path, value, **headers):
        defaults = {
            "Origin": f"http://127.0.0.1:{self.port}",
            "Content-Type": "application/json",
        }
        body = value if isinstance(value, bytes) else json.dumps(value).encode()
        return self.request("POST", path, body, **(defaults | headers))


class ServerTests(ServerCase):
    def test_static_and_headers(self):
        self.start()
        status, headers, body = self.request("GET", "/")
        self.assertEqual((status, body), (200, b"<!doctype html>"))
        self.assertIn("frame-ancestors 'self'", headers["Content-Security-Policy"])
        self.assertNotIn("unsafe-inline", headers["Content-Security-Policy"])
        self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
        for path in ("/preview", "/../config.py", "/%2e%2e/config.py", "//etc/passwd"):
            with self.subTest(path=path):
                self.assertEqual(self.request("GET", path)[0], 404)

    def test_packaged_static_map(self):
        files = server.load_static()
        self.assertIs(files["/"], files["/index.html"])

    def test_dashboard_windows(self):
        self.start()
        for query, window in (("", 24), ("?window=120", 120)):
            status, headers, body = self.request("GET", "/api/dashboard" + query)
            self.assertEqual(status, 200)
            self.assertEqual(headers["Cache-Control"], "no-store")
            self.assertEqual(json.loads(body)["window_hours"], window)
        self.assertEqual(self.request("GET", "/api/dashboard?window=1")[0], 400)

    def test_host_rejection(self):
        self.start()
        for host in ("gateway.example.invalid", "127.0.0.1", f"127.0.0.1:{self.port + 1}"):
            with self.subTest(host=host):
                self.assertEqual(self.request("GET", "/api/dashboard", Host=host)[0], 421)
        self.assertEqual(self.request("GET", "/", Host=f"localhost:{self.port}")[0], 200)

    def test_post_guards(self):
        self.start()
        change = {"always_on": True}
        for origin in ("http://page.example.invalid", "null", f"http://localhost:{self.port}"):
            with self.subTest(origin=origin):
                self.assertEqual(self.post("/api/display", change, Origin=origin)[0], 403)
        self.assertEqual(
            self.post("/api/display", change, **{"Content-Type": "text/plain"})[0], 415
        )
        self.assertEqual(self.post("/api/display", b" " * 5000)[0], 413)
        self.assertEqual(self.post("/api/display", b"{")[0], 400)
        self.assertEqual(self.post("/api/display", {"dim_percent": 1})[0], 400)
        self.assertEqual(self.changed, [])

    def test_kiosk_changes_display(self):
        self.start()
        status, _, body = self.post("/api/display", {"always_on": True})
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(body)["always_on"])
        self.assertEqual(self.changed, [True])

    def test_preview_post_refused(self):
        self.start(kiosk=False)
        self.assertEqual(self.post("/api/display", {"always_on": True})[0], 403)
        view = json.loads(self.request("GET", "/api/display")[2])
        self.assertFalse(view["editable"])
        self.assertFalse(view["always_on"])

    @unittest.skipUnless(os.path.exists("/proc/net/tcp"), "needs Linux")
    def test_real_peer_check(self):
        uid = [os.getuid()]
        self.start(kiosk=lambda client, local: peer.is_kiosk_peer(client, local, uid[0]))
        self.assertEqual(self.post("/api/display", {"always_on": True})[0], 200)
        uid[0] += 1
        self.assertEqual(self.post("/api/display", {"always_on": False})[0], 403)

    def test_recheck_is_rate_limited(self):
        calls = []

        def transport(*args):
            calls.append(args)
            return 200, b'{"status":"healthy"}'

        litellm = LiteLLMConfig(base_url="https://gateway.example.invalid", scope_id="s")
        self.start(litellm=litellm, transport=transport)
        for _ in range(3):
            status, _, body = self.post("/api/recheck", {})
            self.assertEqual((status, json.loads(body)["readiness"]), (200, "online"))
        self.assertEqual(len(calls), 1)

    def test_connection_limit(self):
        self.start(max_connections=1)
        with socket.create_connection(("127.0.0.1", self.port), timeout=5):
            with socket.create_connection(("127.0.0.1", self.port), timeout=5) as second:
                self.assertEqual(second.recv(1), b"")


class CommandTests(DatabaseCase):
    def run_ingest(self, data):
        config = self.path.with_name("config.toml")
        config.write_text(f'[storage]\ndatabase = "{self.path}"\n')
        return subprocess.run(
            [sys.executable, "-m", "ai_usage_dashboard", "ingest", "--config", str(config)],
            input=data,
            capture_output=True,
            env=os.environ | {"PYTHONPATH": SRC},
            timeout=30,
        )

    def test_ack_and_safe_error(self):
        done = self.run_ingest(batch(heartbeat(1_000)))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(
            json.loads(done.stdout),
            {"ok": True, "batch_id": "b1", "accepted": 1, "duplicates": 0},
        )
        failed = self.run_ingest(batch({"type": "CANARY"}))
        self.assertEqual((failed.returncode, failed.stdout), (1, b""))
        self.assertNotIn(b"CANARY", failed.stderr)


if __name__ == "__main__":
    unittest.main()
