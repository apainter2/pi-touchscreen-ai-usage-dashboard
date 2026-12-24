"""Panel backlight control through /sys/class/backlight.

Every write is read back. A write that fails or does not take raises OSError.
"""

from __future__ import annotations

import os
from pathlib import Path

ROOT = "/sys/class/backlight"
_ON = 0  # FB_BLANK_UNBLANK
_OFF = 4  # FB_BLANK_POWERDOWN


class BacklightError(OSError):
    """The backlight could not be found or did not accept a value."""


def _read(path: Path) -> str:
    return path.read_text(encoding="ascii").strip()


def _write(path: Path, value: int) -> None:
    with open(path, "w", encoding="ascii") as handle:
        handle.write(f"{value}\n")
    if _read(path) != str(value):
        raise BacklightError(f"{path.name} did not accept the value")


def _percent(value: int, percent: int) -> int:
    return max(1, round(value * percent / 100))


class Backlight:
    def __init__(
        self, path: str | os.PathLike, normal_percent: int = 100, dim_percent: int = 65
    ) -> None:
        self.path = Path(path)
        try:
            self.maximum = int(_read(self.path / "max_brightness"))
        except ValueError:
            raise BacklightError("max_brightness is not a number") from None
        if self.maximum < 1:
            raise BacklightError("max_brightness is not positive")
        self.configure(normal_percent, dim_percent)

    def configure(self, normal_percent: int, dim_percent: int) -> None:
        self.normal_level = _percent(self.maximum, normal_percent)
        self.dim_level = _percent(self.normal_level, dim_percent)

    def _power(self, value: int) -> None:
        path = self.path / "bl_power"
        if os.access(path, os.W_OK):
            _write(path, value)

    def normal(self) -> None:
        self._power(_ON)
        _write(self.path / "brightness", self.normal_level)

    def dim(self) -> None:
        self._power(_ON)
        _write(self.path / "brightness", self.dim_level)

    def off(self) -> None:
        _write(self.path / "brightness", 0)
        self._power(_OFF)


def discover(name: str = "auto", root: str | os.PathLike = ROOT) -> Path:
    """Return the device directory for the configured name."""
    base = Path(root)
    if name != "auto":
        if name in (".", "..") or "/" in name or not (base / name).is_dir():
            raise BacklightError("the configured backlight was not found")
        return base / name
    found = []
    for entry in sorted(base.iterdir()) if base.is_dir() else []:
        try:
            if _read(entry / "type") in ("raw", "firmware"):
                found.append(entry)
        except OSError:
            continue
    if len(found) != 1:
        raise BacklightError(
            "no backlight was found" if not found else "more than one backlight: name one"
        )
    return found[0]
