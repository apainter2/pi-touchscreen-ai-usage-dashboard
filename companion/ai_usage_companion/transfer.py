"""Send queued records to the dashboard, on this device or over SSH.

Records are deleted only after the matching acknowledgement.
"""

from __future__ import annotations

import hashlib
import json
import logging
import subprocess
import sys
from collections.abc import Callable

from .state import State

PROVIDERS = ("codex", "claude")
SCHEMA_VERSION = 1
MAX_RECORDS = 4000
MAX_BYTES = 900_000
QUARANTINE_LIMIT = 20
MAX_BACKOFF_SECONDS = 300

_log = logging.getLogger(__name__)

# (argv, input bytes, timeout seconds) -> (return code, stdout, stderr)
Runner = Callable[[list[str], bytes, float], tuple[int, bytes, bytes]]


def run_process(argv: list[str], data: bytes, timeout: float) -> tuple[int, bytes, bytes]:
    done = subprocess.run(argv, input=data, capture_output=True, timeout=timeout, check=False)
    return done.returncode, done.stdout, done.stderr


def build_batch(state: State, provider: str) -> tuple[str, bytes, list[int]] | None:
    """Return (batch_id, body, row ids), with heartbeats first and order kept."""
    rows = state.query(
        "SELECT id, body FROM queue WHERE provider = ? "
        "ORDER BY kind <> 'heartbeat', id LIMIT ?",
        (provider, MAX_RECORDS),
    )
    if not rows:
        return None
    size = 256  # Room for the header.
    ids, lines = [], []
    for identifier, body in rows:
        line = body.encode() + b"\n"
        if size + len(line) > MAX_BYTES:
            break
        size += len(line)
        ids.append(identifier)
        lines.append(line)
    payload = b"".join(lines)
    batch_id = hashlib.sha256(payload).hexdigest()[:32]
    header = {
        "schema_version": SCHEMA_VERSION,
        "source": state.source(provider),
        "provider": provider,
        "batch_id": batch_id,
    }
    return batch_id, json.dumps(header).encode() + b"\n" + payload, ids


def _acknowledged(output: bytes, batch_id: str) -> bool:
    lines = output.strip().splitlines()
    if not lines:
        return False
    try:
        reply = json.loads(lines[-1])
    except (ValueError, RecursionError):
        return False
    return (
        isinstance(reply, dict) and reply.get("ok") is True and reply.get("batch_id") == batch_id
    )


class Transfer:
    def __init__(
        self,
        state: State,
        ssh_target: str,
        identity_file: str,
        timeout: float,
        clock_ms: Callable[[], int],
        runner: Runner = run_process,
        local_config: str | None = None,
    ) -> None:
        self.state = state
        self.timeout = timeout
        self.clock_ms = clock_ms
        self.runner = runner
        if local_config:
            self.argv = [
                sys.executable, "-m", "ai_usage_dashboard", "ingest", "--config", local_config,
            ]
            return
        self.argv = ["ssh", "-i", identity_file]
        for option in (
            "IdentitiesOnly=yes",
            "BatchMode=yes",
            "StrictHostKeyChecking=yes",
            "ConnectTimeout=10",
        ):
            self.argv += ["-o", option]
        self.argv.append(ssh_target)

    def send_one(self, provider: str) -> str:
        """Return "empty", "sent", "quarantined" or "failed"."""
        batch = build_batch(self.state, provider)
        if batch is None:
            return "empty"
        batch_id, body, ids = batch
        try:
            code, output, errors = self.runner(self.argv, body, self.timeout)
        except (OSError, subprocess.SubprocessError):
            return "failed"
        if code == 0 and _acknowledged(output, batch_id):
            result = "sent"
        elif code != 0 and b"batch rejected" in errors:
            result = "quarantined"
        else:
            return "failed"
        with self.state.transaction() as conn:
            conn.executemany("DELETE FROM queue WHERE id = ?", [(item,) for item in ids])
            if result == "sent":
                self.state.set("last_ack_ms", self.clock_ms())
            else:
                _log.warning("a batch was rejected and set aside")
                conn.execute("INSERT INTO quarantine (body) VALUES (?)", (body,))
                conn.execute(
                    "DELETE FROM quarantine WHERE id NOT IN "
                    "(SELECT id FROM quarantine ORDER BY id DESC LIMIT ?)",
                    (QUARANTINE_LIMIT,),
                )
                self.state.bump("rejected")
        return result

    def drain(self) -> bool:
        """Send everything queued. Return False after a failure."""
        for provider in PROVIDERS:
            while True:
                result = self.send_one(provider)
                if result == "failed":
                    return False
                if result == "empty":
                    break
        return True


def next_delay(interval: int, failures: int) -> int:
    if not failures:
        return interval
    return max(interval, min(MAX_BACKOFF_SECONDS, interval * 2 ** min(failures, 8)))
