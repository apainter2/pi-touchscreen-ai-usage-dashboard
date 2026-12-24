"""Load and validate the TOML configuration file.

Missing sections and keys take the defaults shown in the example file. Unknown
keys and out-of-range values are rejected. Error messages name the setting and
never repeat its value.
"""

from __future__ import annotations

import ipaddress
import tomllib
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field, fields
from os import PathLike
from urllib.parse import urlsplit

_MAX_SECONDS = 30 * 24 * 3600
_MAX_MINUTES = 7 * 24 * 60
_MAX_RETENTION_DAYS = 3650


class ConfigError(ValueError):
    """A configuration or settings value is invalid."""


@dataclass(frozen=True)
class ServerConfig:
    host: str = "127.0.0.1"
    port: int = 8765
    device_label: str = "example-kiosk"
    control_socket: str = "/run/ai-usage-dashboard/control.sock"


@dataclass(frozen=True)
class KioskConfig:
    account: str = "dashboard-kiosk"
    display_account: str = "dashboard-display"


@dataclass(frozen=True)
class StorageConfig:
    database: str = "/var/lib/ai-usage-dashboard/usage.sqlite3"
    retention_days: int = 30


@dataclass(frozen=True)
class CollectionConfig:
    stale_after_seconds: int = 900
    gap_after_seconds: int = 300


@dataclass(frozen=True)
class LiteLLMConfig:
    base_url: str = ""
    allow_lan_http: bool = False
    credential_file: str = "/etc/ai-usage-dashboard/litellm.key"
    scope_type: str = "key"
    scope_id: str = ""
    readiness_interval_seconds: int = 600
    spend_interval_seconds: int = 300
    spend_overlap_seconds: int = 3600
    timeout_seconds: int = 8


@dataclass(frozen=True)
class DisplayConfig:
    always_on: bool = False
    dim_after_minutes: int = 30
    off_after_minutes: int = 45
    normal_percent: int = 100
    dim_percent: int = 65
    backlight: str = "auto"
    touchscreen: str = "auto"


@dataclass(frozen=True)
class CurrencyConfig:
    code: str = "USD"


@dataclass(frozen=True)
class CollectorTimes:
    """How often the collector works, for showing on the page only."""

    limits_seconds: int | None = None
    usage_seconds: int | None = None


@dataclass(frozen=True)
class Config:
    server: ServerConfig = field(default_factory=ServerConfig)
    kiosk: KioskConfig = field(default_factory=KioskConfig)
    storage: StorageConfig = field(default_factory=StorageConfig)
    collection: CollectionConfig = field(default_factory=CollectionConfig)
    litellm: LiteLLMConfig = field(default_factory=LiteLLMConfig)
    display: DisplayConfig = field(default_factory=DisplayConfig)
    currency: CurrencyConfig = field(default_factory=CurrencyConfig)
    collector: CollectorTimes = field(default_factory=CollectorTimes)


_SECTIONS = {
    "server": ServerConfig,
    "kiosk": KioskConfig,
    "storage": StorageConfig,
    "collection": CollectionConfig,
    "litellm": LiteLLMConfig,
    "display": DisplayConfig,
    "currency": CurrencyConfig,
}


def _integer(name: str, value: object, low: int, high: int) -> None:
    if type(value) is not int or not low <= value <= high:
        raise ConfigError(f"{name} must be an integer from {low} to {high}")


def _string(name: str, value: object, *, allow_empty: bool = False) -> None:
    if not isinstance(value, str) or (not value and not allow_empty):
        raise ConfigError(f"{name} must be a {'' if allow_empty else 'non-empty '}string")
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise ConfigError(f"{name} must not contain control characters")


def _is_loopback_literal(host: str) -> bool:
    if "%" in host:
        return False
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


CURRENCIES = ("USD", "GBP")
_LAN = tuple(
    ipaddress.ip_network(network) for network in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
)


def is_lan_http(value: str) -> bool:
    """Return True for an HTTP URL whose host is a private IPv4 address literal."""
    try:
        parts = urlsplit(value)
        address = ipaddress.ip_address(parts.hostname or "")
    except ValueError:
        return False
    return parts.scheme == "http" and any(address in network for network in _LAN)


def _base_url(value: str, allow_lan_http: bool) -> None:
    if not value:
        return
    error = ConfigError(
        "litellm.base_url must be HTTPS, HTTP on a loopback host, or HTTP on a private "
        "IPv4 address with litellm.allow_lan_http, without credentials, query or fragment"
    )
    if any(char.isspace() or char in "?#\\" for char in value):
        raise error
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError:
        raise error from None
    host = parts.hostname
    if parts.scheme not in ("http", "https") or not host or "@" in parts.netloc or port == 0:
        raise error
    if parts.scheme == "http" and not (host == "localhost" or _is_loopback_literal(host)):
        if not (allow_lan_http and is_lan_http(value)):
            raise error


