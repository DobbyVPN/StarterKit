"""Bound each HTTPS observation, including libc resolver and slow responses."""

import errno
import http.client
import ipaddress
import os
import re
import socket
import ssl
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from typing import NamedTuple
from urllib.parse import urlsplit


import dns_path

COUNTRY_URL = "https://www.cloudflare.com/cdn-cgi/trace"
# ISO 3166-1 alpha-2 from tzdata iso3166.tab. Unknown codes never pass.
COUNTRIES = frozenset("""
AD AE AF AG AI AL AM AO AQ AR AS AT AU AW AX AZ BA BB BD BE BF BG BH BI BJ BL BM BN BO BQ BR BS
BT BV BW BY BZ CA CC CD CF CG CH CI CK CL CM CN CO CR CU CV CW CX CY CZ DE DJ DK DM DO DZ EC EE
EG EH ER ES ET FI FJ FK FM FO FR GA GB GD GE GF GG GH GI GL GM GN GP GQ GR GS GT GU GW GY HK HM
HN HR HT HU ID IE IL IM IN IO IQ IR IS IT JE JM JO JP KE KG KH KI KM KN KP KR KW KY KZ LA LB LC
LI LK LR LS LT LU LV LY MA MC MD ME MF MG MH MK ML MM MN MO MP MQ MR MS MT MU MV MW MX MY MZ NA
NC NE NF NG NI NL NO NP NR NU NZ OM PA PE PF PG PH PK PL PM PN PR PS PT PW PY QA RE RO RS RU RW
SA SB SC SD SE SG SH SI SJ SK SL SM SN SO SR SS ST SV SX SY SZ TC TD TF TG TH TJ TK TL TM TN TO
TR TT TV TW TZ UA UG UM US UY UZ VA VC VE VG VI VN VU WF WS YE YT ZA ZM ZW
""".split())


class Location(NamedTuple):
    ip: ipaddress.IPv4Address
    code: str


def parse_location(body):
    fields = {}
    for line in body.decode("ascii").splitlines():
        key, _, value = line.partition("=")
        if key in ("ip", "loc"):
            if key in fields:
                raise ValueError
            fields[key] = value
    address = ipaddress.IPv4Address(fields.get("ip", ""))
    if fields.get("loc") not in COUNTRIES:
        raise ValueError
    return f"{address} {fields['loc']}"


def endpoint(url):
    target = urlsplit(url)
    if (
        target.scheme != "https"
        or not target.hostname
        or target.username is not None
        or target.query
        or target.fragment
        or not target.hostname.isascii()
        or any(ord(c) < 33 or ord(c) > 126 for c in url)
    ):
        raise ValueError
    return target


class Resolved(NamedTuple):
    value: object
    at_ns: int


class Retried(NamedTuple):
    value: object


class Measured(NamedTuple):
    value: object
    detail: list
    windows: tuple = ()
    paths: tuple = ()


def error_code(exc):
    if isinstance(exc, socket.gaierror):
        for name in ("EAI_AGAIN", "EAI_FAIL", "EAI_NONAME", "EAI_SYSTEM"):
            if exc.errno == getattr(socket, name, None):
                return name
    if isinstance(exc, TimeoutError):
        return "ETIMEDOUT"
    if isinstance(exc, ssl.SSLCertVerificationError):
        return "CERT"
    if isinstance(exc, ssl.SSLError):
        return "SSL"
    code = errno.errorcode.get(exc.errno)
    return code if code in {"ECONNRESET", "ECONNREFUSED", "EPIPE", "ENETUNREACH",
                             "EHOSTUNREACH", "ETIMEDOUT", "EACCES"} else "OTHER"


def resolve(host, port, family, progress):
    # The helper makes the retry explicit so recovered DNS errors stay measurable.
    args = (host, port, family, socket.SOCK_STREAM)
    progress("dns")
    try:
        return socket.getaddrinfo(*args)
    except socket.gaierror as exc:
        if exc.errno != socket.EAI_AGAIN:
            raise
    except TimeoutError:
        pass
    progress("dns")
    return socket.getaddrinfo(*args)


def fetch(url, progress, version=4):
    target = endpoint(url)
    host = target.hostname
    family = socket.AF_INET6 if version == 6 else socket.AF_INET
    phase = "dns"
    try:
        info = resolve(host, target.port or 443, family, progress)
        phase = "tcp"
        progress(phase)
        with socket.socket(family, socket.SOCK_STREAM) as raw:
            raw.settimeout(4)
            raw.connect(info[0][4])
            phase = "tls"
            progress(phase)
            with ssl.create_default_context().wrap_socket(raw, server_hostname=host) as sock:
                path = target.path or "/"
                phase = "response"
                progress(phase)
                sock.sendall(
                    (
                        f"GET {path} HTTP/1.1\r\nHost: {target.netloc}\r\n"
                        "Cache-Control: no-store\r\nConnection: close\r\n\r\n"
                    ).encode("ascii")
                )
                with http.client.HTTPResponse(sock) as response:
                    response.begin()
                    if response.status != 200:
                        return (
                            f"http_{response.status}" if 100 <= response.status < 600 else "invalid"
                        )
                    if url == COUNTRY_URL:
                        body = response.read(4097)
                        if len(body) > 4096 or (response.length or 0) > 0:
                            return "invalid"
                        return parse_location(body)
                    body = response.read(65)
                    if len(body) >= 65 or (response.length or 0) > 0:
                        return "invalid"
                    observed = ipaddress.ip_address(body.strip().decode("ascii"))
                    if observed.version != version or "%" in str(observed):
                        return "invalid"
                    return str(observed)
    except TimeoutError as exc:
        progress(error_code(exc))
        return timed_out(phase)
    except ssl.SSLError as exc:
        progress(error_code(exc))
        return "tls"
    except (ValueError, http.client.HTTPException):
        return "invalid"
    except OSError as exc:
        progress(error_code(exc))
        return phase if phase != "response" else "unknown"


