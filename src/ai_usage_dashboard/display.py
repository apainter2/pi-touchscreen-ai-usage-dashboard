"""Display power service: dim, turn off and wake the panel.

Controller is the state machine. It only sees an injected monotonic clock, a
backlight object (configure, normal, dim, off) and a touch device (fileno,
drain, contacts, resync, grab, ungrab, close). Link talks to the backend. A
backend that is missing or misbehaving never stops the controller.
"""

from __future__ import annotations

import errno
import json
import logging
import os
import select
import signal
import socket
import struct
import time
from collections.abc import Callable

from . import backlight as backlight_module
from . import evdev_input
from .config import Config, DisplayConfig, validate_display_policy

NORMAL = "normal"
DIMMED = "dimmed"
OFF = "off"
WAKING = "waking"
FAULT = "fault"

RETRY_SECONDS = 60.0
RESCAN_SECONDS = 2.0
RESTORE_RETRY_SECONDS = 1.0
IDLE_SECONDS = 3600.0
LOOP_SECONDS = 5.0
MAX_BACKOFF_SECONDS = 30.0
MAX_MESSAGE_BYTES = 4096
_CREDENTIALS = struct.Struct("3i")  # pid, uid, gid

_log = logging.getLogger(__name__)


class Controller:
    def __init__(
        self,
        policy: DisplayConfig,
        backlight,
        open_touch: Callable[[], object],
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.policy = policy
        self.backlight = backlight
        self.touch = None
        self.state = FAULT
        self._open_touch = open_touch
        self._clock = clock
        self._grabbed = False
        self._restore_due = False
        self._last_input = clock()
        self._retry_at = float("-inf")
        self._rescan_at = float("-inf")
        backlight.configure(policy.normal_percent, policy.dim_percent)
        self._restore()

    def report(self) -> tuple[str, int]:
        """Return the state and the brightness as a percentage of normal."""
        percent = {DIMMED: self.policy.dim_percent, OFF: 0}.get(self.state, 100)
        return self.state, percent

    def timeout(self) -> float:
        """Seconds until tick() has something to do without any new input."""
        now = self._clock()
        if self._restore_due:
            return RESTORE_RETRY_SECONDS
        if self.touch is None:
            return max(0.0, self._rescan_at - now)
        if (
            self.state in (NORMAL, DIMMED)
            and not self.policy.always_on
            and not self.touch.contacts
        ):
            minutes = (
                self.policy.dim_after_minutes
                if self.state == NORMAL
                else self.policy.off_after_minutes
            )
            return max(0.0, max(self._last_input + 60 * minutes, self._retry_at) - now)
        return IDLE_SECONDS

    def tick(self) -> None:
        """Handle pending input and any timer that is due."""
        if self._restore_due:
            self._restore()
        if self.touch is None:
            self._rescan()
        if self.touch is None:
            return
        try:
            self._step()
        except OSError as error:
            self._fail(error)

    def apply_policy(self, policy: DisplayConfig) -> None:
        if policy == self.policy:
            return
        self.policy = policy
        self.backlight.configure(policy.normal_percent, policy.dim_percent)
        self._last_input = self._clock()
        self._retry_at = float("-inf")
        self._restore()
        if self.state in (OFF, WAKING):
            self.state = WAKING
            try:
                self._release()
            except OSError as error:
                self._fail(error)
        elif self.state == DIMMED:
            self.state = NORMAL

    def shutdown(self) -> None:
        self._restore()
        self._close_touch()

    def _restore(self) -> None:
        try:
            self.backlight.normal()
        except OSError:
            if not self._restore_due:
                _log.error("backlight restore failed: retrying")
            self._restore_due = True
        else:
            self._restore_due = False

    def _close_touch(self) -> None:
        touch, self.touch = self.touch, None
        self._grabbed = False  # Closing releases the grab.
        if touch is not None:
            try:
                touch.close()
            except OSError:
                pass

    def _fail(self, error: OSError) -> None:
        _log.warning("input device failed: %s", type(error).__name__)
        self._restore()  # Light first, then let go of the device.
        self.state = FAULT
        self._close_touch()
        self._rescan_at = self._clock() + RESCAN_SECONDS

    def _rescan(self) -> None:
        now = self._clock()
        if now < self._rescan_at:
            return
        self._rescan_at = now + RESCAN_SECONDS
        try:
            self.touch = self._open_touch()
            if self.touch is not None:
                self.touch.resync()
        except OSError:
            self._close_touch()
        if self.touch is not None:
            self.state = NORMAL
            self._last_input = now
            self._retry_at = float("-inf")

    def _input(self) -> None:
        self._last_input = self._clock()
        self._retry_at = float("-inf")
        if self.state == OFF:
            self._restore()
            self.state = WAKING
        elif self.state == DIMMED:
            self._restore()
            self.state = NORMAL

    def _step(self) -> None:
        if self.touch.drain() or self.touch.contacts:
            self._input()
        if self.state == WAKING:
            self._release()
            return
        if self.state == OFF or self.policy.always_on:
            return
        now = self._clock()
        idle = now - self._last_input
        if now < self._retry_at:
            return
        if self.state == NORMAL and idle >= 60 * self.policy.dim_after_minutes:
            self._dim()
        if self.state == DIMMED and idle >= 60 * self.policy.off_after_minutes:
            self._shut_off()

    def _release(self) -> None:
        """Leave waking once the panel is lit and no contact is down."""
        if self._restore_due or self.touch.contacts:
            return
        self.touch.drain()
        self.touch.resync()
        if self.touch.contacts:
            return
        if self._grabbed:
            self.touch.ungrab()
            self._grabbed = False
        self.state = NORMAL
        self._last_input = self._clock()

    def _dim(self) -> None:
        try:
            self.backlight.dim()
        except OSError:
            _log.warning("backlight dim failed")
            self._retry_at = self._clock() + RETRY_SECONDS
            self._restore()
            return
        self.state = DIMMED

    def _contact_pending(self) -> bool:
        activity = self.touch.drain()
        self.touch.resync()
        return activity or bool(self.touch.contacts)

    def _shut_off(self) -> None:
        if self._contact_pending():
            self._input()
            return
        try:
            self.touch.grab()
        except OSError as error:
            if error.errno == errno.ENODEV:
                raise
            _log.warning("touchscreen grab failed")
            self._retry_at = self._clock() + RETRY_SECONDS
            return
        self._grabbed = True
        if self._contact_pending():
            self.touch.ungrab()
            self._grabbed = False
            self._input()
            return
        try:
            self.backlight.off()
        except OSError:
            _log.warning("backlight off failed")
            self._retry_at = self._clock() + RETRY_SECONDS
            try:
                self.backlight.dim()
            except OSError:
                self._restore()
                self.state = NORMAL
            self.touch.ungrab()
            self._grabbed = False
            return
        self.state = OFF


def parse_policy(line: bytes) -> DisplayConfig | None:
    """Return the validated policy from one backend message, or None."""
    try:
        value = json.loads(line)
        if not isinstance(value, dict) or value.get("type") != "policy":
            return None
        return validate_display_policy(value.get("display"))
    except (ValueError, RecursionError, TypeError):  # ConfigError is a ValueError.
        return None


class Link:
    """Client end of the control socket, with bounded reconnect backoff.

    The peer must be root or the account that owns the socket directory.
    """

    def __init__(self, path: str, clock: Callable[[], float] = time.monotonic) -> None:
        self.path = path
        self.sock: socket.socket | None = None
        self._clock = clock
        self._backoff = 1.0
        self._retry_at = float("-inf")
        self._buffer = b""
        self._sent: tuple[str, int] | None = None

    def retry_in(self) -> float:
        return IDLE_SECONDS if self.sock else max(0.0, self._retry_at - self._clock())

    def connect(self) -> None:
        """Connect if disconnected and a retry is due."""
        if self.sock or self._clock() < self._retry_at:
            return
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            sock.settimeout(1.0)
            sock.connect(self.path)
            raw = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, _CREDENTIALS.size)
            owner = os.stat(os.path.dirname(self.path) or ".").st_uid
            if _CREDENTIALS.unpack(raw)[1] not in (0, owner):
                raise OSError("unexpected peer account")
        except OSError:
            sock.close()
            self._wait()
            return
        self.sock = sock
        self._buffer = b""
        self._sent = None

    def _wait(self) -> None:
        self._retry_at = self._clock() + self._backoff
        self._backoff = min(MAX_BACKOFF_SECONDS, 2 * self._backoff)

    def close(self) -> None:
        if self.sock:
            self.sock.close()
            self.sock = None
            self._wait()

    def receive(self) -> list[DisplayConfig]:
        """Read once from a readable socket and return the valid policies."""
        try:
            data = self.sock.recv(4096)
        except OSError:
            data = b""
        if not data:
            self.close()
            return []
        *lines, self._buffer = (self._buffer + data).split(b"\n")
        if any(len(line) > MAX_MESSAGE_BYTES for line in (*lines, self._buffer)):
            self.close()
            return []
        policies = []
        for line in lines:
            policy = parse_policy(line)
            if policy is None:
                _log.warning("ignored an invalid message from the backend")
            else:
                self._backoff = 1.0
                policies.append(policy)
        return policies

    def send(self, state: tuple[str, int]) -> None:
        """Send the state if it changed or has not been sent on this connection."""
        if not self.sock or state == self._sent:
            return
        message = {"type": "state", "state": state[0], "brightness_percent": state[1]}
        try:
            self.sock.sendall(json.dumps(message, separators=(",", ":")).encode() + b"\n")
        except OSError:
            self.close()
            return
        self._sent = state


