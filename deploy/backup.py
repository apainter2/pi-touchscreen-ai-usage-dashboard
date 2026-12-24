"""Save or restore the dashboard's settings and history. Run as root.

  ai-usage-dashboard-backup save > FILE
  ai-usage-dashboard-backup restore < FILE

The archive holds the settings, the usage history, the collector's counters, the
gateway key, report key and TLS identity, so keep it private. The Codex and Claude sign-ins
are left out: they expire, and signing in again is safer than copying them.
"""

from __future__ import annotations

import grp
import ipaddress
import re
import ssl
import os
import pwd
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import time
import tomllib
from pathlib import Path

# The installed launcher uses isolated Python. Import only from this release.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from ai_usage_dashboard.config import parse_config
from ai_usage_dashboard.setup_cli import edit_toml

SERVICES = ("ai-usage-receiver", "ai-usage-collector", "ai-usage-dashboard", "ai-usage-display", "ai-usage-kiosk")
MAX_BYTES = 2 * 1024**3
# Name: (path, owner, group, mode, required)
FILES = {
    "dashboard.toml": ("etc/ai-usage-dashboard", "root", "dashboard-config", 0o640, True),
    "collector.toml": ("etc/ai-usage-dashboard", "root", "dashboard-config", 0o640, True),
    "report-key": ("etc/ai-usage-dashboard", "root", "dashboard-receiver", 0o640, False),
    "server.key": ("etc/ai-usage-dashboard", "root", "dashboard-receiver", 0o640, False),
    "server.pem": ("etc/ai-usage-dashboard", "root", "dashboard-receiver", 0o644, False),
    "issuer.pem": ("etc/ai-usage-dashboard", "root", "dashboard-receiver", 0o644, False),
    "litellm.key": ("etc/ai-usage-dashboard", "dashboard", "dashboard", 0o600, False),
    # The collector's counters are saved first. Anything it repeats is ignored.
    "state.sqlite3": (
        "var/lib/dashboard-collector/state",
        "dashboard-collector",
        "dashboard-collector",
        0o600,
        False,
    ),
    "usage.sqlite3": ("var/lib/ai-usage-dashboard", "dashboard", "dashboard-data", 0o660, True),
}


class BackupError(Exception):
    pass


def _path(root: Path, name: str) -> Path:
    return root / FILES[name][0] / name


def _copy_database(source: Path, copy: Path) -> None:
    before = sqlite3.connect(f"{source.as_uri()}?mode=ro", uri=True)
    after = sqlite3.connect(copy)
    try:
        before.backup(after)
        after.execute("PRAGMA journal_mode = DELETE")
    finally:
        after.close()
        before.close()


TLS_FILES = {"server.key", "server.pem", "issuer.pem"}


def check_telemetry(folder: Path) -> None:
    """Validate the entire trust set before stopping any service."""
    try:
        settings = tomllib.loads((folder / "collector.toml").read_text()).get("claude", {})
        remote = not ipaddress.ip_address(settings.get("listen_host", "127.0.0.1")).is_loopback
        present = {name for name in TLS_FILES if (folder / name).exists()}
        if remote:
            if settings.get("key_file") != "/etc/ai-usage-dashboard/report-key":
                raise BackupError("unsupported report key path")
            key = (folder / "report-key").read_text(encoding="ascii").strip()
            if not re.fullmatch(r"[A-Za-z0-9_-]{32,256}", key):
                raise BackupError("invalid report key")
        if remote or present:
            if present != TLS_FILES:
                raise BackupError("missing telemetry TLS files, see the migration guide")
            # These two files are made public on restore. Reject bundled secrets.
            for name in ("issuer.pem", "server.pem"):
                pem = (folder / name).read_bytes()
                if not re.fullmatch(
                    rb"-----BEGIN [C]ERTIFICATE-----\s+[A-Za-z0-9+/=\s]+-----END CERTIFICATE-----\s*",
                    pem,
                ):
                    raise BackupError("expected one public certificate per file")
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(folder / "server.pem", folder / "server.key", password="")
            subprocess.run(
                ["openssl", "verify", "-purpose", "sslserver", "-trusted",
                 "issuer.pem", "server.pem"], cwd=folder, check=True, timeout=15,
                capture_output=True, stdin=subprocess.DEVNULL,
            )
    except (OSError, ValueError, TypeError, AttributeError, subprocess.SubprocessError) as error:
        raise BackupError("invalid telemetry settings, key or certificate") from error


