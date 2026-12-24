"""Load and validate the companion TOML file.

Unknown sections and keys are rejected. Error messages name the setting and
never repeat its value.
"""

from __future__ import annotations

import ipaddress
import os
import re
import tomllib
from dataclasses import dataclass

_TARGET = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._@:-]{0,254}")

_KEYS = {
    "transfer": {"local_config", "ssh_target", "identity_file", "interval_seconds", "timeout"},
    "codex": {
        "enabled",
        "sessions_dir",
        "codex_binary",
        "limits_interval_seconds",
        "backfill_days",
    },
    "claude": {
        "enabled",
        "listen_host",
        "listen_port",
        "key_file",
        "plan",
        "claude_binary",
        "limits_interval_seconds",
    },
    "state": {"directory"},
}


class ConfigError(ValueError):
    """A configuration value is missing or invalid."""


@dataclass(frozen=True)
class Config:
    local_config: str | None
    ssh_target: str
    identity_file: str
    interval_seconds: int
    timeout: int
    codex_enabled: bool
    sessions_dir: str
    codex_binary: str
    limits_interval_seconds: int
    backfill_days: int
    claude_enabled: bool
    listen_host: str
    listen_port: int
    key_file: str | None
    plan: str | None
    claude_binary: str | None
    claude_limits_interval_seconds: int
    state_directory: str


def _text(table: dict, key: str, name: str, default: str | None = None) -> str:
    value = table.get(key, default)
    if not isinstance(value, str) or not value or not value.isprintable():
        raise ConfigError(f"{name} must be a non-empty string")
    return value


def _number(table: dict, key: str, name: str, default: int, low: int, high: int) -> int:
    value = table.get(key, default)
    if type(value) is not int or not low <= value <= high:
        raise ConfigError(f"{name} must be an integer from {low} to {high}")
    return value


def _flag(table: dict, key: str, name: str) -> bool:
    value = table.get(key, False)
    if type(value) is not bool:
        raise ConfigError(f"{name} must be true or false")
    return value


def parse(data: dict) -> Config:
    unknown = set(data) - set(_KEYS)
    if unknown:
        raise ConfigError("unknown section: " + ", ".join(sorted(unknown)))
    tables = {}
    for section, keys in _KEYS.items():
        table = data.get(section, {})
        if not isinstance(table, dict):
            raise ConfigError(f"{section} must be a table")
        extra = set(table) - keys
        if extra:
            raise ConfigError(f"unknown key in {section}: " + ", ".join(sorted(extra)))
        tables[section] = table
    transfer, codex = tables["transfer"], tables["codex"]
    claude, state = tables["claude"], tables["state"]

    local = target = identity = None
    if "local_config" in transfer:
        if "ssh_target" in transfer or "identity_file" in transfer:
            raise ConfigError("transfer.local_config cannot be combined with SSH settings")
        local = _text(transfer, "local_config", "transfer.local_config")
        if not os.path.isabs(local):
            raise ConfigError("transfer.local_config must be an absolute path")
    else:
        target = _text(transfer, "ssh_target", "transfer.ssh_target")
        if not _TARGET.fullmatch(target):
            raise ConfigError("transfer.ssh_target must be a host or user@host")
        identity = os.path.expanduser(
            _text(transfer, "identity_file", "transfer.identity_file")
        )
    codex_enabled = _flag(codex, "enabled", "codex.enabled")
    sessions = ""
    if codex_enabled or "sessions_dir" in codex:
        sessions = os.path.expanduser(_text(codex, "sessions_dir", "codex.sessions_dir"))
    host = _text(claude, "listen_host", "claude.listen_host", "127.0.0.1")
    try:
        address = ipaddress.ip_address(host)
        loopback = address.is_loopback and "%" not in host
    except ValueError:
        address, loopback = None, False
    key_file = None
    if "key_file" in claude:
        key_file = _text(claude, "key_file", "claude.key_file")
        if not os.path.isabs(key_file):
            raise ConfigError("claude.key_file must be an absolute path")
    if not loopback and not (address and address.version == 4 and key_file):
        raise ConfigError(
            "claude.listen_host must be a loopback address literal, "
            "or an IPv4 address with claude.key_file set"
        )
    plan = None
    if "plan" in claude:
        plan = _text(claude, "plan", "claude.plan")
        if len(plan) > 64:
            raise ConfigError("claude.plan is too long")

    return Config(
        local_config=local,
        ssh_target=target or "",
        identity_file=identity or "",
        interval_seconds=_number(
            transfer, "interval_seconds", "transfer.interval_seconds", 60, 5, 3600
        ),
        timeout=_number(transfer, "timeout", "transfer.timeout", 30, 5, 600),
        codex_enabled=codex_enabled,
        sessions_dir=sessions,
        codex_binary=os.path.expanduser(
            _text(codex, "codex_binary", "codex.codex_binary", "codex")
        ),
        limits_interval_seconds=_number(
            codex, "limits_interval_seconds", "codex.limits_interval_seconds", 300, 60, 86400
        ),
        backfill_days=_number(codex, "backfill_days", "codex.backfill_days", 5, 0, 30),
        claude_enabled=_flag(claude, "enabled", "claude.enabled"),
        listen_host=host,
        key_file=key_file,
        listen_port=_number(claude, "listen_port", "claude.listen_port", 4318, 0, 65535),
        plan=plan,
        claude_binary=(
            os.path.expanduser(_text(claude, "claude_binary", "claude.claude_binary"))
            if "claude_binary" in claude
            else None
        ),
        claude_limits_interval_seconds=_number(
            claude, "limits_interval_seconds", "claude.limits_interval_seconds", 300, 60, 86400
        ),
        state_directory=os.path.expanduser(
            _text(state, "directory", "state.directory", "~/.local/state/ai-usage-companion")
        ),
    )


def read_key(path: str) -> str:
    """Read the key that other computers must send."""
    try:
        with open(path, encoding="ascii") as handle:
            key = handle.read(257).strip()
    except (OSError, UnicodeDecodeError):
        raise ConfigError("claude.key_file cannot be read") from None
    if not re.fullmatch(r"[A-Za-z0-9_-]{32,256}", key):
        raise ConfigError("claude.key_file must hold 32 to 256 letters, digits, - or _")
    return key


def load(path: str | os.PathLike[str]) -> Config:
    try:
        with open(path, "rb") as handle:
            data = tomllib.load(handle)
    except (tomllib.TOMLDecodeError, UnicodeDecodeError):
        raise ConfigError("configuration file is not valid TOML") from None
    return parse(data)
