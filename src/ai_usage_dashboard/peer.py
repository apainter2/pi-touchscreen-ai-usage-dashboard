"""Identify the account that owns the client end of a loopback connection."""

from __future__ import annotations

import ipaddress
import sys

PROC_NET_TCP = "/proc/net/tcp"
_ESTABLISHED = "01"


def _encode(address: str, port: int) -> str:
    """Format an IPv4 endpoint as /proc/net/tcp does, in host byte order."""
    packed = ipaddress.IPv4Address(address).packed
    return f"{int.from_bytes(packed, sys.byteorder):08X}:{port:04X}"


def is_kiosk_peer(
    client: tuple, server: tuple, uid: int | None, path: str = PROC_NET_TCP
) -> bool:
    """Return True only if exactly one established socket matches and uid owns it.

    client and server are the (address, port) pairs of the accepted connection.
    Every doubt, including IPv6 or an unreadable table, gives False.
    """
    if uid is None:
        return False
    try:
        if not all(ipaddress.IPv4Address(end[0]).is_loopback for end in (client, server)):
            return False
        # The client's socket has the client as local and the server as remote.
        wanted = [_encode(*client[:2]), _encode(*server[:2])]
        matches = []
        with open(path, encoding="ascii", errors="replace") as handle:
            for line in handle:
                fields = line.split()
                if len(fields) >= 8 and [fields[1].upper(), fields[2].upper()] == wanted:
                    matches.append((fields[3], fields[7]))
    except (OSError, ValueError):
        return False
    return matches == [(_ESTABLISHED, str(uid))]
