import contextlib
import importlib.util
import io
import json
import ssl
import socket
import os
import tempfile
import threading
import tomllib
import unittest
from pathlib import Path
from unittest import mock

import test_support  # noqa: F401
from ai_usage_companion.claude import Receiver
from ai_usage_dashboard.setup_cli import Setup

_PATH = Path(__file__).resolve().parents[1] / "scripts" / "connect_pc.py"
_SPEC = importlib.util.spec_from_file_location("connect_pc", _PATH)
connect_pc = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(connect_pc)

KEY = "k" * 43
URL = "https://dashboard.example.invalid:4318/v1/metrics"


class ConnectTests(unittest.TestCase):
    def test_claude_settings_are_added_replaced_and_removed(self):
        text = json.dumps({"model": "example", "env": {"OTHER": "1"}})
        first = connect_pc.claude_settings(text, URL, KEY)
        env = json.loads(first)["env"]
        self.assertEqual(env["OTEL_EXPORTER_OTLP_METRICS_HEADERS"], f"X-Report-Key={KEY}")
        self.assertNotIn("OTEL_LOGS_EXPORTER", env)
        second = connect_pc.claude_settings(first, URL, "n" * 43)
        self.assertNotIn(KEY, second)
        self.assertEqual(
            json.loads(connect_pc.claude_settings(second, URL, None)), json.loads(text)
        )
        self.assertEqual(connect_pc.claude_settings("", URL, None), "")

    def test_codex_settings_are_added_replaced_and_removed(self):
        for text in (
            "",
            'model = "x"',
            'model = "x"\r\n\r\n[a]\r\nb = 1\r\n',
            'model = "x"\n\n[otel]\nmetrics_exporter = "none"\n\n[a]\nb = 1\n',
        ):
            before = tomllib.loads(text)
            before.pop("otel", None)
            first = connect_pc.codex_settings(text, URL, KEY)
            exporter = tomllib.loads(first)["otel"]["metrics_exporter"]["otlp-http"]
            self.assertEqual(
                exporter, {"endpoint": URL, "protocol": "json", "headers": {"X-Report-Key": KEY}}
            )
            second = connect_pc.codex_settings(first, URL, "n" * 43)
            self.assertNotIn(KEY, second)
            self.assertEqual(tomllib.loads(connect_pc.codex_settings(second, URL, None)), before)
        with self.assertRaises(connect_pc.ConnectError):
            connect_pc.codex_settings('[otel]\nenvironment = "dev"\n', URL, KEY)

    def test_metrics_that_go_elsewhere_are_left_alone(self):
        claude = json.dumps(
            {"env": {"CLAUDE_CODE_ENABLE_TELEMETRY": "1", "OTEL_METRICS_EXPORTER": "otlp"}}
        )
        codex = '[otel]\nmetrics_exporter = { otlp-http = { endpoint = "https://example.invalid" } }\n'
        for change, text in (
            (connect_pc.claude_settings, claude),
            (connect_pc.codex_settings, codex),
        ):
            with self.assertRaises(connect_pc.ConnectError):
                change(text, URL, KEY)
            self.assertEqual(change(text, URL, None), text)
        logs = json.dumps(
            {"env": {"CLAUDE_CODE_ENABLE_TELEMETRY": "1", "OTEL_LOGS_EXPORTER": "otlp"}}
        )
        connected = connect_pc.claude_settings(logs, URL, KEY)
        self.assertEqual(
            json.loads(connect_pc.claude_settings(connected, URL, None)), json.loads(logs)
        )

    def test_the_copy_never_holds_a_key(self):
        with tempfile.TemporaryDirectory() as folder:
            real = Path(folder) / "managed.json"
            real.write_text('{"model": "example"}')
            link = Path(folder) / "settings.json"
            link.symlink_to(real)
            for key in (KEY, "n" * 43, None):
                connect_pc.update(link, connect_pc.claude_settings, URL, key)
            self.assertTrue(link.is_symlink())
            self.assertEqual(json.loads(real.read_text()), {"model": "example"})
            copy = real.with_name("managed.json.bak-dashboard")
            self.assertEqual(copy.read_text(), '{"model": "example"}')

    def test_existing_ca_is_preserved(self):
        text = json.dumps({"env": {"NODE_EXTRA_CA_CERTS": "other.pem"}})
        with self.assertRaises(connect_pc.ConnectError):
            connect_pc.claude_settings(text, URL, KEY, "issuer.pem")
        first = connect_pc.claude_settings("", URL, KEY, "issuer.pem")
        removed = connect_pc.claude_settings(first, URL, None, "issuer.pem")
        self.assertEqual(json.loads(removed), {})

    def test_network_plaintext_never_reaches_collector(self):
        collector = mock.Mock()
        for tls in (None, ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)):
            with Receiver("127.0.0.1", 0, collector, KEY, tls=tls) as receiver:
                left, right = socket.socketpair()
                with left, right:
                    left.sendall(b"POST /v1/metrics HTTP/1.0\r\nX-Report-Key: " + KEY.encode()
                                 + b"\r\nContent-Type: application/json\r\nContent-Length: 2\r\n\r\n{}")
                    receiver.finish_request(right, ("192.0.2.10", 8000))
        collector.ingest_metrics.assert_not_called()

    def test_connecting_checks_the_key_before_changing_a_file(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        home = Path(folder.name)
        (home / ".codex").mkdir()
        setup = Setup(str(home / "dashboard.toml"), chown=lambda *_: None)
        setup._issue_certificate("127.0.0.1", os.getgid())
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(home / "server.pem", home / "server.key")
        class NetworkReceiver(Receiver):
            def get_request(self):
                sock, address = super().get_request()
                return sock, ("192.0.2.10", address[1])

        receiver = NetworkReceiver("127.0.0.1", 0, mock.Mock(), KEY, tls=tls)
        self.addCleanup(receiver.server_close)
        threading.Thread(target=receiver.serve_forever, daemon=True).start()
        self.addCleanup(receiver.shutdown)

        def run(key):
            with (
                mock.patch.object(connect_pc, "PORT", receiver.server_port),
                mock.patch.object(connect_pc.Path, "home", return_value=home),
                mock.patch.object(connect_pc.sys, "stdin", io.StringIO(key + "\n")),
                contextlib.redirect_stdout(io.StringIO()) as output,
                contextlib.redirect_stderr(output),
            ):
                return connect_pc.main(["127.0.0.1", "--ca", str(home / "issuer.pem")]), output.getvalue()

        self.assertEqual(run("short")[0], 1)
        self.assertFalse((home / ".claude").exists())
        code, output = run(KEY)
        self.assertEqual(code, 0)
        self.assertNotIn(KEY, output)
        self.assertIn(KEY, (home / ".codex" / "config.toml").read_text())
        cert = str(home / "issuer.pem")
        env = json.loads((home / ".claude/settings.json").read_text())["env"]
        self.assertEqual(env["NODE_EXTRA_CA_CERTS"], cert)
        self.assertTrue(env["OTEL_EXPORTER_OTLP_METRICS_ENDPOINT"].startswith("https://"))
        settings = tomllib.loads((home / ".codex/config.toml").read_text())
        self.assertEqual(settings["otel"]["metrics_exporter"]["otlp-http"]["tls"]["ca-certificate"], cert)
        with mock.patch.object(connect_pc, "PORT", receiver.server_port):
            with self.assertRaises(connect_pc.ConnectError):
                connect_pc.check("localhost", KEY, cert)
        self.assertEqual((home / ".claude" / "settings.json").stat().st_mode & 0o777, 0o600)
        self.assertEqual(run("z" * 43)[0], 1)
        self.assertNotIn("z" * 43, (home / ".codex" / "config.toml").read_text())


if __name__ == "__main__":
    unittest.main()
