import os
import socket
import sys
import tempfile
import unittest
from pathlib import Path

import test_support  # noqa: F401  (adds src to the path)
from ai_usage_dashboard.peer import is_kiosk_peer

CLIENT = ("127.0.0.1", 40000)
SERVER = ("127.0.0.1", 8765)


def endpoint(port):
    value = int.from_bytes(bytes((127, 0, 0, 1)), sys.byteorder)
    return f"{value:08X}:{port:04X}"


def entry(local, remote, state="01", uid=1234):
    return (
        f"   0: {endpoint(local)} {endpoint(remote)} {state} "
        f"00000000:00000000 00:00000000 00000000  {uid}        0 1 1 0\n"
    )


class PeerTests(unittest.TestCase):
    def check(self, *lines, uid=1234, client=CLIENT):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = Path(folder.name) / "tcp"
        path.write_text("  sl  local_address rem_address   st\n" + "".join(lines))
        return is_kiosk_peer(client, SERVER, uid, str(path))

    def test_match(self):
        self.assertTrue(self.check(entry(40000, 8765), entry(8765, 40000, uid=1)))

    def test_refusals(self):
        good = entry(40000, 8765)
        self.assertFalse(self.check(good, uid=999))
        self.assertFalse(self.check(good, uid=None))
        self.assertFalse(self.check(good, good))
        self.assertFalse(self.check(entry(40000, 8765, state="06")))
        self.assertFalse(self.check(entry(40000, 9999)))
        self.assertFalse(self.check(good, client=("192.0.2.1", 40000)))
        self.assertFalse(self.check(good, client=("::1", 40000)))

    def test_malformed_lines_are_skipped(self):
        junk = ["\n", "garbage\n", "0: zz:zz\n", "\x00\x01 a b c d e f g h\n"]
        self.assertFalse(self.check(*junk))
        self.assertTrue(self.check(*junk, entry(40000, 8765)))

    def test_unreadable_table(self):
        self.assertFalse(is_kiosk_peer(CLIENT, SERVER, 1234, "/nonexistent/tcp"))

    @unittest.skipUnless(os.path.exists("/proc/net/tcp"), "needs Linux")
    def test_real_loopback_connection(self):
        with socket.create_server(("127.0.0.1", 0)) as listener:
            with socket.create_connection(listener.getsockname()) as client:
                accepted, address = listener.accept()
                with accepted:
                    local = accepted.getsockname()
                    self.assertTrue(is_kiosk_peer(address, local, os.getuid()))
                    self.assertFalse(is_kiosk_peer(address, local, os.getuid() + 1))


if __name__ == "__main__":
    unittest.main()
