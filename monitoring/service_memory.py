"""One local cgroup v2 snapshot. Emit only predefined categories and byte counts."""

import json
import os
import re
import subprocess
import time
from pathlib import Path

ROOT = Path("/sys/fs/cgroup")
OUTPUT = Path("/run/starterkit-memory/usage.json")
SERVICES = {
    "remnashop": "bot",
    "remnashop-taskiq-worker": "jobs",
    "remnashop-taskiq-scheduler": "jobs",
    "remnashop-db": "postgres",
    "remnashop-redis": "redis",
    "npd-firefox": "receipts",
    "npd-caddy": "receipts",
    "npd-guard": "receipts",
}
FORMAT = '{{.ID}}|{{.Label "com.docker.compose.project"}}|{{.Label "com.docker.compose.service"}}'


def working_set(root, container):
    if not re.fullmatch("[a-f0-9]{64}", container):
        raise ValueError("Invalid container ID")
    group = root / "system.slice" / f"docker-{container}.scope"
    if not group.is_dir():
        group = root / "docker" / container
    current = int((group / "memory.current").read_text())
    stats = dict(line.split() for line in (group / "memory.stat").read_text().splitlines())
    inactive = int(stats["inactive_file"])
    if not 0 <= inactive <= current:
        raise ValueError("Inconsistent memory counters")
    return current - inactive


def collect(rows, seller, probe, root=ROOT):
    if not seller or not probe or seller == probe:
        raise ValueError("Set distinct Compose projects")
    totals = {}
    for row in rows:
        container, project, service = row.split("|")
        kind = "other"
        if project == seller:
            kind = SERVICES.get(service, "other")
        elif project == probe and service == "probe":
            kind = "probe"
        amount = working_set(root, container)
        totals[kind] = totals.get(kind, 0) + amount
    if "bot" not in totals:
        raise ValueError("Seller bot not found")
    return totals


def main():
    rows = subprocess.check_output(
        [
            "/usr/bin/docker",
            "--host",
            "unix:///var/run/docker.sock",
            "ps",
            "--no-trunc",
            "--format",
            FORMAT,
        ],
        text=True,
        timeout=8,
        stderr=subprocess.DEVNULL,
    )
    totals = collect(rows.splitlines(), os.environ["SELLER_PROJECT"], os.environ["PROBE_PROJECT"])
    tmp = OUTPUT.with_suffix(".tmp")
    tmp.write_text(json.dumps({"at": int(time.time()), "bytes": totals}))
    tmp.replace(OUTPUT)


if __name__ == "__main__":
    try:
        main()
    except (OSError, KeyError, ValueError, subprocess.SubprocessError):
        raise SystemExit("Service memory snapshot unavailable") from None
