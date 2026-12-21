"""One-shot discovery runs only in the isolated probe. Never send bot data here."""
import hashlib
import json
import os
import sys
from pathlib import Path

import probe


def discover(call, read, digest):
    result = call("configure", probe.PROFILE)
    profiles = result["profiles"]
    if not 1 <= len(profiles) <= 32:
        raise ValueError
    pins = []
    for i, profile in enumerate(profiles):
        pin = (str(i), digest, profile["description"])
        probe.choose(result, profile["protocol"], pin)
        pins.append((profile["protocol"], pin))
    direct = read()
    rows = []
    for round_no in range(2):
        for i, (protocol, pin) in enumerate(pins):
            if not probe.idle(call("snapshot")) or read() != direct:
                raise probe.Fault
            seen = []

            def observe():
                seen.append(read())
                return seen[-1]

            outcome = probe.connect(call, observe, protocol, direct, pin)
            if outcome != "exit" or len(seen) != 1 or read() != direct:
                raise probe.Fault
            if round_no == 0:
                rows.append(dict(stream=f"{protocol}.p{i+1}", description=pin[2], exit=str(seen[0])))
            elif str(seen[0]) != rows[i]["exit"]:
                raise probe.Fault
    return {"digest": digest, "profiles": rows}


if __name__ == "__main__":
    try:
        backend = probe.Backend()
        data = discover(probe.cli, lambda: probe.observe(os.environ["CONTROL_URL"]),
                        hashlib.sha256(Path(probe.PROFILE).read_bytes()).hexdigest())
        print(json.dumps(data))
    except Exception:
        sys.exit("Discovery failed. Check CLI, profile selection, stable exits and cleanup.")
