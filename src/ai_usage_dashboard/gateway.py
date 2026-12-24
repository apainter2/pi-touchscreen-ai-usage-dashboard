"""Read-only LiteLLM client and poller.

Only the fields named in _record are read from a spend row. Nothing else from a
response is stored or logged. The credential is read for each poll, is held only
in local variables and never appears in a log or an error.
"""

from __future__ import annotations

import hashlib
import http.client
import json
import logging
import os
import socket
import sqlite3
import ssl
import stat
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from urllib.parse import urlencode, urlsplit

from . import storage
from .config import LiteLLMConfig
from .ingest import GATEWAY_PROVIDER

DISABLED = "disabled"
CHECKING = "checking"
ONLINE = "online"
OFFLINE = "offline"
INVALID_ADDRESS = "invalid_address"
KEY_MISSING = "key_missing"
KEY_REJECTED = "key_rejected"
UNSUPPORTED = "unsupported"
INCOMPLETE = "incomplete"

PAGE_SIZE = 200
MAX_PAGES = 2000
MAX_RESPONSE_BYTES = 8 * 1_048_576
BACKFILL_MS = 5 * storage.DAY_MS
MARGIN_MS = 14 * 3_600_000
# The network can start after this service, and a gateway can be switched on later.
OFFLINE_RETRY_SECONDS = 30

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_log = logging.getLogger(__name__)

# (url, headers, timeout_seconds, max_bytes) -> (status, body)
Transport = Callable[[str, dict, float, int], tuple[int, bytes]]


class ResponseTooLarge(Exception):
    pass


def http_transport(url: str, headers: dict, timeout: float, max_bytes: int) -> tuple[int, bytes]:
    """GET once. Redirects are returned as a status and never followed."""
    parts = urlsplit(url)
    if parts.scheme == "https":
        connection = http.client.HTTPSConnection(
            parts.hostname, parts.port, timeout=timeout, context=ssl.create_default_context()
        )
    elif parts.scheme == "http":
        connection = http.client.HTTPConnection(parts.hostname, parts.port, timeout=timeout)
    else:
        raise ValueError("unsupported scheme")
    deadline = time.monotonic() + 4 * timeout
    try:
        target = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
        connection.request("GET", target, headers=headers)
        response = connection.getresponse()
        if response.status != 200:
            return response.status, b""
        body = bytearray()
        while chunk := response.read1(65536):
            body += chunk
            if len(body) > max_bytes:
                raise ResponseTooLarge
            if time.monotonic() > deadline:
                raise TimeoutError
        return response.status, bytes(body)
    finally:
        connection.close()


def _short_hash(*parts: str) -> str:
    return hashlib.sha256("\0".join(parts).encode()).hexdigest()[:16]


def _read_credential(path: str) -> str | None:
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077:
            return None
        raw = os.read(descriptor, 4097)
    except OSError:
        return None
    finally:
        os.close(descriptor)
    value = raw.strip()
    if not value or len(raw) > 4096 or not all(32 < byte < 127 for byte in value):
        return None
    return value.decode("ascii")


def _count(value: object) -> int | None:
    return value if type(value) is int and 0 <= value <= 10**15 else None


def _timestamp_ms(value: object) -> int | None:
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value)
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=UTC)
        return (moment - _EPOCH) // timedelta(milliseconds=1)
    except (ValueError, OverflowError):
        return None


def _record(row: object) -> storage.GatewayRecord | None:
    if not isinstance(row, dict):
        return None
    request_id = row.get("request_id")
    observed = _timestamp_ms(row.get("startTime"))
    if not isinstance(request_id, str) or not 0 < len(request_id) <= 256 or observed is None:
        return None
    model = row.get("model_group") or row.get("model")
    if not isinstance(model, str) or not model.isprintable():
        model = None
    spend = row.get("spend")
    if type(spend) not in (int, Decimal) or not 0 <= spend < 10**9:
        spend = None
    return storage.GatewayRecord(
        request_id,
        observed,
        model[:128] if model else None,
        _count(row.get("prompt_tokens")),
        _count(row.get("completion_tokens")),
        _count(row.get("total_tokens")),
        None if spend is None else Decimal(spend),
    )


