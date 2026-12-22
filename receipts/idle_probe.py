"""Offline compose rehearsal only. Sample cgroup v2 without reading profile contents."""
import sys
import time
from pathlib import Path


def main(rounds):
    group = Path("/sys/fs/cgroup")
    profile = Path("/profile")
    deadline = time.monotonic() + 60 + rounds * 40
    completed = 0
    peak = threads = 0
    active = False

    def memory():
        stats = dict(line.split() for line in (group / "memory.stat").read_text().splitlines())
        return (int((group / "memory.current").read_text()) - int(stats["inactive_file"])) / 2**20

    while time.monotonic() < deadline:
        peak = max(peak, memory())
        threads = max(threads, int((group / "pids.current").read_text()))
        if any(profile.iterdir()):
            active = True
        elif active:
            time.sleep(.6)
            completed += 1
            print(f"{completed}/{rounds}  peak {peak:.1f} MiB  idle {memory():.1f} MiB  tasks {threads}")
            active = False
            if completed == rounds:
                assert Path("/tmp/restored").exists()
                for metric in ("pids.events", "memory.events"):
                    events = dict(line.split() for line in (group / metric).read_text().splitlines())
                    assert int(events.get("oom_kill", 0)) == int(events["max"]) == 0, events
                return
        time.sleep(.25)
    raise RuntimeError("Idle transitions missing")


if __name__ == "__main__":
    main(int(sys.argv[1]))
