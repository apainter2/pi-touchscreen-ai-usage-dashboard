"""Integration checks for the Unix submission boundary and the TLS listener."""
import http.client
import os
import socket
import ssl
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import test_support
from ai_usage_dashboard.setup_cli import Setup

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "companion"))
from ai_usage_companion import receiver


class ReceiverTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.path = str(self.root / "inbox")
        self.claude = Mock()
        self.codex = Mock()
        self.submit = receiver.Submit(self.path)

    def start(self, server):
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()
        self.addCleanup(server.shutdown)

    def test_reject_wrong_uid(self):
        self.start(receiver.Inbox([self.claude], self.path, os.getuid() + 1))
        with self.assertRaises(OSError):
            self.submit.ingest_metrics({}, True)
        self.claude.ingest_metrics.assert_not_called()

    def test_reject_invalid_frames_and_failed_storage(self):
        self.start(receiver.Inbox([self.claude], self.path, os.getuid()))
        for frame in (b"", b"X{}", b"R[]", b"Linvalid"):
            with self.assertRaises(OSError):
                self.submit.send(frame)
        self.claude.ingest_metrics.assert_not_called()
        self.claude.ingest_metrics.side_effect = ValueError
        with self.assertRaises(OSError):
            self.submit.ingest_metrics({})
        self.submit.send(b"?")

    def test_local_and_remote_delivery(self):
        self.start(receiver.Inbox([self.claude, self.codex], self.path, os.getuid()))
        self.submit.send(b"?")
        self.claude.ingest_metrics.assert_not_called()
        key = self.root / "report-key"
        key.write_text("k" * 43)
        config = SimpleNamespace(listen_host="0.0.0.0", listen_port=0, key_file=str(key))
        with self.assertRaises(OSError):
            receiver.listen(config, self.submit)
        Setup(str(self.root / "dashboard.toml"), chown=lambda *_: None)._issue_certificate(
            "127.0.0.1", os.getgid()
        )
        listener = receiver.listen(config, self.submit)
        self.start(listener)
        self.assertEqual(listener.tls.protocol, ssl.PROTOCOL_TLS_SERVER)
        self.assertGreaterEqual(listener.tls.minimum_version, ssl.TLSVersion.TLSv1_2)
        address = ("127.0.0.1", listener.server_port)
        local = http.client.HTTPConnection(*address, timeout=4)
        self.addCleanup(local.close)
        local.request("POST", "/v1/metrics", b"{}", {"Content-Type": "application/json"})
        self.assertEqual(local.getresponse().status, 200)
        for collector in (self.claude, self.codex):
            collector.ingest_metrics.assert_called_once_with({}, False)
            collector.reset_mock()
        original = listener.get_request

        def remote():
            client, addr = original()
            return client, ("192.0.2.20", addr[1])

        with patch.object(listener, "get_request", remote):
            ctx = ssl.create_default_context(cafile=str(self.root / "issuer.pem"))
            conn = http.client.HTTPSConnection(*address, context=ctx, timeout=4)
            self.addCleanup(conn.close)
            conn.request("POST", "/v1/metrics", b'{"resourceMetrics":[]}',
                         {"Content-Type": "application/json", "X-Report-Key": key.read_text()})
            self.assertEqual(conn.getresponse().status, 200)
        for collector in (self.claude, self.codex):
            collector.ingest_metrics.assert_called_once_with({"resourceMetrics": []}, True)

    def test_notification(self):
        address = str(self.root / "notify")
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
            sock.settimeout(1)
            sock.bind(address)
            with patch.dict(os.environ, NOTIFY_SOCKET=address):
                receiver.ready()
            self.assertEqual(sock.recv(64), b"READY=1")
