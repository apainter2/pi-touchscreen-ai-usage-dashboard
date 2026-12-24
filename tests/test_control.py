import json
import os
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path

import test_support  # noqa: F401  (adds src to the path)
from ai_usage_dashboard.control import ControlServer, parse_state


class ControlTests(unittest.TestCase):
    def start(self, uid):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.policy = {"always_on": False}
        server = ControlServer(
            str(Path(folder.name) / "c.sock"), uid, lambda: dict(self.policy), poll_seconds=0.05
        )
        thread = threading.Thread(target=server.run)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(server.stop)
        return server

    def connect(self, server):
        client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.addCleanup(client.close)
        client.settimeout(5)
        client.connect(server.path)
        return client

    def wait(self, condition):
        deadline = time.monotonic() + 5
        while not condition():
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.01)

    def test_policy_on_connect_and_change_and_state(self):
        server = self.start(os.getuid())
        client = self.connect(server)
        reader = client.makefile("rb")
        self.addCleanup(reader.close)
        first = json.loads(reader.readline())
        self.assertEqual(first["type"], "policy")
        self.assertEqual(first["display"], {"always_on": False})
        self.policy = {"always_on": True}
        server.notify()
        second = json.loads(reader.readline())
        self.assertEqual(second["revision"], first["revision"] + 1)
        client.sendall(b'{"type":"state","state":"dimmed","brightness_percent":65}\n')
        self.wait(lambda: server.state() == {"state": "dimmed", "brightness_percent": 65})
        client.sendall(b'{"type":"state","state":"bad","brightness_percent":1}\n')
        self.assertEqual(client.recv(1), b"")
        self.wait(lambda: server.state() is None)

    def test_wrong_uid_is_closed(self):
        server = self.start(os.getuid() + 1)
        self.assertEqual(self.connect(server).recv(100), b"")

    def test_oversized_line_is_closed(self):
        client = self.connect(self.start(os.getuid()))
        client.recv(4096)
        client.sendall(b"x" * 1000)
        self.assertEqual(client.recv(1), b"")

    def test_state_validation(self):
        for line in (
            b"[]",
            b"{",
            b'{"type":"state","state":"off","brightness_percent":101}',
            b'{"type":"state","state":"off","brightness_percent":true}',
            b'{"type":"state","state":[],"brightness_percent":1}',
            b'{"type":"state","state":"off","brightness_percent":0,"x":1}',
        ):
            with self.subTest(line=line):
                self.assertIsNone(parse_state(line))


if __name__ == "__main__":
    unittest.main()
