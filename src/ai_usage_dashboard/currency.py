"""Fetch the daily exchange rate for showing costs in another currency.

Costs are stored in USD. The European Central Bank publishes rates against the
euro once per working day, so the USD rate is a quotient of two of them. The
request carries no dashboard data. After a failure the last rate stays in use.
"""

from __future__ import annotations

import http.client
import logging
import re
import sqlite3
import threading
from collections.abc import Callable
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from . import storage
from .gateway import ResponseTooLarge, Transport, http_transport

URL = "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml"
SETTING = "exchange_rate"

# Rates appear at about 16:00 in Frankfurt on working days. Ten minutes are left
# for delay. If the new rate is late, it is tried again every 15 minutes for two
# hours. After that, as on a bank holiday, a few checks a day are enough.
ZONE = ZoneInfo("Europe/Berlin")
CHECK_AT = time(16, 10)
RETRY = timedelta(minutes=15)
RETRY_FOR = timedelta(hours=2)
SLOW_RETRY = timedelta(hours=6)
POLL_SECONDS = 60
TIMEOUT_SECONDS = 10
MAX_BYTES = 65_536

_DATE = re.compile(rb"""\btime=['"](\d{4}-\d{2}-\d{2})['"]""")
_RATE = re.compile(rb"""\bcurrency=['"]([A-Z]{3})['"]\s+rate=['"]([0-9.]{1,16})['"]""")

_log = logging.getLogger(__name__)


def parse_rate(body: bytes, code: str) -> tuple[str, str] | None:
    """Return (units of the currency per USD, publication date), or None."""
    found = _DATE.search(body)
    rates = {name.decode(): value.decode() for name, value in _RATE.findall(body)}
    if found is None or code not in rates or "USD" not in rates:
        return None
    try:
        published = date.fromisoformat(found[1].decode()).isoformat()
        rate = Decimal(rates[code]) / Decimal(rates["USD"])
    except (ValueError, InvalidOperation, ZeroDivisionError):
        return None
    if not Decimal("0.001") < rate < Decimal("1000"):
        return None
    return f"{rate:.6f}", published


def latest_check(now: datetime) -> datetime:
    """Return the newest scheduled check that is not after now."""
    local = now.astimezone(ZONE)
    day = local.date()
    if local.time() < CHECK_AT:
        day -= timedelta(days=1)
    while day.weekday() > 4:
        day -= timedelta(days=1)
    return datetime.combine(day, CHECK_AT, ZONE)


def is_due(
    now: datetime, published: str | None, attempted: datetime | None, succeeded: bool
) -> bool:
    """Decide whether to ask for a rate, given the last one and the last attempt."""
    check = latest_check(now)
    if published is not None and published >= check.date().isoformat():
        return False
    if attempted is None or attempted < check:
        return True
    quick = not succeeded or now - check < RETRY_FOR
    return now - attempted >= (RETRY if quick else SLOW_RETRY)


def current(conn: sqlite3.Connection, code: str) -> dict:
    """Return the currency to show. Without a rate, that is USD."""
    saved = storage.get_setting(conn, SETTING)
    if code != "USD" and isinstance(saved, dict) and saved.get("code") == code:
        return {"code": code, "rate": saved["rate"], "rate_date": saved["date"]}
    return {"code": "USD", "rate": "1", "rate_date": None}


class RateUpdater:
    def __init__(
        self,
        code: str,
        database: str,
        clock_ms: Callable[[], int],
        transport: Transport = http_transport,
    ) -> None:
        self.code = code
        self.database = database
        self.clock_ms = clock_ms
        self.transport = transport

    def update(self) -> bool:
        try:
            status, body = self.transport(URL, {}, TIMEOUT_SECONDS, MAX_BYTES)
            found = parse_rate(body, self.code) if status == 200 else None
            if found is None:
                _log.warning("exchange rate not available")
                return False
            conn = storage.connect(self.database)
            try:
                value = {"code": self.code, "rate": found[0], "date": found[1]}
                storage.set_setting(conn, SETTING, value, self.clock_ms())
            finally:
                conn.close()
            return True
        except (OSError, http.client.HTTPException, ResponseTooLarge, sqlite3.Error) as error:
            _log.warning("exchange rate not updated: %s", type(error).__name__)
            return False

    def run(self, stop: threading.Event) -> None:
        attempted, succeeded = None, False
        while not stop.is_set():
            now = datetime.fromtimestamp(self.clock_ms() / 1000, UTC)
            if is_due(now, self._published(), attempted, succeeded):
                attempted, succeeded = now, self.update()
            stop.wait(POLL_SECONDS)

    def _published(self) -> str | None:
        try:
            conn = storage.connect(self.database)
            try:
                return current(conn, self.code)["rate_date"]
            finally:
                conn.close()
        except sqlite3.Error:
            return None
