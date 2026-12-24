"""Loopback HTTP server for the page and its JSON.

Static files are served from a map built at start, so a request path is never
turned into a file path. Query strings, bodies and addresses are never logged.
"""

from __future__ import annotations

import json
import logging
import socket
import sqlite3
import threading
import time
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from urllib.parse import parse_qs

from . import api, storage
from .config import Config, ConfigError
from .gateway import GatewayPoller

MAX_BODY_BYTES = 4096
MAX_CONNECTIONS = 16
RECHECK_SECONDS = 5.0

_TYPES = {
    "html": "text/html; charset=utf-8",
    "js": "text/javascript; charset=utf-8",
    "css": "text/css; charset=utf-8",
    "json": "application/json",
    "svg": "image/svg+xml",
    "png": "image/png",
    "ico": "image/x-icon",
    "woff2": "font/woff2",
}
_CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; object-src 'none'; "
    "base-uri 'none'; form-action 'self'; frame-ancestors 'self'"
)

_log = logging.getLogger(__name__)


def load_static(folder=None) -> dict[str, tuple[str, bytes]]:
    """Map URL paths to (content type, body) for every known file in web/."""
    folder = folder if folder is not None else resources.files(__package__) / "web"
    files: dict[str, tuple[str, bytes]] = {}

    def walk(directory, prefix: str) -> None:
        for entry in directory.iterdir():
            if entry.name.startswith("."):
                continue
            if entry.is_dir():
                walk(entry, f"{prefix}{entry.name}/")
                continue
            kind = _TYPES.get(entry.name.rpartition(".")[2])
            if kind:
                files[prefix + entry.name] = (kind, entry.read_bytes())

    walk(folder, "/")
    for alias, name in (("/", "/index.html"), ("/preview", "/preview.html")):
        if name in files:
            files[alias] = files[name]
    return files


class DashboardServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(
        self,
        config: Config,
        poller: GatewayPoller,
        is_kiosk: Callable[[tuple, tuple], bool],
        *,
        display_state: Callable[[], dict | None] = lambda: None,
        display_changed: Callable[[], None] = lambda: None,
        clock_ms: Callable[[], int] = lambda: time.time_ns() // 1_000_000,
        static: dict | None = None,
        max_connections: int = MAX_CONNECTIONS,
    ) -> None:
        self.config = config
        self.poller = poller
        self.is_kiosk = is_kiosk
        self.display_state = display_state
        self.display_changed = display_changed
        self.clock_ms = clock_ms
        self.static = load_static() if static is None else static
        self._slots = threading.BoundedSemaphore(max_connections)
        self._recheck_lock = threading.Lock()
        self._rechecked = float("-inf")
        host = config.server.host
        if ":" in host:
            self.address_family = socket.AF_INET6
        super().__init__((host, config.server.port), _Handler)
        port = self.server_address[1]
        names = {"127.0.0.1", "localhost", "[::1]", f"[{host}]" if ":" in host else host}
        self.allowed_hosts = frozenset(f"{name}:{port}" for name in names)

    def process_request(self, request, client_address) -> None:
        if not self._slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._slots.release()
            raise

    def process_request_thread(self, request, client_address) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()

    def handle_error(self, request, client_address) -> None:
        _log.warning("request failed")

    def recheck(self) -> None:
        # Holding the lock makes concurrent callers share one result.
        with self._recheck_lock:
            if time.monotonic() - self._rechecked >= RECHECK_SECONDS:
                self.poller.check_readiness()
                self._rechecked = time.monotonic()