def _sql_time(at_ms: int) -> str:
    return (_EPOCH + timedelta(milliseconds=at_ms)).strftime("%Y-%m-%d %H:%M:%S")


@dataclass(frozen=True)
class GatewayStatus:
    readiness: str
    spend_state: str
    checked_at_ms: int | None
    last_success_ms: int | None

    @property
    def visible(self) -> bool:
        return self.readiness == ONLINE


class GatewayPoller:
    def __init__(
        self,
        config: LiteLLMConfig,
        database: str,
        gap_seconds: int = 300,
        *,
        transport: Transport = http_transport,
        clock_ms: Callable[[], int] = lambda: time.time_ns() // 1_000_000,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self.config = config
        self.enabled = bool(config.base_url)
        self._database = database
        self._transport = transport
        self._clock_ms = clock_ms
        self._monotonic = monotonic
        base = config.base_url.rstrip("/")
        self._base = base
        self.gateway_id = _short_hash(base)
        self.coverage_source = f"{GATEWAY_PROVIDER}:" + _short_hash(
            base, config.scope_type, config.scope_id
        )[:12]
        # Consecutive successful polls must count as continuous coverage.
        self.gap_ms = 1000 * max(
            gap_seconds, 2 * config.spend_interval_seconds + config.timeout_seconds
        )
        initial = CHECKING if self.enabled else DISABLED
        self._readiness = initial
        self._spend_state = initial
        self._checked_at_ms: int | None = None
        self._last_good_ms: int | None = None
        self._readiness_due = 0.0
        self._spend_due = 0.0
        self._lock = threading.Lock()
        self._spend_lock = threading.Lock()
        self._in_flight: threading.Event | None = None
        self._wake = threading.Event()

    def __repr__(self) -> str:
        return f"GatewayPoller(readiness={self._readiness!r}, spend={self._spend_state!r})"

    def snapshot(self) -> GatewayStatus:
        with self._lock:
            return GatewayStatus(
                self._readiness, self._spend_state, self._checked_at_ms, self._last_good_ms
            )

    def wake(self) -> None:
        self._wake.set()

    def _fetch(self, url: str, headers: dict, retries: list[int]) -> tuple[str | None, object]:
        """Return (None, parsed JSON) or (failure state, None).

        retries is a one-item budget shared by every request of one check.
        """
        while True:
            try:
                status, body = self._transport(
                    url, headers, self.config.timeout_seconds, MAX_RESPONSE_BYTES
                )
            except ResponseTooLarge:
                return INCOMPLETE, None
            except socket.gaierror as error:
                if error.errno == socket.EAI_NONAME:
                    return INVALID_ADDRESS, None
                failure = OFFLINE
            except ssl.SSLCertVerificationError:
                return INVALID_ADDRESS, None
            except OSError:
                failure = OFFLINE
            except (ValueError, http.client.InvalidURL):
                return INVALID_ADDRESS, None
            except Exception:  # The message could repeat a header, so drop it.
                failure = OFFLINE
            else:
                if status == 200:
                    try:
                        return None, json.loads(body, parse_float=Decimal)
                    except (ValueError, RecursionError, ArithmeticError):
                        return INCOMPLETE, None
                if status in (401, 403):
                    return KEY_REJECTED, None
                if status in (404, 405):
                    return UNSUPPORTED, None
                if 300 <= status < 400:
                    return INVALID_ADDRESS, None
                if status < 500:
                    return INCOMPLETE, None
                failure = OFFLINE
            if not retries[0]:
                return failure, None
            retries[0] -= 1

    def check_readiness(self) -> str:
        """Check now. Concurrent callers share one in-flight check."""
        if not self.enabled:
            return DISABLED
        with self._lock:
            pending = self._in_flight
            if pending is None:
                self._in_flight = threading.Event()
        if pending is not None:
            pending.wait()
            return self.snapshot().readiness
        state = OFFLINE
        try:
            failure, payload = self._fetch(f"{self._base}/health/readiness", {}, [1])
            if failure in (INVALID_ADDRESS, UNSUPPORTED):
                state = failure
            elif (
                failure is None
                and isinstance(payload, dict)
                and payload.get("status") in ("healthy", "connected")
            ):
                state = ONLINE
        finally:
            with self._lock:
                recovered = state == ONLINE and self._readiness != ONLINE
                if state != self._readiness:
                    _log.info("gateway readiness: %s", state)
                self._readiness = state
                self._checked_at_ms = self._clock_ms()
                interval = self.config.readiness_interval_seconds
                if state != ONLINE:
                    interval = min(interval, OFFLINE_RETRY_SECONDS)
                self._readiness_due = self._monotonic() + interval
                if recovered:
                    self._spend_due = 0.0
                done, self._in_flight = self._in_flight, None
            done.set()
            if recovered:
                self.wake()
        return state

    def poll_spend(self) -> str:
        if not self.enabled:
            return DISABLED
        with self._spend_lock:
            state = OFFLINE
            try:
                state = self._poll()
            except sqlite3.Error:
                _log.warning("gateway records could not be stored")
                state = INCOMPLETE
            finally:
                with self._lock:
                    if state != self._spend_state:
                        _log.info("gateway spend: %s", state)
                    self._spend_state = state
                    self._spend_due = self._monotonic() + self.config.spend_interval_seconds
            return state

    def _poll(self) -> str:
        key = _read_credential(self.config.credential_file)
        if key is None:
            return KEY_MISSING
        headers = {"Authorization": f"Bearer {key}"}
        now = self._clock_ms()
        since = now - BACKFILL_MS
        if self._last_good_ms is not None:
            since = max(since, self._last_good_ms - 1000 * self.config.spend_overlap_seconds)
        scope = "api_key" if self.config.scope_type == "key" else "user_id"
        query = {
            "start_date": _sql_time(since - MARGIN_MS),
            "end_date": _sql_time(now + MARGIN_MS),
            "page_size": PAGE_SIZE,
            scope: self.config.scope_id,
        }
        retries = [1]
        seen: set[str] = set()
        unreadable = False
        conn = storage.connect(self._database)
        try:
            for page in range(1, MAX_PAGES + 1):
                url = f"{self._base}/spend/logs/v2?{urlencode(query | {'page': page})}"
                failure, payload = self._fetch(url, headers, retries)
                if failure:
                    return failure
                rows = payload.get("data") if isinstance(payload, dict) else None
                if not isinstance(rows, list):
                    return INCOMPLETE
                if not rows:
                    break
                records = [_record(row) for row in rows]
                unreadable = unreadable or None in records
                records = [item for item in records if item is not None]
                identifiers = {item.request_id for item in records}
                if identifiers and identifiers <= seen:
                    return INCOMPLETE  # The server is repeating pages.
                seen |= identifiers
                storage.upsert_gateway_requests(
                    conn,
                    self.gateway_id,
                    self.config.scope_type,
                    self.config.scope_id,
                    [item for item in records if since <= item.observed_at_ms <= now],
                    now,
                )
                total_pages = payload.get("total_pages")
                if (
                    not payload.get("total_is_capped")
                    and type(total_pages) is int
                    and page >= total_pages
                ):
                    break
            else:
                return INCOMPLETE
            if unreadable:
                return INCOMPLETE
            storage.record_coverage(
                conn, self.coverage_source, GATEWAY_PROVIDER, since, now, self.gap_ms
            )
        finally:
            conn.close()
        with self._lock:
            self._last_good_ms = now
        return ONLINE

    def tick(self) -> float:
        """Run whatever is due. Return the seconds until the next action."""
        if not self.enabled:
            return 3600.0
        if self._monotonic() >= self._readiness_due:
            self.check_readiness()
        online = self.snapshot().readiness == ONLINE
        if online and self._monotonic() >= self._spend_due:
            self.poll_spend()
        due = self._readiness_due
        if online:
            due = min(due, self._spend_due)
        return max(0.5, due - self._monotonic())

    def run(self, stop: threading.Event) -> None:
        """Poll until stop is set. Call wake() after setting it."""
        while not stop.is_set():
            self._wake.clear()
            try:
                delay = self.tick()
            except Exception as error:  # Log the type only, never the message.
                _log.error("gateway poll failed: %s", type(error).__name__)
                delay = 30.0
            if not stop.is_set():
                self._wake.wait(delay)
