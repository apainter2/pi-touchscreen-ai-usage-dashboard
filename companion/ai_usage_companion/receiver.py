"""Network-facing OTLP service and the collector's local submission socket."""
from __future__ import annotations

import ipaddress
import json
import os
import pwd
import signal
import socket
import socketserver
import ssl
import struct
import sys
import time
from pathlib import Path

from .claude import MAX_BODY_BYTES, Receiver
from .config import load, read_key

SOCKET = "/run/ai-usage-collector/metrics.sock"
PEER = struct.Struct("3i")
# JSON is re-encoded after parsing. Reject oversized frames at both ends.
LIMIT = MAX_BODY_BYTES * 2


class Submit:
    def __init__(self, path=SOCKET):
        self.path = path

    def send(self, frame):
        if len(frame) > LIMIT:
            raise ValueError("oversized metrics")
        with socket.socket(socket.AF_UNIX) as sock:
            sock.settimeout(8)
            sock.connect(self.path)
            sock.sendall(frame)
            sock.shutdown(socket.SHUT_WR)
            if sock.recv(1) != b"+":
                raise OSError("collector did not acknowledge submission")

    def ingest_metrics(self, payload, remote=False):
        body = json.dumps(payload, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
        self.send((b"R" if remote else b"L") + body.encode())


class _Submission(socketserver.StreamRequestHandler):
    timeout = 8

    def handle(self):
        frame = self.rfile.read(LIMIT + 1)
        if len(frame) > LIMIT or not frame:
            return
        if frame != b"?":
            if frame[:1] not in (b"L", b"R"):
                return
            payload = json.loads(frame[1:])
            if not isinstance(payload, dict):
                return
            for collector in self.server.collectors:
                collector.ingest_metrics(payload, frame[:1] == b"R")
        self.wfile.write(b"+")


class Inbox(socketserver.UnixStreamServer):
    request_queue_size = 32

    def __init__(self, collectors, path=SOCKET, uid=None):
        self.collectors = collectors
        self.uid = pwd.getpwnam("dashboard-receiver").pw_uid if uid is None else uid
        Path(path).unlink(missing_ok=True)
        super().__init__(path, _Submission)
        # The parent is writable only by the collector. Authenticate the kernel UID.
        os.chmod(path, 0o666)

    def verify_request(self, request, client_address):
        raw = request.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, PEER.size)
        return PEER.unpack(raw)[1] == self.uid

    def handle_error(self, request, client_address):
        pass  # No acknowledgement on failure. Never log a payload.


def server_context() -> ssl.SSLContext:
    """Use the same server policy for remote metrics and connection checks."""
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    return context


def listen(config, submit):
    key = tls = None
    if not ipaddress.ip_address(config.listen_host).is_loopback:
        key = read_key(config.key_file)
        folder = Path(config.key_file).parent
        tls = server_context()
        tls.load_cert_chain(folder / "server.pem", folder / "server.key", password="")
    return Receiver(config.listen_host, config.listen_port, submit, key, tls=tls)


def ready():
    address = os.environ["NOTIFY_SOCKET"]
    if address.startswith("@"):
        address = "\0" + address[1:]
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
        sock.sendto(b"READY=1", address)


def main():
    config = load(Path(os.environ["CREDENTIALS_DIRECTORY"]) / "collector.toml")
    if not config.claude_enabled:
        if not ipaddress.ip_address(config.listen_host).is_loopback:
            raise ValueError("enable the metrics receiver first")
        ready()
        signal.pause()
        return
    submit = Submit()
    with listen(config, submit) as server:
        for attempt in range(40):
            try:
                submit.send(b"?")
                break
            except OSError:
                if attempt == 39:
                    raise
                time.sleep(0.25)
        ready()
        server.serve_forever()


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        sys.exit(f"receiver startup failed: {type(error).__name__}")