class _Handler(BaseHTTPRequestHandler):
    server: DashboardServer
    timeout = 10
    server_version = "dashboard"
    sys_version = ""

    def log_message(self, format, *args) -> None:
        pass

    def _send(self, status: int, kind: str, body: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Content-Security-Policy", _CSP)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, status: int, value: object) -> None:
        self._send(status, "application/json", json.dumps(value, allow_nan=False).encode())

    def send_error(self, code, message=None, explain=None) -> None:
        # The default page repeats parts of the request.
        self._json(int(code), {"error": "request refused"})

    def _host_allowed(self) -> bool:
        hosts = self.headers.get_all("Host") or []
        return len(hosts) == 1 and hosts[0] in self.server.allowed_hosts

    def _is_kiosk(self) -> bool:
        return self.server.is_kiosk(self.client_address, self.connection.getsockname())

    def _database(self) -> sqlite3.Connection:
        return storage.connect(self.server.config.storage.database)

    def _display(self, conn) -> dict:
        return api.display_view(
            conn, self.server.config.display, self.server.display_state(), self._is_kiosk()
        )

    def do_GET(self) -> None:
        if not self._host_allowed():
            return self.send_error(421)
        path, _, query = self.path.partition("?")
        try:
            if path == "/api/dashboard":
                return self._dashboard(query)
            if path == "/api/display":
                conn = self._database()
                try:
                    view = self._display(conn)
                finally:
                    conn.close()
                return self._json(200, view)
        except sqlite3.Error:
            return self.send_error(503)
        found = self.server.static.get(path)
        if found is None:
            return self.send_error(404)
        self._send(200, *found)

    def _dashboard(self, query: str) -> None:
        window = parse_qs(query).get("window", ["24"])
        if window not in (["24"], ["120"]):
            return self.send_error(400)
        conn = self._database()
        try:
            result = api.build_dashboard(
                conn,
                self.server.config,
                self.server.poller,
                self.server.clock_ms(),
                int(window[0]),
            )
        finally:
            conn.close()
        self._json(200, result)

    def _read_body(self) -> tuple[int, bytes]:
        """Return (0, body) or (error status, b"").

        A moderately oversized body is still read, so that closing the
        connection does not reset it before the client sees the refusal.
        """
        lengths = self.headers.get_all("Content-Length") or []
        if self.headers.get("Transfer-Encoding") or len(lengths) != 1:
            return 411, b""
        length = lengths[0]
        if not (length.isascii() and length.isdigit()) or len(length) > 6:
            return 400, b""
        if int(length) > 16 * MAX_BODY_BYTES:
            return 413, b""
        body = self.rfile.read(int(length))
        return (413, b"") if len(body) > MAX_BODY_BYTES else (0, body)

    def _parse_body(self, raw: bytes) -> object:
        """Return the JSON object, or send an error and return None."""
        kind = (self.headers.get("Content-Type") or "").partition(";")[0].strip().lower()
        if kind != "application/json":
            return self.send_error(415)
        try:
            value = json.loads(raw)
        except (ValueError, RecursionError):
            return self.send_error(400)
        if not isinstance(value, dict):
            return self.send_error(400)
        return value

    def do_POST(self) -> None:
        refused, raw = self._read_body()
        if not self._host_allowed():
            return self.send_error(421)
        if self.headers.get_all("Origin") != [f"http://{self.headers['Host']}"]:
            return self.send_error(403)
        if self.path not in ("/api/display", "/api/recheck"):
            return self.send_error(404)
        if refused:
            return self.send_error(refused)
        body = self._parse_body(raw)
        if body is None:
            return
        if self.path == "/api/recheck":
            self.server.recheck()
            status = self.server.poller.snapshot()
            return self._json(
                200,
                {
                    "readiness": status.readiness,
                    "spend_state": status.spend_state,
                    "checked_at_ms": status.checked_at_ms,
                },
            )
        if not self._is_kiosk():
            return self.send_error(403)
        try:
            conn = self._database()
            try:
                api.change_display(
                    conn, self.server.config.display, body, self.server.clock_ms()
                )
                view = self._display(conn)
            finally:
                conn.close()
        except ConfigError:
            return self.send_error(400)
        except sqlite3.Error:
            return self.send_error(503)
        self.server.display_changed()
        self._json(200, view)