def validate_display_policy(values: Mapping[str, object]) -> DisplayConfig:
    """Validate a complete display policy. Every field is required."""
    names = {item.name for item in fields(DisplayConfig)}
    if not isinstance(values, Mapping) or set(values) != names:
        raise ConfigError("display policy must contain exactly: " + ", ".join(sorted(names)))
    if type(values["always_on"]) is not bool:
        raise ConfigError("display.always_on must be true or false")
    _integer("display.dim_after_minutes", values["dim_after_minutes"], 1, _MAX_MINUTES)
    _integer("display.off_after_minutes", values["off_after_minutes"], 1, _MAX_MINUTES)
    if not values["dim_after_minutes"] < values["off_after_minutes"]:
        raise ConfigError("display.off_after_minutes must exceed display.dim_after_minutes")
    _integer("display.normal_percent", values["normal_percent"], 1, 100)
    _integer("display.dim_percent", values["dim_percent"], 1, 100)
    _string("display.backlight", values["backlight"])
    _string("display.touchscreen", values["touchscreen"])
    return DisplayConfig(**values)


def parse_config(data: Mapping[str, object]) -> Config:
    """Build a validated configuration from parsed TOML data."""
    unknown = set(data) - set(_SECTIONS)
    if unknown:
        raise ConfigError("unknown section: " + ", ".join(sorted(unknown)))
    sections = {}
    for name, cls in _SECTIONS.items():
        table = data.get(name, {})
        if not isinstance(table, Mapping):
            raise ConfigError(f"{name} must be a table")
        extra = set(table) - {item.name for item in fields(cls)}
        if extra:
            raise ConfigError(f"unknown key in {name}: " + ", ".join(sorted(extra)))
        sections[name] = cls(**table)
    config = Config(**sections)
    _validate(config)
    return config


def _validate(config: Config) -> None:
    server, litellm = config.server, config.litellm
    _string("server.host", server.host)
    if not _is_loopback_literal(server.host):
        raise ConfigError("server.host must be a loopback address literal")
    _integer("server.port", server.port, 1, 65535)
    _string("server.device_label", server.device_label)
    _string("server.control_socket", server.control_socket)
    _string("kiosk.account", config.kiosk.account)
    _string("kiosk.display_account", config.kiosk.display_account)
    _string("storage.database", config.storage.database)
    _integer("storage.retention_days", config.storage.retention_days, 5, _MAX_RETENTION_DAYS)
    for name, value in asdict(config.collection).items():
        _integer(f"collection.{name}", value, 1, _MAX_SECONDS)
    _string("litellm.base_url", litellm.base_url, allow_empty=True)
    if type(litellm.allow_lan_http) is not bool:
        raise ConfigError("litellm.allow_lan_http must be true or false")
    _base_url(litellm.base_url, litellm.allow_lan_http)
    _string("litellm.credential_file", litellm.credential_file)
    if litellm.scope_type not in ("key", "user"):
        raise ConfigError('litellm.scope_type must be "key" or "user"')
    _string("litellm.scope_id", litellm.scope_id, allow_empty=not litellm.base_url)
    for name in (
        "readiness_interval_seconds",
        "spend_interval_seconds",
        "spend_overlap_seconds",
        "timeout_seconds",
    ):
        _integer(f"litellm.{name}", getattr(litellm, name), 1, _MAX_SECONDS)
    validate_display_policy(asdict(config.display))
    if config.currency.code not in CURRENCIES:
        raise ConfigError("currency.code must be one of: " + ", ".join(CURRENCIES))


def load_config(path: str | PathLike[str]) -> Config:
    """Read and validate a TOML configuration file."""
    try:
        with open(path, "rb") as handle:
            data = tomllib.load(handle)
    except (tomllib.TOMLDecodeError, UnicodeDecodeError):
        raise ConfigError("configuration file is not valid TOML") from None
    return parse_config(data)


def collector_times(path: str | PathLike[str]) -> CollectorTimes:
    """Read the intervals from the collector's own file. Unknown ones stay None."""
    try:
        with open(path, "rb") as handle:
            data = tomllib.load(handle)
        limits = [
            data[name].get("limits_interval_seconds", 300)
            for name, binary in (("codex", None), ("claude", "claude_binary"))
            if data.get(name, {}).get("enabled") and (not binary or data[name].get(binary))
        ]
        usage = data.get("transfer", {}).get("interval_seconds", 60)
    except (OSError, ValueError, AttributeError):
        return CollectorTimes()
    if not limits or not all(type(value) is int and value > 0 for value in (*limits, usage)):
        return CollectorTimes()
    return CollectorTimes(max(limits), usage)
