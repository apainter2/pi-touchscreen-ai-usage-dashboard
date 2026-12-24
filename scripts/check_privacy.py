#!/usr/bin/env python3
"""Fail if tracked files contain likely secrets or private network details.

The patterns are generic. Check real names and addresses separately, on the
workstation, so that they never appear in this repository.
"""

import re
import subprocess
import sys
from pathlib import Path

# The published definitions of the private ranges (RFC 1918) identify no network.
PRIVATE_RANGES = re.compile(rb"(?<![\d.])(?:10\.0\.0\.0/8|172\.16\.0\.0/12|192\.168\.0\.0/16)(?!\d)")

PATTERNS = {
    "certificate": re.compile(rb"-----BEGIN [C]ERTIFICATE-----"),
    "report credential": re.compile(rb"""(?i)x-report-key["']?\s*[:=]\s*["']?[a-z0-9_-]{32,}"""),
    "private key": re.compile(rb"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    "access token": re.compile(
        rb"\b(?:glpat-|ghp_|github_pat_|xox[bap]-|sk-(?:ant-|proj-)?)[A-Za-z0-9_-]{16,}"
    ),
    "private address": re.compile(
        rb"(?<![\d.])(?:10\.\d{1,3}|192\.168|172\.(?:1[6-9]|2\d|3[01]))\.\d{1,3}\.\d{1,3}(?![\d.])"
    ),
    "MAC address": re.compile(rb"\b(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}\b"),
    "home directory": re.compile(rb"(?:/home/|/Users/|C:\\Users\\)(?!operator\b|user\b)[A-Za-z0-9_-]+"),
    "email address": re.compile(
        rb"[A-Za-z0-9._%+-]+@(?!(?:[A-Za-z0-9-]+\.)*example\.invalid\b)[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}"
    ),
}


def main() -> int:
    names = subprocess.run(["git", "ls-files", "-z"], check=True, capture_output=True).stdout
    failures = 0
    for name in filter(None, names.decode().split("\0")):
        path = Path(name)
        if path.name in {"report-key", "issuer.key"} or path.suffix.lower() in {
            ".key", ".p12", ".pem", ".pfx", ".crt", ".tgz"
        } or name.endswith((".tar.gz", ".bak-dashboard")):
            print(f"{name}: private deployment file")
            failures += 1
        if not path.is_file():
            continue
        data = path.read_bytes()
        for label, pattern in PATTERNS.items():
            for match in pattern.finditer(data):
                if label == "private address" and PRIVATE_RANGES.match(data, match.start()):
                    continue
                line = data.count(b"\n", 0, match.start()) + 1
                print(f"{name}:{line}: possible {label}")
                failures += 1
    print(f"privacy check: {failures} finding(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