def save(root: Path, output, *, partial: bool = False) -> None:
    """Write a consistent archive while the services keep running.

    A partial archive holds what there is, even a missing or damaged file.
    """
    if not partial and _path(root, "collector.toml").exists():
        check_telemetry(_path(root, "collector.toml").parent)
    with (
        tempfile.TemporaryDirectory() as folder,
        tarfile.open(fileobj=output, mode="w|gz") as archive,
    ):
        for name, (*_, required) in FILES.items():
            source = _path(root, name)
            if not source.exists():
                if required and not partial:
                    raise BackupError(f"{name} is missing")
                continue
            if name.endswith(".sqlite3"):
                copy = Path(folder) / name
                try:
                    _copy_database(source, copy)
                    source = copy
                except sqlite3.Error:
                    if not partial:
                        raise
            entry = tarfile.TarInfo(name)
            entry.mode = 0o600
            entry.mtime = int(time.time())
            entry.size = source.stat().st_size
            with open(source, "rb") as handle:
                archive.addfile(entry, handle)


def unpack(source, folder: Path) -> list[str]:
    """Copy the known files out of an archive and check each one."""
    found: list[str] = []
    try:
        with tarfile.open(fileobj=source, mode="r|gz") as archive:
            for entry in archive:
                if entry.name not in FILES or not entry.isreg() or entry.name in found:
                    raise BackupError("the archive holds an unexpected file")
                if entry.size > MAX_BYTES:
                    raise BackupError(f"{entry.name} is too large")
                with open(folder / entry.name, "wb") as handle:
                    content = archive.extractfile(entry)
                    while chunk := content.read(1 << 20):
                        handle.write(chunk)
                found.append(entry.name)
    except (tarfile.TarError, EOFError, OSError) as error:
        raise BackupError("the archive cannot be read") from error
    for name, (*_, required) in FILES.items():
        if required and name not in found:
            raise BackupError(f"{name} is missing from the archive")
    for name in found:
        try:
            if name.endswith(".toml"):
                tomllib.loads((folder / name).read_text(encoding="utf-8"))
            elif name.endswith(".sqlite3"):
                conn = sqlite3.connect(folder / name)
                try:
                    healthy = conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
                finally:
                    conn.close()
                if not healthy:
                    raise BackupError(f"{name} is damaged")
        except (ValueError, sqlite3.Error) as error:
            raise BackupError(f"{name} is damaged") from error
    check_telemetry(folder)
    return found


def _stage(root: Path, folder: Path, name: str, chown) -> Path:
    """Write one file beside its target under a new name, and return that name."""
    _, owner, group, mode, _ = FILES[name]
    parent = _path(root, name).parent
    if not parent.exists():
        parent.mkdir(parents=True)
        descriptor = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fchmod(descriptor, 0o755 if owner == "root" or name == "litellm.key" else 0o700)
            if name.endswith(".sqlite3"):
                chown(descriptor, owner, group)
        finally:
            os.close(descriptor)
    # The service accounts can write to some of these folders, so the name must be new.
    descriptor, temporary = tempfile.mkstemp(dir=parent, prefix=f".{name}.")
    try:
        with os.fdopen(descriptor, "wb") as handle, open(folder / name, "rb") as source:
            shutil.copyfileobj(source, handle, 1 << 20)
            handle.flush()
            chown(handle.fileno(), owner, group)
            os.fchmod(handle.fileno(), mode)
            os.fsync(handle.fileno())
    except BaseException:
        os.unlink(temporary)
        raise
    return Path(temporary)


def _install(root: Path, folder: Path, names: list[str], chown) -> None:
    """Write every file first, then switch, so that a full disk changes nothing."""
    staged: dict[str, Path] = {}
    try:
        for name in names:
            staged[name] = _stage(root, folder, name, chown)
        for name in names:
            target = _path(root, name)
            for suffix in ("-wal", "-shm"):  # These belong to the database being replaced.
                target.with_name(name + suffix).unlink(missing_ok=True)
            os.replace(staged[name], target)
            del staged[name]
        # Never pair restored settings with a previous device's credentials.
        for name in (TLS_FILES | {"report-key", "litellm.key"}) - set(names):
            _path(root, name).unlink(missing_ok=True)
    finally:
        for temporary in staged.values():
            temporary.unlink(missing_ok=True)


