"""One explicitly authorized health endpoint. Runs outside the VPN container."""

import http.client
import os
import time
from pathlib import Path
from urllib.parse import urlsplit

from probe import emit


def endpoint(url):
    u = urlsplit(url)
    if (
        u.scheme != "https"
        or not u.hostname
        or u.username is not None
        or u.query
        or u.fragment
        or u.port not in (443, None)
    ):
        raise ValueError
    return u.hostname.rstrip(".").lower(), u.path or "/"


def request(target):
    host, path = target
    conn = http.client.HTTPSConnection(host, timeout=4)
    try:
        conn.request("GET", path, headers={"Cache-Control": "no-store"})
        return conn.getresponse().status == 200
    except (OSError, http.client.HTTPException):
        return False
    finally:
        conn.close()


def check(url, control, fetch=request):
    try:
        target, reference = endpoint(url), endpoint(control)
        if target[0] == reference[0]:
            return "checker"
        if not fetch(reference):
            return "control"
        ok = fetch(target)
        if not fetch(reference):
            return "control"
        return "ok" if ok else "down"
    except Exception:
        return "checker"


def main():
    seconds = int(os.environ.get("CHECK_SECONDS", "15"))
    if not 10 <= seconds <= 600:
        raise ValueError
    url = os.environ["AUTHORIZED_HEALTH_URL"]
    control = os.environ["HEALTH_CONTROL_URL"]
    while True:
        start = time.monotonic()
        result = check(url, control)
        emit(Path("/out"), int(time.time()), result)
        time.sleep(max(1, seconds - time.monotonic() + start))


if __name__ == "__main__":
    main()
