"""Bound each HTTPS observation, including libc resolver and slow responses."""

import http.client
import ipaddress
import os
import socket
import ssl
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit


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


def fetch(url, progress, version=4):
    target = endpoint(url)
    host = target.hostname
    family = socket.AF_INET6 if version == 6 else socket.AF_INET
    phase = "dns"
    try:
        progress(phase)
        info = socket.getaddrinfo(host, target.port or 443, family, socket.SOCK_STREAM)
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
                    body = response.read(65)
                    if len(body) >= 65 or (response.length or 0) > 0:
                        return "invalid"
                    observed = ipaddress.ip_address(body.strip().decode("ascii"))
                    if observed.version != version or "%" in str(observed):
                        return "invalid"
                    return str(observed)
    except TimeoutError:
        return timed_out(phase)
    except ssl.SSLError:
        return "tls"
    except (ValueError, http.client.HTTPException):
        return "invalid"
    except OSError:
        return phase if phase != "response" else "unknown"


def timed_out(phase):
    return {"dns": "dns_timeout", "tcp": "tcp", "tls": "tls", "response": "response_timeout"}.get(
        phase, "unknown"
    )


def bounded(url, version=4):
    # A socket timeout alone cannot interrupt getaddrinfo. Reap the helper
    # before the next VPN transition, even when the resolver hangs.
    try:
        proc = subprocess.run(
            [sys.executable, "-B", __file__, str(version)],
            input=url.encode(),
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=6,
        )
    except subprocess.TimeoutExpired as exc:
        lines = (exc.stdout or b"").splitlines()
        return timed_out(lines[-1].decode() if lines else "")
    if proc.returncode:
        return "unknown"
    result = proc.stdout.decode().splitlines()[-1]
    try:
        return ipaddress.ip_address(result)
    except ValueError:
        return result


def reader(primary, version=4):
    backup = os.getenv("CONTROL_BACKUP_URL", "")
    urls = [primary] + ([backup] if backup else [])
    if len({endpoint(url).hostname for url in urls}) != len(urls):
        raise ValueError("Duplicate IP check host")

    def read():
        with ThreadPoolExecutor(max_workers=len(urls)) as pool:
            return dict(
                zip(("primary", "backup"), pool.map(lambda url: bounded(url, version), urls))
            )

    return read


if __name__ == "__main__":
    print(fetch(sys.stdin.read(), lambda phase: print(phase, flush=True), int(sys.argv[1])))