def _chown(descriptor: int, owner: str, group: str) -> None:
    os.fchown(descriptor, pwd.getpwnam(owner).pw_uid, grp.getgrnam(group).gr_gid)


def _systemctl(*arguments: str) -> None:
    subprocess.run(["systemctl", *arguments], check=True, timeout=120)


def check_gateway(folder: Path, found: list[str], disable: bool) -> None:
    """An archived opt-in is not permission to resume sending a key over HTTP."""
    path = folder / "dashboard.toml"
    try:
        text = path.read_text(encoding="utf-8")
        if disable:
            changes = {"base_url": "", "allow_lan_http": False,
                       "credential_file": "/etc/ai-usage-dashboard/litellm.key"}
            expected = tomllib.loads(text)
            expected.setdefault("litellm", {}).update(changes)
            text = edit_toml(text, "litellm", changes)
            if tomllib.loads(text) != expected:
                raise BackupError("cannot safely disable the gateway in this file")
            path.write_text(text, encoding="utf-8")
            if "litellm.key" in found:
                found.remove("litellm.key")
        settings = parse_config(tomllib.loads(text)).litellm
    except (TypeError, ValueError, AttributeError) as error:
        raise BackupError("invalid dashboard configuration") from error
    if settings.allow_lan_http:
        raise BackupError("unsafe LAN HTTP setting, use restore --disable-gateway")
    if settings.credential_file != "/etc/ai-usage-dashboard/litellm.key" and settings.base_url:
        raise BackupError("unsupported gateway key path, use restore --disable-gateway")


def restore(root: Path, source, *, chown=_chown, systemctl=_systemctl,
            disable_gateway=False) -> Path | None:
    """Replace the settings and history. Return the copy of what was there before."""
    with tempfile.TemporaryDirectory() as name:
        folder = Path(name)
        found = unpack(source, folder)  # Nothing is changed unless every file is good.
        check_gateway(folder, found, disable_gateway)
        systemctl("stop", *SERVICES)
        try:
            previous = None
            if any(_path(root, key).exists() for key in FILES):
                backups = root / "var/backups"
                backups.mkdir(parents=True, exist_ok=True)
                stamp = f"{time.strftime('%Y%m%d-%H%M%S')}-{time.time_ns() % 10**9:09d}"
                previous = backups / f"ai-usage-dashboard-{stamp}.tar.gz"
                descriptor = os.open(previous, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(descriptor, "wb") as handle:
                    save(root, handle, partial=True)
            try:
                _install(root, folder, found, chown)
            except OSError as error:
                raise BackupError(
                    f"{type(error).__name__} while writing. "
                    + (f"The data from before is in {previous}" if previous else "Nothing was kept")
                ) from error
        finally:
            systemctl("start", *reversed(SERVICES))
    return previous


def main(argv: list[str]) -> int:
    if argv not in (["save"], ["restore"], ["restore", "--disable-gateway"]):
        print("usage: ai-usage-dashboard-backup save > FILE | restore [--disable-gateway] < FILE", file=sys.stderr)
        return 2
    if os.geteuid() != 0:
        print("run as root", file=sys.stderr)
        return 1
    try:
        if argv == ["save"]:
            if sys.stdout.isatty():
                raise BackupError("send the output to a file")
            with tempfile.TemporaryFile() as data:
                save(Path("/"), data)  # Send nothing if any part fails.
                data.seek(0)
                shutil.copyfileobj(data, sys.stdout.buffer)
                sys.stdout.buffer.flush()
        else:
            if sys.stdin.isatty():
                raise BackupError("send the archive to standard input")
            previous = restore(Path("/"), sys.stdin.buffer, disable_gateway="--disable-gateway" in argv)
            print("Restored. The services have been started again.")
            if previous:
                print(f"The data that was replaced is in {previous}")
    except (BackupError, OSError, KeyError, sqlite3.Error, subprocess.SubprocessError) as error:
        text = str(error) if isinstance(error, BackupError) else type(error).__name__
        print(f"Failed: {text}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    os.umask(0o077)
    sys.exit(main(sys.argv[1:]))
