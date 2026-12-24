"""Claude Code usage from OpenTelemetry metrics, and allowances from the status line.

Only the token and cost metrics are read, and only the type, model and session
attributes are kept. The others are used, hashed, to tell samples apart.
"""

from __future__ import annotations

import hmac
import ipaddress
import json
import logging
import math
import os
import socket
import ssl
import tempfile
import threading
import zlib
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .state import State, clean_model

MAX_BODY_BYTES = 4 * 1_048_576
MAX_FUTURE_MS = 300_000
MAX_CONNECTIONS = 32
KEY_HEADER = "X-Report-Key"
HEARTBEAT_GAP_MS = 240_000
HEARTBEAT_LIVE_MS = 60_000
STATUSLINE_FILE = "statusline.json"
WINDOWS = {"five_hour": 18_000, "seven_day": 604_800}

_TOKEN_METRIC = "claude_code.token.usage"
_COST_METRIC = "claude_code.cost.usage"
_CATEGORIES = {
    "input": "input",
    "output": "output",
    "cacheRead": "cached_input",
    "cacheCreation": "cache_write",
}
_DELTA = (1, "AGGREGATION_TEMPORALITY_DELTA")
_CUMULATIVE = (2, "AGGREGATION_TEMPORALITY_CUMULATIVE")

_log = logging.getLogger(__name__)


def _items(value: object, key: str) -> list:
    found = value.get(key) if isinstance(value, dict) else None
    return found if isinstance(found, list) else []


def _number(point: dict) -> float | None:
    raw = point.get("asInt", point.get("asDouble"))
    if isinstance(raw, bool) or not isinstance(raw, (int, float, str)):
        return None
    try:
        value = float(raw)
    except (ValueError, OverflowError):
        return None
    return value if math.isfinite(value) and 0 <= value <= 10**15 else None