def timed_out(phase):
    return {"dns": "dns_timeout", "tcp": "tcp", "tls": "tls", "response": "response_timeout"}.get(
        phase, "unknown"
    )


def bounded(url, version=4):
    # A socket timeout alone cannot interrupt getaddrinfo. Reap the helper
    # before the next VPN transition, even when the resolver hangs.
    started = time.monotonic_ns()
    expired = False
    try:
        proc = subprocess.run(
            [sys.executable, "-B", __file__, str(version)],
            # One libc attempt per call, never two nested pairs of retries.
            env={**os.environ, "RES_OPTIONS": "timeout:1 attempts:1"},
            input=url.encode(),
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=6,
        )
    except subprocess.TimeoutExpired as exc:
        raw = (exc.stdout or b"").splitlines()
        expired = True
    else:
        raw = proc.stdout.splitlines()
    end = time.monotonic_ns()
    steps = []
    lines = []
    for line in raw:
        if line.startswith(b"@"):
            name, _, stamp = line[1:].partition(b":")
            if stamp.isdigit():
                steps.append((name.decode(), int(stamp)))
        else:
            lines.append(line)
    if expired:
        result = timed_out(lines[-1].decode().partition(":")[0] if lines else "")
    else:
        result = lines[-1].decode() if lines and not proc.returncode else "unknown"
    try:
        if url == COUNTRY_URL:
            if " " in result:
                address, code = result.split(" ", 1)
                result = Location(ipaddress.IPv4Address(address), code) if code in COUNTRIES else "invalid"
        else:
            result = ipaddress.ip_address(result)
    except ValueError:
        pass
    outcome = result if isinstance(result, str) else "ok"
    if not re.fullmatch(r"ok|dns|dns_timeout|tcp|tls|response_timeout|http_[1-5][0-9]{2}|invalid|unknown",outcome):
        outcome="unknown"
    if lines[:2] == [b"dns", b"dns"]:
        result = Retried(result)
    for line in lines:
        if line.startswith(b"tcp:") and line[4:].isdigit():
            result = Resolved(result, int(line[4:]))
            break
    if steps:
        phase = "helper"
        code = "DEADLINE" if expired else "-"
        dns = []
        windows = []
        for i, (name, at) in enumerate(steps):
            if name in ("dns", "tcp", "tls", "response"):
                phase = name
                if name == "dns":
                    stop = steps[i + 1][1] if i + 1 < len(steps) else end
                    windows.append((at, stop))
                    dns.append(min(120000, round((stop - at) / 1e6)))
            elif not expired:
                code = name
        host = endpoint(url).hostname
        alias = next((k for k, v in dns_path.HOSTS.items() if host == v), "custom")
        return Measured(result, [alias, phase, outcome, code,
                                 min(120000, round((end-started)/1e6)), dns], tuple(windows))
    return result


def reader(primary, version=4):
    backup = os.getenv("CONTROL_BACKUP_URL", "")
    urls = [primary] + ([backup] if backup else [])
    if len({endpoint(url).hostname for url in urls}) != len(urls):
        raise ValueError("Duplicate IP check host")

    observer = dns_path.open_observer() if version == 4 else None

    def read(*, country=False):
        targets = dict(zip(("primary", "backup"), urls))
        if country:
            targets["country"] = COUNTRY_URL
        offset = dns_path.offset_ns()
        with ThreadPoolExecutor(max_workers=len(targets)) as pool:
            values = dict(zip(targets, pool.map(lambda url: bounded(url, version), targets.values())))
        events = dns_path.read_events(observer, offset)
        for key, value in values.items():
            if isinstance(value, Measured) and value.windows:
                paths = dns_path.paths(value.detail[0], value.windows, events)
                values[key] = value._replace(paths=tuple(paths))
        return values

    return read


if __name__ == "__main__":
    def progress(phase):
        # The parent and its helpers share the Linux monotonic clock.
        stamp = time.monotonic_ns()
        print(f"@{phase}:{stamp}", flush=True)
        if phase in ("dns", "tcp", "tls", "response"):
            print(f"tcp:{stamp}" if phase == "tcp" else phase, flush=True)

    print(fetch(sys.stdin.read(), progress, int(sys.argv[1])))