def serve_once(controller: Controller, link: Link, wake_fd: int | None, limit: float) -> None:
    """One turn of the service loop: wait, apply policy, act, report."""
    link.connect()
    watched: list = [] if wake_fd is None else [wake_fd]
    if controller.touch is not None:
        watched.append(controller.touch.fileno())
    if link.sock:
        watched.append(link.sock)
    timeout = max(0.0, min(controller.timeout(), link.retry_in(), limit))
    try:
        ready, _, _ = select.select(watched, [], [], timeout)
    except (OSError, ValueError):
        ready = []  # A descriptor went bad. tick() or receive() will notice.
        time.sleep(0.1)
    if wake_fd is not None and wake_fd in ready:
        os.read(wake_fd, 512)
    if link.sock and link.sock in ready:
        for policy in link.receive():
            controller.apply_policy(policy)
    controller.tick()
    link.send(controller.report())


def _backlight(config: Config) -> backlight_module.Backlight:
    return backlight_module.Backlight(
        backlight_module.discover(config.display.backlight),
        config.display.normal_percent,
        config.display.dim_percent,
    )


def restore(config: Config) -> int:
    """Set normal brightness and exit, for the service manager's stop hook."""
    _backlight(config).normal()
    return 0


def run(config: Config, notify: Callable[[str], None], watchdog_seconds: float) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    stopping = []
    wake_read, wake_write = os.pipe()
    os.set_blocking(wake_read, False)
    os.set_blocking(wake_write, False)
    signal.set_wakeup_fd(wake_write)
    for number in (signal.SIGTERM, signal.SIGINT):
        signal.signal(number, lambda *_: stopping.append(True))
    controller = Controller(
        config.display,
        _backlight(config),
        lambda: evdev_input.find_touchscreen(config.display.touchscreen),
    )
    link = Link(config.server.control_socket)
    limit = min(LOOP_SECONDS, watchdog_seconds)
    try:
        controller.tick()
        notify("READY=1")
        while not stopping:
            serve_once(controller, link, wake_read, limit)
            notify("WATCHDOG=1")
    finally:
        notify("STOPPING=1")
        controller.shutdown()
        link.close()
        signal.set_wakeup_fd(-1)
        os.close(wake_read)
        os.close(wake_write)
    return 0
