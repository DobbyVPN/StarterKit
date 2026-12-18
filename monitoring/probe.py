"""Isolated single-profile or sequential VPN checks. No Telegram credentials."""

import http.client
import json
import os
import re
import subprocess
import time
from ipaddress import ip_address
from pathlib import Path
from urllib.parse import urlsplit

PROFILE = "/run/secrets/service.toml"
PROTOCOLS = ("OUTLINE", "XRAY", "TRUST_TUNNEL")


class Fault(Exception):
    pass


class SelectionError(Exception):
    pass


class RuntimeFailed(Fault):
    pass


class TunnelFailed(Exception):
    pass


def cli(*args):
    result = subprocess.run(["dobby-cli", *args], capture_output=True, timeout=40, check=False)
    reply = json.loads(result.stdout)
    if not reply.get("ok") or result.returncode:
        if args[0] == "start" and reply.get("error", {}).get("code") == "PROBE_FAILED":
            raise TunnelFailed
        if args[0] == "start" and reply.get("error", {}).get("code") == "RUNTIME_FAILED":
            raise RuntimeFailed
        raise Fault
    return reply["result"]


def observe(url):
    endpoint = urlsplit(url)
    if (
        endpoint.scheme != "https"
        or not endpoint.hostname
        or endpoint.username
        or endpoint.fragment
        or endpoint.query
    ):
        raise Fault
    conn = http.client.HTTPSConnection(endpoint.hostname, endpoint.port or 443, timeout=6)
    try:
        conn.request("GET", endpoint.path or "/", headers={"Cache-Control": "no-store"})
        response = conn.getresponse()
        if response.status != 200:
            raise OSError
        return ip_address(response.read(65).strip().decode("ascii"))
    finally:
        conn.close()


def idle(snapshot):
    return (
        snapshot["state"] in ("IDLE", "CONFIGURED", "FAILED")
        and snapshot["vpn_active"] is False
        and snapshot["cleanup_complete"] is True
        and (snapshot.get("last_failure") or {}).get("code") != "CLEANUP_FAILED"
    )


def choose(cfg, protocol, selector):
    profiles = cfg.get("profiles")
    if not isinstance(profiles, list) or not profiles:
        raise SelectionError
    if selector is None:
        if len(profiles) != 1:
            raise SelectionError
        only = profiles[0]
        if (
            not isinstance(only, dict)
            or type(only.get("index")) is not int
            or only["index"] != 0
            or only.get("protocol") != protocol
        ):
            raise SelectionError
        return only
    index, digest, description = selector
    if not (
        re.fullmatch(r"0|[1-9][0-9]{0,8}", index)
        and re.fullmatch(r"[a-f0-9]{64}", digest)
        and cfg.get("digest") == digest
        and description.strip()
        and description == description.strip()
    ):
        raise SelectionError
    matches = []
    for position, item in enumerate(profiles):
        if not (
            isinstance(item, dict)
            and type(item.get("index")) is int
            and item["index"] == position
            and item.get("protocol") in PROTOCOLS
            and isinstance(item.get("description"), str)
        ):
            raise SelectionError
        if item["protocol"] == protocol and item["description"].strip() == description:
            matches.append(item)
    if (
        len(matches) != 1
        or matches[0]["index"] != int(index)
        or matches[0]["description"] != description
    ):
        raise SelectionError
    return matches[0]


def verify(snapshot, cfg, chosen):
    active = snapshot["active_profile"]
    if not (
        snapshot["state"] == "CONNECTED"
        and snapshot["vpn_active"] is True
        and not snapshot["recovering"]
        and snapshot.get("pending_target") is None
        and snapshot["active_mode"] == "PROFILE_INDEX"
        and snapshot["session_id"] == cfg["session_id"]
        and snapshot["active_digest"] == cfg["digest"] == snapshot["digest"]
        and type(active["index"]) is int
        and type(snapshot["active_index"]) is int
        and active["index"] == snapshot["active_index"] == chosen["index"]
        and active["protocol"] == chosen["protocol"]
        and active.get("description") == chosen.get("description")
        and snapshot["generation"] > 0
    ):
        raise Fault


def connect(call, read, protocol, expected, selector):
    cfg = call("configure", PROFILE)
    chosen = choose(cfg, protocol, selector)
    if not cfg.get("session_id") or not cfg.get("digest"):
        raise Fault
    session = cfg["session_id"]
    started = None
    try:
        started = call(
            "start",
            "--profile",
            str(chosen["index"]),
            "--session-id",
            session,
            "--config-digest",
            cfg["digest"],
        )
        verify(started, cfg, chosen)
        try:
            seen = read()
        except (OSError, ValueError, http.client.HTTPException):
            seen = None
        after = call("snapshot")
        verify(after, cfg, chosen)
        if after["generation"] != started["generation"]:
            raise Fault
        return "ok" if seen == expected else "exit" if seen else "down"
    except TunnelFailed:
        return "down"
    except RuntimeFailed:
        # Only reaches the caller after the finally block verifies cleanup.
        return "runtime"
    finally:
        current = call("snapshot")
        if current["session_id"] != session:
            raise Fault
        if not idle(current):
            generation = current["generation"]
            if started and generation != started["generation"]:
                raise Fault
            call("stop", "--session-id", session, "--generation", str(generation))
        final = call("snapshot")
        if (
            not idle(final)
            or final["session_id"] != session
            or final.get("recovering")
            or final.get("pending_target") is not None
        ):
            raise Fault


def check(protocol, expected, read, call=cli, selector=None):
    result = checked_result(protocol, expected, read, call, selector)
    return "checker" if result == "runtime" else result


def checked_result(protocol, expected, read, call, selector):
    try:
        if protocol not in PROTOCOLS or not idle(call("snapshot")):
            return "checker"
        expected = ip_address(expected)
        try:
            before = read()
        except (OSError, ValueError, http.client.HTTPException):
            return "control"
        if before == expected:
            return "checker"
        result = connect(call, read, protocol, expected, selector)
        try:
            if read() != before:
                return "control"
        except (OSError, ValueError, http.client.HTTPException):
            return "control"
        return result
    except SelectionError:
        return "selection"
    except Exception:
        # CLI output and exceptions may contain credentials, IPs or subscription URLs.
        return "checker"


def emit(folder, at, result):
    temp = folder / ".next"
    temp.write_text(json.dumps({"at": at, "result": result}))
    temp.replace(folder / f"{at}.json")
    for item in folder.glob("*.json"):
        if item.stem.isdecimal() and int(item.stem) < at - 86400:
            item.unlink(missing_ok=True)


def main():
    if not Path("/.dockerenv").is_file() or not Path(PROFILE).is_file():
        raise Fault
    folder = Path("/out")
    interval = int(os.environ.get("CHECK_SECONDS", "120"))
    if not 30 <= interval <= 600:
        raise Fault
    url = os.environ["CONTROL_URL"]
    pins = tuple(
        os.environ.get(key, "") for key in ("PROFILE_INDEX", "CONFIG_SHA256", "PROFILE_DESCRIPTION")
    )
    selector = pins if any(pins) else None
    while True:
        started = time.monotonic()
        result = check(
            os.environ["PROTOCOL"],
            os.environ["EXPECTED_EXIT"],
            lambda: observe(url),
            selector=selector,
        )
        emit(folder, int(time.time()), result)
        if result == "checker":
            # Never reuse a possibly dirty network namespace.
            time.sleep(interval)
            return
        time.sleep(max(1, interval - (time.monotonic() - started)))


if __name__ == "__main__":
    main()
