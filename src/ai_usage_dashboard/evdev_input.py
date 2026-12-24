"""Minimal non-blocking access to a touchscreen event node.

Only what the display service needs is implemented: activity, the number of
contacts that are down, and the exclusive grab. Coordinates are never read out.
"""

from __future__ import annotations

import errno
import fcntl
import glob
import os
import struct

# struct input_event: struct timeval (two longs), __u16 type, __u16 code, __s32 value.
# Native sizes give 24 bytes on a 64-bit system.
EVENT = struct.Struct("llHHi")
_ABSINFO = struct.Struct("6i")  # value, minimum, maximum, fuzz, flat, resolution

EV_SYN = 0x00
EV_KEY = 0x01
EV_ABS = 0x03
SYN_REPORT = 0
SYN_DROPPED = 3
BTN_TOUCH = 0x14A
ABS_X = 0x00
ABS_MT_SLOT = 0x2F
ABS_MT_POSITION_X = 0x35
ABS_MT_TRACKING_ID = 0x39
INPUT_PROP_DIRECT = 0x01

_WRITE = 1
_READ = 2
_MAX_SLOTS = 64
_MAX_READS = 256


def _ioc(direction: int, number: int, size: int) -> int:
    return (direction << 30) | (size << 16) | (ord("E") << 8) | number


EVIOCGRAB = _ioc(_WRITE, 0x90, struct.calcsize("i"))


def _eviocgname(size: int) -> int:
    return _ioc(_READ, 0x06, size)


def _eviocgprop(size: int) -> int:
    return _ioc(_READ, 0x09, size)


def _eviocgmtslots(size: int) -> int:
    return _ioc(_READ, 0x0A, size)


def _eviocgkey(size: int) -> int:
    return _ioc(_READ, 0x18, size)


def _eviocgbit(event_type: int, size: int) -> int:
    return _ioc(_READ, 0x20 + event_type, size)


def _eviocgabs(axis: int) -> int:
    return _ioc(_READ, 0x40 + axis, _ABSINFO.size)


def _query(fd: int, request: int, size: int) -> bytearray:
    buffer = bytearray(size)
    fcntl.ioctl(fd, request, buffer)
    return buffer


def _bit(bits: bytes, number: int) -> bool:
    return bool(bits[number // 8] >> (number % 8) & 1)


class TouchDevice:
    """One open event node. Every method raises OSError if the device fails."""

    def __init__(self, fd: int, multitouch: bool) -> None:
        self._fd = fd
        self._multitouch = multitouch
        self._slot = 0
        self._active: set[int] = set()
        self._button = False
        self._dropped = False
        self._partial = b""

    def fileno(self) -> int:
        return self._fd

    @property
    def contacts(self) -> int:
        return max(len(self._active), int(self._button))

    def drain(self) -> bool:
        """Consume every pending event. Return True if there was any input."""
        activity = False
        for _ in range(_MAX_READS):
            try:
                data = os.read(self._fd, 64 * EVENT.size)
            except BlockingIOError:
                break
            if not data:
                raise OSError(errno.ENODEV, "input device closed")
            data = self._partial + data
            whole = len(data) - len(data) % EVENT.size
            self._partial = data[whole:]
            for _, _, kind, code, value in EVENT.iter_unpack(data[:whole]):
                activity = self._handle(kind, code, value) or activity
        return activity

    def _handle(self, kind: int, code: int, value: int) -> bool:
        if kind == EV_SYN:
            if code == SYN_DROPPED:
                self._dropped = True
                return True
            if code == SYN_REPORT and self._dropped:
                self._dropped = False
                self.resync()
            return False
        if self._dropped:
            return False  # Events up to the next report are incomplete.
        if kind == EV_KEY:
            if code == BTN_TOUCH:
                self._button = bool(value)
            return True
        if kind == EV_ABS:
            if code == ABS_MT_SLOT:
                self._slot = value
            elif code == ABS_MT_TRACKING_ID:
                if value < 0:
                    self._active.discard(self._slot)
                else:
                    self._active.add(self._slot)
            return True
        return False

    def resync(self) -> None:
        """Replace the tracked contact state with the state the kernel holds."""
        keys = _query(self._fd, _eviocgkey(96), 96)
        self._button = _bit(keys, BTN_TOUCH)
        if not self._multitouch:
            return
        current, _, maximum, *_ = _ABSINFO.unpack(
            _query(self._fd, _eviocgabs(ABS_MT_SLOT), _ABSINFO.size)
        )
        count = max(1, min(maximum + 1, _MAX_SLOTS))
        layout = struct.Struct(f"I{count}i")
        buffer = bytearray(layout.pack(ABS_MT_TRACKING_ID, *([-1] * count)))
        fcntl.ioctl(self._fd, _eviocgmtslots(layout.size), buffer)
        identifiers = layout.unpack(buffer)[1:]
        self._slot = current
        self._active = {slot for slot, value in enumerate(identifiers) if value >= 0}

    def grab(self) -> None:
        fcntl.ioctl(self._fd, EVIOCGRAB, 1)

    def ungrab(self) -> None:
        fcntl.ioctl(self._fd, EVIOCGRAB, 0)

    def close(self) -> None:
        """Close the node. The kernel releases any grab."""
        if self._fd >= 0:
            fd, self._fd = self._fd, -1
            os.close(fd)


def _name(fd: int) -> str:
    return bytes(_query(fd, _eviocgname(256), 256)).split(b"\0")[0].decode("utf-8", "replace")


def _abs_bits(fd: int) -> bytearray:
    return _query(fd, _eviocgbit(EV_ABS, 8), 8)


def _is_direct_touch(fd: int) -> bool:
    if not _bit(_query(fd, _eviocgprop(4), 4), INPUT_PROP_DIRECT):
        return False
    axes = _abs_bits(fd)
    if _bit(axes, ABS_MT_POSITION_X):
        return True
    return _bit(axes, ABS_X) and _bit(_query(fd, _eviocgbit(EV_KEY, 96), 96), BTN_TOUCH)


def find_touchscreen(name: str = "auto", pattern: str = "/dev/input/event*") -> TouchDevice | None:
    """Open the named touchscreen, or the only direct-touch device for "auto".

    Return None if there is no match, or if "auto" matches more than one.
    Nodes that cannot be opened or queried are skipped.
    """
    matches: list[TouchDevice] = []
    for path in sorted(glob.glob(pattern)):
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
        except OSError:
            continue
        try:
            wanted = _is_direct_touch(fd) if name == "auto" else _name(fd) == name
            if wanted:
                matches.append(TouchDevice(fd, _bit(_abs_bits(fd), ABS_MT_SLOT)))
                continue
        except OSError:
            pass
        os.close(fd)
    if len(matches) == 1:
        return matches[0]
    for device in matches:
        device.close()
    return None
