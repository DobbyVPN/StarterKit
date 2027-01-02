"""Isolated single-profile or sequential VPN checks. No Telegram credentials."""

from dataclasses import dataclass, field
import fcntl
import http.client
import json
import os
import re
import stat
import subprocess
import time
from ipaddress import ip_address
from pathlib import Path
from urllib.parse import urlsplit

import ip_check

DYNAMIC = "dynamic"
NON_RU = "dynamic_non_ru"
DYNAMIC_MODES = (DYNAMIC, NON_RU)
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


class Backend:
    """Own only the disposable probe process, never signal an external PID."""

    def __init__(self, binary="/opt/dobbyvpn/bin/dobbyvpn-backend"):
        self.binary = binary
        self.start()

    def start(self):
        self.process = subprocess.Popen(
            [self.binary], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        for _ in range(40):
            if self.process.poll() is not None:
                raise Fault
            try:
                state = cli("snapshot")
            except (Fault, ValueError, OSError):
                time.sleep(0.25)
                continue
            self.require_idle(state)
            return
        raise Fault

    @staticmethod
    def require_idle(state):
        if not idle(state) or state.get("recovering") or state.get("pending_target") is not None:
            raise Fault

    def between_cycles(self):
        if self.process.poll() is not None:
            raise Fault
        if len(os.listdir(f"/proc/{self.process.pid}/fd")) < 128:
            return False
        self.require_idle(cli("snapshot"))
        self.process.terminate()
        if self.process.wait(timeout=15) != 0:
            raise Fault
        self.start()
        return True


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


def connect(call, read, protocol, expected, selector, report=None):
    cfg = call("configure", PROFILE)
    chosen = choose(cfg, protocol, selector)
    if not cfg.get("session_id") or not cfg.get("digest"):
        raise Fault
    session = cfg["session_id"]
    started = None
    try:
        begin = time.monotonic()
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
        if report is not None:
            report.connect_ms = round((time.monotonic() - begin) * 1000)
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


@dataclass
class Report:
    result: str = "checker"
    issues: dict = field(default_factory=dict)
    unsafe: bool = False
    connect_ms: int = 0
    response_ms: int | None = None
    dns_error: bool = False
    dns_retry_ms: int | None = None
    first_dns_ns: int | None = None
    direct: bool = False
    non_ru: dict | None = None
    calls: list = field(default_factory=list)
    dns_paths: list = field(default_factory=list)
    cycle: int | None = None

    def observe(self, read, stage, *, country=False):
        try:
            values = read(country=True) if country else read()
        except (OSError, ValueError, http.client.HTTPException):
            values = "unknown"
        if not isinstance(values, dict):
            values = {"primary": values}
        valid = {}
        if country:
            values = {"country": "unknown", **values}
        for source in (("primary", "backup", "country") if country else ("primary", "backup")):
            if source not in values:
                continue
            value = values[source]
            if isinstance(value, ip_check.Measured):
                self.calls.append([stage, source, *value.detail])
                self.dns_paths.append(list(value.paths))
                value = value.value
            if isinstance(value, ip_check.Resolved):
                if stage == "vpn" and (self.first_dns_ns is None or value.at_ns < self.first_dns_ns):
                    self.first_dns_ns = value.at_ns
                value = value.value
            if isinstance(value, ip_check.Retried):
                if stage == "vpn":
                    self.dns_error = True
                value = value.value
            if source == "country":
                if isinstance(value, ip_check.Location) and value.code in ip_check.COUNTRIES:
                    valid[source] = value
                    continue
                if not isinstance(value, str):
                    value = "invalid"
            if isinstance(value, str) or value is None:
                cause = value if value and re.fullmatch(
                    r"dns|dns_timeout|tcp|tls|response_timeout|http_[1-5][0-9]{2}|invalid", value
                ) else "unknown"
                if stage == "vpn" and cause in ("dns", "dns_timeout"):
                    self.dns_error = True
                self.issues.setdefault(source, [stage, cause])
            else:
                valid[source] = value
        return valid


def check(protocol, expected, read, call=cli, selector=None):
    return checked_result(protocol, expected, read, call, selector).result


def checked_result(protocol, expected, read, call, selector):
    report = Report()
    try:
        if protocol not in PROTOCOLS or not idle(call("snapshot")):
            return Report(unsafe=True)
        if expected not in DYNAMIC_MODES:
            expected = ip_address(expected)
        before = report.observe(read, "before")
        if not before:
            report.result = "control"
            return report
        if expected in before.values():
            return Report(unsafe=True)
        tunnel = {}
        attempted = False

        def through_vpn():
            nonlocal attempted
            attempted = True
            time.sleep(0.5)
            begin = time.monotonic_ns()
            sample = Report()
            tunnel.update(sample.observe(read, "vpn", country=expected == NON_RU))
            report.calls.extend(sample.calls)
            report.dns_paths.extend(sample.dns_paths)
            if not tunnel and all(
                sample.issues.get(key, [None, None])[1] in ("dns", "dns_timeout")
                for key in ("primary", "backup", "country")
            ):
                # Stay inside connect(): same session, generation and cleanup checks.
                report.dns_error = True
                time.sleep(1)
                sample = Report()
                tunnel.update(sample.observe(read, "vpn", country=True))
                report.calls.extend(sample.calls)
                report.dns_paths.extend(sample.dns_paths)
                report.dns_retry_ms = (
                    max(1, round((sample.first_dns_ns - begin) / 1_000_000))
                    if sample.first_dns_ns is not None else 0
                )
            report.dns_error |= sample.dns_error
            for key, issue in sample.issues.items():
                report.issues.setdefault(key, issue)
            report.response_ms = round((time.monotonic_ns() - begin) / 1_000_000)
            return next(iter(tunnel.values()), None)

        result = connect(call, through_vpn, protocol, expected, selector, report)
        after = report.observe(read, "after")
        location = tunnel.pop("country", None)
        stable = before.keys() & after.keys()
        changed = {key for key in stable if before[key] != after[key]}
        for key in changed:
            report.issues[key] = ["after", "changed"]
        report.unsafe = bool(changed or not stable)
        # Only compare observations from the same service across all three stages.
        direct = not report.unsafe and any(tunnel.get(key) == before[key] for key in stable)
        if location and not report.unsafe and any(location.ip == before[k] for k in stable):
            direct = True
        if expected == NON_RU and attempted:
            report.non_ru = {
                "ip": "same" if direct else (
                    "changed" if not report.unsafe and stable.intersection(tunnel) else "unknown"
                ),
                "country": location.code if location else None,
                "after": "changed" if changed else "restored" if stable else "unknown",
            }
        # A failed CLI probe and any observed mismatch take precedence over fallback.
        if result == "runtime":
            report.result = "checker"
        elif direct or (
            expected not in DYNAMIC_MODES and any(value != expected for value in tunnel.values())
        ):
            report.result = "exit"
            report.direct = direct
        elif result == "down" and not attempted:
            report.result = "down"
        elif location and location.code == "RU":
            report.result = "exit"
            report.issues["country"] = ["vpn", "ru"]
        elif expected == NON_RU and not location:
            report.result = "control"
        elif report.unsafe or not stable.intersection(tunnel):
            report.result = "control"
        else:
            report.result = "ok"
        return report
    except SelectionError:
        return Report("selection")
    except Exception:
        return Report(unsafe=True)


LOG_DIR = Path("/var/log/monitor")


def trim_logs(directory):
    """Bound disposable logs between profiles. CLI has exited, backend uses flock."""
    freed = 0
    for name in ("backend.jsonl", "cli.jsonl"):
        path = directory / name
        try:
            if path.lstat().st_size < 1024 * 1024:
                continue
            flags = os.O_WRONLY | os.O_NOFOLLOW | os.O_NONBLOCK
            lock_fd = os.open(directory / (name + ".lock"), flags | os.O_CREAT, 0o600)
            with os.fdopen(lock_fd, "wb") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                with os.fdopen(os.open(path, flags), "wb") as log:
                    info = os.fstat(log.fileno())
                    if stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                        log.truncate(0)
                        freed += info.st_size
        except OSError:
            # Busy writer or missing file. The tmpfs quota still applies.
            continue
    return freed


def local_stub():
    try:
        lines = Path("/etc/resolv.conf").read_text().splitlines()
        servers = [line.split()[1] for line in lines if line.split()[:1] == ["nameserver"]]
        return servers == ["127.0.0.53"]
    except (OSError, ValueError, IndexError):
        return False


def emit(folder, at, result):
    temp = folder / ".next"
    row = {"at": at, "result": result}
    if isinstance(result, Report):
        row["result"] = result.result
        if os.getenv("DOBBY_PROBE_TIMING") == "1" and result.response_ms is not None:
            row["timing"] = [result.connect_ms, result.response_ms, int(result.dns_error)]
            if result.dns_retry_ms is not None:
                row["dns_retry_ms"] = result.dns_retry_ms
        if result.cycle is not None:
            row["cycle"] = result.cycle
        if result.calls:
            row["calls"] = result.calls
            row["stub"] = local_stub()
            if any(any(paths) for paths in result.dns_paths):
                row["dns_paths"] = result.dns_paths
        if result.non_ru and result.result in ("ok", "control", "exit"):
            row["non_ru"] = result.non_ru
        if result.direct and result.result == "exit":
            row["direct"] = True
        if result.issues:
            row["issues"] = result.issues
            if result.unsafe and result.result in ("exit", "down"):
                row["unverified"] = True
    temp.write_text(json.dumps(row, separators=(",", ":")))
    temp.replace(folder / f"{at}.json")
    reports = sorted(
        (int(item.stem), item) for item in folder.glob("*.json") if item.stem.isdecimal()
    )
    for index, (timestamp, item) in enumerate(reports):
        if timestamp < at - 3600 or (timestamp < at and index < len(reports) - 128):
            item.unlink(missing_ok=True)
    if os.environ.get("DOBBY_LOG_ROOT") == str(LOG_DIR):
        return trim_logs(LOG_DIR)
    return 0


def main():
    if not Path("/.dockerenv").is_file() or not Path(PROFILE).is_file():
        raise Fault
    folder = Path("/out")
    interval = int(os.environ.get("CHECK_SECONDS", "120"))
    if not 30 <= interval <= 600:
        raise Fault
    expected = os.environ["EXPECTED_EXIT"]
    version = 4 if expected in DYNAMIC_MODES else ip_address(expected).version
    read = ip_check.reader(os.environ["CONTROL_URL"], version)
    pins = tuple(
        os.environ.get(key, "") for key in ("PROFILE_INDEX", "CONFIG_SHA256", "PROFILE_DESCRIPTION")
    )
    selector = pins if any(pins) else None
    backend = Backend()
    while True:
        started = time.monotonic()
        result = checked_result(
            os.environ["PROTOCOL"],
            expected,
            read, cli,
            selector=selector,
        )
        emit(folder, int(time.time()), result)
        if result.result == "checker" or result.unsafe:
            # Never reuse a possibly dirty network namespace.
            time.sleep(interval)
            return
        backend.between_cycles()
        time.sleep(max(1, interval - (time.monotonic() - started)))


if __name__ == "__main__":
    main()
