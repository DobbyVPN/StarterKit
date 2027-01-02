"""One subscription, one network namespace, one active profile at a time."""

import json
import os
import re
import time
from ipaddress import ip_address
from pathlib import Path

import ip_check
import probe


def load(path):
    data = json.loads(path.read_text())
    rows = data["profiles"]
    digest = data["digest"]
    if (
        not isinstance(rows, list)
        or not 1 <= len(rows) <= 32
        or not re.fullmatch("[a-f0-9]{64}", digest)
    ):
        raise ValueError
    jobs = {}
    labels = set()
    for index, row in enumerate(rows):
        stream = row["stream"]
        protocol = stream.partition(".")[0]
        description = row["description"]
        if (
            protocol not in probe.PROTOCOLS
            or not re.fullmatch(r"[A-Z_]+\.[a-z][a-z0-9-]{0,15}", stream)
            or stream in jobs
            or not isinstance(description, str)
            or not description
            or description.strip() != description
            or (protocol, description) in labels
        ):
            raise ValueError
        labels.add((protocol, description))
        expected = row["exit"]
        # Accept the previous dynamic IPv4 policy name during rolling upgrades.
        if expected == "cloudflare_warp":
            expected = probe.DYNAMIC
        jobs[stream] = (
            protocol,
            expected if expected in probe.DYNAMIC_MODES else str(ip_address(expected)),
            (str(index), digest, description),
        )
    return jobs


def cycle(jobs, folder, read, call=probe.cli, clock=time.time):
    def guarded(action, *args):
        reply = call(action, *args)
        if action == "configure":
            if len(reply.get("profiles", [])) != len(jobs):
                raise probe.SelectionError
            for protocol, _, pin in jobs.values():
                probe.choose(reply, protocol, pin)
        return reply

    # Resume at the next stream after an interrupted or unsafe check.
    cursor = folder / ".cursor"
    names = list(jobs)
    resume = cursor.read_text() if cursor.exists() else None
    start = names.index(resume) if resume in names else 0
    batch_id = int(clock())
    for i in range(len(names)):
        stream = names[(start + i) % len(names)]
        tmp = folder / ".next-stream"
        tmp.write_text(names[(start + i + 1) % len(names)])
        tmp.replace(cursor)
        protocol, expected, pin = jobs[stream]
        version = 4 if expected in probe.DYNAMIC_MODES else ip_address(expected).version
        measure = read[version] if isinstance(read, dict) else read
        result = probe.checked_result(protocol, expected, measure, guarded, pin)
        # A failed start with confirmed cleanup and restored direct IP is safe to reuse.
        result.cycle = batch_id
        probe.emit(folder / stream, int(clock()), result)
        if result.unsafe:
            return False
    return True


def run(path, folder, interval, url):
    try:
        jobs = load(Path(path))
        for name in jobs:
            target = folder / name
            if target.is_symlink():
                raise ValueError
            target.mkdir(exist_ok=True)
    except Exception:
        raise probe.Fault("Invalid sequence or output directory") from None
    read = {v: ip_check.reader(url, v) for v in (4, 6)}
    backend = probe.Backend()
    while True:
        started = time.monotonic()
        if not cycle(jobs, folder, read):
            time.sleep(interval)
            return
        backend.between_cycles()
        time.sleep(max(1, interval - (time.monotonic() - started)))


if __name__ == "__main__":
    seconds = int(os.environ.get("CHECK_SECONDS", "120"))
    if not 30 <= seconds <= 600 or not Path("/.dockerenv").is_file():
        raise probe.Fault
    run(os.environ["SEQUENCE_FILE"], Path("/out"), seconds, os.environ["CONTROL_URL"])
