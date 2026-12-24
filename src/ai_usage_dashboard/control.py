"""Unix socket link to the display service: policy out, panel state in.

Messages are newline-delimited JSON. Only one peer account is accepted, checked
with SO_PEERCRED, and the newest connection from it replaces any earlier one.
"""

from __future__ import annotations

import json
import logging
import os
import selectors
import socket
import stat
import struct
import threading
from collections.abc import Callable

STATES = ("normal", "dimmed", "off", "waking", "fault")
MAX_LINE_BYTES = 256
_CREDENTIALS = struct.Struct("3i")  # pid, uid, gid

_log = logging.getLogger(__name__)


def parse_state(line: bytes) -> dict | None:
    """Return the validated state message without its type, or None."""
    try:
        value = json.loads(line)
    except (ValueError, RecursionError):
        return None
    if not isinstance(value, dict) or set(value) != {"type", "state", "brightness_percent"}:
        return None
    state, percent = value["state"], value["brightness_percent"]
    if value["type"] != "state" or state not in STATES:
        return None
    if type(percent) is not int or not 0 <= percent <= 100:
        return None
    return {"state": state, "brightness_percent": percent}


class ControlServer:
    """load_policy returns the effective display policy as a dictionary.

    It is polled, so a change saved by another process is also sent.
    """

    def __init__(
        self,
        path: str,
        allowed_uid: int | None,
        load_policy: Callable[[], dict],
        poll_seconds: float = 2.0,
    ) -> None:
        self.path = path
        self._allowed_uid = allowed_uid
        self._load_policy = load_policy
        self._poll_seconds = poll_seconds
        self._state: dict | None = None
        self._policy: dict | None = None
        self._revision = 0
        self._client: socket.socket | None = None
        self._buffer = b""
        self._stop = threading.Event()
        try:
            if stat.S_ISSOCK(os.lstat(path).st_mode):
                os.unlink(path)
        except FileNotFoundError:
            pass
        self._listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._listener.bind(path)
        os.chmod(path, 0o666)  # Access is decided by SO_PEERCRED.
        self._listener.listen(4)
        self._wake_read, self._wake_write = socket.socketpair()
        self._wake_write.setblocking(False)
        self._selector = selectors.DefaultSelector()
        self._selector.register(self._listener, selectors.EVENT_READ)
        self._selector.register(self._wake_read, selectors.EVENT_READ)

    def state(self) -> dict | None:
        """Return the last reported state, or None when no service is connected."""
        return self._state

    def notify(self) -> None:
        try:
            self._wake_write.send(b"x")
        except OSError:
            pass

    def stop(self) -> None:
        self._stop.set()
        self.notify()

    def run(self) -> None:
        try:
            while not self._stop.is_set():
                for key, _ in self._selector.select(self._poll_seconds):
                    if key.fileobj is self._listener:
                        self._accept()
                    elif key.fileobj is self._wake_read:
                        self._wake_read.recv(4096)
                    elif key.fileobj is self._client:
                        self._receive()
                self._publish()
        finally:
            self._drop()
            self._selector.close()
            for item in (self._listener, self._wake_read, self._wake_write):
                item.close()
            try:
                os.unlink(self.path)
            except OSError:
                pass

    def _accept(self) -> None:
        connection, _ = self._listener.accept()
        credentials = connection.getsockopt(
            socket.SOL_SOCKET, socket.SO_PEERCRED, _CREDENTIALS.size
        )
        if _CREDENTIALS.unpack(credentials)[1] != self._allowed_uid:
            connection.close()
            return
        self._drop()
        connection.settimeout(2)
        self._client = connection
        self._selector.register(connection, selectors.EVENT_READ)
        self._publish(force=True)

    def _drop(self) -> None:
        if self._client is None:
            return
        self._selector.unregister(self._client)
        self._client.close()
        self._client = None
        self._buffer = b""
        self._state = None

    def _publish(self, force: bool = False) -> None:
        try:
            policy = self._load_policy()
        except Exception as error:
            _log.warning("display policy unavailable: %s", type(error).__name__)
            return
        changed = policy != self._policy
        if changed:
            self._policy = policy
            self._revision += 1
        if self._client is None or not (changed or force):
            return
        message = {"type": "policy", "revision": self._revision, "display": policy}
        try:
            self._client.sendall(json.dumps(message).encode() + b"\n")
        except OSError:
            self._drop()

    def _receive(self) -> None:
        try:
            data = self._client.recv(4096)
        except OSError:
            data = b""
        if not data:
            self._drop()
            return
        *lines, self._buffer = (self._buffer + data).split(b"\n")
        for line in lines:
            state = parse_state(line) if len(line) <= MAX_LINE_BYTES else None
            if state is None:
                self._drop()
                return
            self._state = state
        if len(self._buffer) > MAX_LINE_BYTES:
            self._drop()