def _nanos(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        return None
    try:
        result = int(value)
    except ValueError:
        return None
    return result if 0 <= result < 2**63 else None


def _attributes(point: dict) -> dict[str, str]:
    wanted = {}
    for item in _items(point, "attributes"):
        if not isinstance(item, dict) or item.get("key") not in ("type", "model", "session.id"):
            continue
        value = item.get("value")
        if isinstance(value, dict) and isinstance(value.get("stringValue"), str):
            wanted[item["key"]] = value["stringValue"]
    return wanted


def _series(point: dict) -> str:
    """Return every attribute in a fixed order. Points of one export can share times."""
    return json.dumps(sorted(json.dumps(item) for item in _items(point, "attributes")))


def extract_points(payload: object) -> list[tuple]:
    """Return (metric, type, model, session, value, start_ns, end_ns, delta, series)."""
    points = []
    for resource in _items(payload, "resourceMetrics"):
        for scope in _items(resource, "scopeMetrics"):
            for metric in _items(scope, "metrics"):
                if not isinstance(metric, dict):
                    continue
                name = metric.get("name")
                total = metric.get("sum")
                if name not in (_TOKEN_METRIC, _COST_METRIC) or not isinstance(total, dict):
                    continue
                temporality = total.get("aggregationTemporality")
                if temporality not in _DELTA + _CUMULATIVE:
                    continue
                for point in _items(total, "dataPoints"):
                    if not isinstance(point, dict):
                        continue
                    found = _attributes(point)
                    value = _number(point)
                    start = _nanos(point.get("startTimeUnixNano", 0))
                    end = _nanos(point.get("timeUnixNano"))
                    session = found.get("session.id")
                    kind = found.get("type", "") if name == _TOKEN_METRIC else "cost"
                    if value is None or start is None or not end or not session:
                        continue
                    if name == _TOKEN_METRIC and kind not in _CATEGORIES:
                        continue
                    points.append(
                        (
                            name,
                            kind,
                            clean_model(found.get("model")),
                            session,
                            value,
                            start,
                            end,
                            temporality in _DELTA,
                            _series(point),
                        )
                    )
    return points


class ClaudeCollector:
    def __init__(
        self, state: State, clock_ms: Callable[[], int], plan: str | None = None
    ) -> None:
        self.state = state
        self.clock_ms = clock_ms
        self.plan = plan
        self._covering = False

    def _heartbeat(self, now: int) -> None:
        with self.state.transaction():
            self.state.enqueue("claude", [{"type": "heartbeat", "observed_at_ms": now}])
            self.state.set("claude_heartbeat", now)

    def start_coverage(self) -> None:
        now = self.clock_ms()
        with self.state.transaction():
            self.state.set("claude_cover_since", now)
            if self.state.get("claude_first_cover") is None:
                self.state.set("claude_first_cover", now)
            self._heartbeat(now)
        self._covering = True

    def tick(self) -> None:
        """Send a heartbeat. A long pause, such as sleep, starts a new period."""
        if not self._covering:
            self.start_coverage()
            return
        now = self.clock_ms()
        since = now - self.state.get("claude_heartbeat")
        if since > HEARTBEAT_GAP_MS:
            self.start_coverage()
        elif since >= HEARTBEAT_LIVE_MS:
            self._heartbeat(now)

    def ingest_metrics(self, payload: object, remote: bool = False) -> None:
        """Commit one export, from another computer if remote. Raise if it cannot be stored."""
        points = sorted(extract_points(payload), key=lambda item: item[6])
        self.tick()
        now = self.clock_ms()
        with self.state.transaction() as conn:
            cover = self.state.get("claude_cover_since")
            first_cover = self.state.get("claude_first_cover")
            groups: dict[tuple, dict] = {}
            for metric, kind, model, session_id, value, start, end, delta, series in points:
                if end // 1_000_000 > now + MAX_FUTURE_MS:
                    self.state.bump("inconsistent")
                    continue
                session = self.state.hash("claude", session_id)
                scale = 1_000_000 if metric == _COST_METRIC else 1
                current = round(value * scale)
                identity = (session, metric, kind, model or "", start, series)
                if delta:
                    if not self.state.first_sight(self.state.hash("delta", *identity, end)):
                        continue
                    amount = current
                else:
                    digest = self.state.hash("stream", *identity)
                    row = conn.execute(
                        "SELECT value, time_ns FROM stream WHERE hash = ?", (digest,)
                    ).fetchone()
                    if row and end <= row[1]:
                        continue
                    conn.execute(
                        "INSERT OR REPLACE INTO stream VALUES (?, ?, ?)", (digest, current, end)
                    )
                    if row is None and start // 1_000_000 < first_cover:
                        continue  # Usage from before this receiver: baseline only.
                    previous = int(row[0]) if row else 0
                    amount = current - previous if current >= previous else current
                if not amount:
                    continue
                group = groups.setdefault(
                    (session, model), {"tokens": {}, "cost": 0, "time": end // 1_000_000}
                )
                group["time"] = max(group["time"], end // 1_000_000)
                if metric == _COST_METRIC:
                    group["cost"] += amount
                else:
                    category = _CATEGORIES[kind]
                    group["tokens"][category] = group["tokens"].get(category, 0) + amount
            records: list[dict] = []
            for (session, model), group in sorted(groups.items(), key=lambda g: g[1]["time"]):
                key = "cost:" + self.state.hash("cost", session, model or "")
                cost = self.state.get(key)
                if group["cost"]:
                    cost = (cost or 0) + group["cost"]
                    self.state.set(key, cost)
                records += self.state.add_usage(
                    session,
                    model,
                    group["tokens"],
                    group["time"],
                    max(cover, group["time"]),
                    cost,
                    bool(group["cost"]),
                )
            if remote and points:
                records.append({"type": "report", "observed_at_ms": now})
            self.state.enqueue("claude", records)

    def pick_up_statusline(self) -> None:
        """Queue allowances that changed since they were last queued."""
        path = os.path.join(os.path.dirname(self._database_path()), STATUSLINE_FILE)
        observed_windows = _load(path)
        now = self.clock_ms()
        with self.state.transaction():
            records = []
            for name, seconds in WINDOWS.items():
                entry = _window(observed_windows.get(name))
                if entry is None:
                    continue
                observed = observed_windows[name].get("observed_at_ms")
                if type(observed) is not int or not 0 < observed <= now + MAX_FUTURE_MS:
                    continue
                identity = [entry["used_percentage"], entry["resets_at"]]
                if self.state.get(f"claude_sent_{name}") == identity:
                    continue
                resets = entry["resets_at"]
                if resets is not None and resets * 1000 > now + 399 * 86_400_000:
                    resets = None
                records.append(
                    {
                        "type": "quota",
                        "limit_id": name,
                        "observed_at_ms": observed,
                        "percent_used": entry["used_percentage"],
                        "window_seconds": seconds,
                        "resets_at_ms": None if resets is None else resets * 1000,
                        "plan": self.plan,
                    }
                )
                self.state.set(f"claude_sent_{name}", identity)
            self.state.enqueue("claude", records)

    def _database_path(self) -> str:
        return self.state.query("PRAGMA database_list")[0][2]


def _window(value: object) -> dict | None:
    if not isinstance(value, dict):
        return None
    used, resets = value.get("used_percentage"), value.get("resets_at")
    if type(used) not in (int, float) or not 0 <= used <= 100:
        return None
    if type(resets) not in (int, float) or not 1 <= resets < 10**11:
        resets = None
    return {"used_percentage": used, "resets_at": None if resets is None else int(resets)}


def _load(path: str) -> dict:
    try:
        with open(path, "rb") as handle:
            value = json.loads(handle.read(65536))
    except (OSError, ValueError, RecursionError):
        return {}
    return value if isinstance(value, dict) else {}


def statusline(raw: bytes, directory: str, now_ms: int) -> str:
    """Save the allowances from status line JSON and return the text to show."""
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        return ""
    limits = data.get("rate_limits") if isinstance(data, dict) else None
    if not isinstance(limits, dict):
        return ""
    current = {name: _window(limits.get(name)) for name in WINDOWS}
    text = " · ".join(
        f"{label} {round(current[name]['used_percentage'])}%"
        for name, label in (("five_hour", "5h"), ("seven_day", "7d"))
        if current[name]
    )
    if not text:
        return ""
    os.makedirs(directory, mode=0o700, exist_ok=True)
    path = os.path.join(directory, STATUSLINE_FILE)
    saved = _load(path)
    for name, entry in current.items():
        if entry is None:
            continue
        old = _window(saved.get(name))
        if old is not None:
            # An idle session repeats old figures. Usage in one window only rises.
            before = (old["resets_at"] or 0, old["used_percentage"])
            if (entry["resets_at"] or 0, entry["used_percentage"]) <= before:
                continue
        saved[name] = entry | {"observed_at_ms": now_ms}
    descriptor, temporary = tempfile.mkstemp(dir=directory, prefix=".statusline-")
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(saved, handle)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return text


class _TooLarge(Exception):
    pass


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 10

    def log_message(self, *args: object) -> None:
        pass  # Request lines are never logged.

    def _reply(self, status: int) -> None:
        body = b"{}"
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        if self.close_connection:
            self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def _body(self) -> bytes:
        encoding = self.headers.get("Transfer-Encoding", "").strip().lower()
        if not encoding:
            length = int(self.headers.get("Content-Length", "0"))
            if length < 0:
                raise ValueError
            if length > MAX_BODY_BYTES:
                raise _TooLarge
            data = self.rfile.read(length)
            if len(data) != length:
                raise ValueError
            return data
        if encoding != "chunked":
            raise ValueError
        data = bytearray()
        while True:
            size = int(self.rfile.readline(64).split(b";")[0], 16)
            if size < 0:
                raise ValueError
            if not size:
                while self.rfile.readline(1024) not in (b"\r\n", b"\n", b""):
                    pass
                return bytes(data)
            if len(data) + size > MAX_BODY_BYTES:
                raise _TooLarge
            chunk = self.rfile.read(size)
            if len(chunk) != size:
                raise ValueError
            data += chunk
            self.rfile.readline(3)

    def _trusted(self) -> bool:
        """Refuse browser requests. Another computer must send the key.

        On loopback the host must be loopback too, which stops DNS rebinding.
        """
        host = self.headers.get("Host", "").rsplit(":", 1)[0].strip("[]").lower()
        if "Origin" in self.headers:
            return False
        if ipaddress.ip_address(self.client_address[0]).is_loopback and not isinstance(self.connection, ssl.SSLSocket):
            return host in ("127.0.0.1", "localhost", "::1")
        headers = self.headers.get_all(KEY_HEADER, [])
        return len(headers) == 1 and self.server.has_key(headers[0])

    def do_POST(self) -> None:
        trusted = self._trusted()
        if not trusted and not ipaddress.ip_address(self.client_address[0]).is_loopback:
            self.close_connection = True  # Read nothing from a sender without the key.
            self._reply(403)
            return
        if not trusted or self.path != "/v1/metrics":
            # Read and discard, so that the reply is not lost to a reset.
            try:
                self._body()
            except (_TooLarge, ValueError):
                self.close_connection = True
            self.close_connection = self.close_connection or not trusted
            self._reply(200 if trusted else 403)
            return
        try:
            body = self._body()
            kind = self.headers.get("Content-Type", "").split(";")[0].strip().lower()
            if kind != "application/json":
                self._reply(415)
                return
            if self.headers.get("Content-Encoding", "").strip().lower() == "gzip":
                inflater = zlib.decompressobj(16 + zlib.MAX_WBITS)
                body = inflater.decompress(body, MAX_BODY_BYTES + 1)
                if len(body) > MAX_BODY_BYTES or inflater.unconsumed_tail:
                    raise _TooLarge
                if not inflater.eof:
                    raise ValueError
            payload = json.loads(body)
        except _TooLarge:
            self.close_connection = True
            self._reply(413)
            return
        except (ValueError, RecursionError, zlib.error):
            self.close_connection = True
            self._reply(400)
            return
        try:
            remote = not ipaddress.ip_address(self.client_address[0]).is_loopback
            self.server.collector.ingest_metrics(payload, remote)
            if self.server.codex:
                self.server.codex.ingest_metrics(payload, remote)
        except Exception as error:  # The exporter retries. Log the type only.
            _log.warning("metrics not stored: %s", type(error).__name__)
            self._reply(503)
            return
        self._reply(200)


class Receiver(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(
        self,
        host: str,
        port: int,
        collector: ClaudeCollector,
        key: str | None = None,
        codex: object = None,
        tls: ssl.SSLContext | None = None,
    ) -> None:
        if ":" in host:
            self.address_family = socket.AF_INET6
        self.collector = collector
        self.tls = tls
        self._key = key
        self.codex = codex
        self._slots = threading.BoundedSemaphore(MAX_CONNECTIONS)
        super().__init__((host, port), _Handler)

    def finish_request(self, request, client_address):
        # Handshake inside the bounded worker, never on the accept thread.
        request.settimeout(_Handler.timeout)
        try:
            if ipaddress.ip_address(client_address[0]).is_loopback:
                if self.tls is None or request.recv(1, socket.MSG_PEEK) != b"\x16":
                    return super().finish_request(request, client_address)
            if self.tls is None:
                return  # Never parse cleartext on a network connection.
            with self.tls.wrap_socket(request, server_side=True) as stream:
                super().finish_request(stream, client_address)
        except OSError:
            return  # Includes failed TLS handshakes and disconnected clients.

    def verify_request(self, request: object, client_address: tuple) -> bool:
        """Drop internet addresses, and other computers when there is no key."""
        sender = ipaddress.ip_address(client_address[0])
        return sender.is_loopback or (self._key is not None and sender.is_private)

    def process_request(self, request: object, client_address: object) -> None:
        if not self._slots.acquire(blocking=False):
            self.shutdown_request(request)  # The exporter tries again.
            return
        super().process_request(request, client_address)

    def process_request_thread(self, request: object, client_address: object) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()

    def has_key(self, value: str) -> bool:
        return self._key is not None and hmac.compare_digest(
            value.encode("utf-8", "replace"), self._key.encode()
        )

    def handle_error(self, request: object, client_address: object) -> None:
        _log.warning("receiver connection failed")
