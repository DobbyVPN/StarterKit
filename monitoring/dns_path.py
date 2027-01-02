"""Optional Linux egress evidence for the isolated probe's three public DNS checks.

Attach before binding. Only the length tag, kernel timestamp and outgoing
interface are consumed. No packet bytes are copied into the application.
"""

import ctypes
import os
import re
import socket
import struct
import sys
import time

HOSTS = {
    "ipify": "api.ipify.org",
    "aws": "checkip.amazonaws.com",
    "cf": "www.cloudflare.com",
}
RESOLVERS = {"q": "9.9.9.9", "c": "1.1.1.1"}
TAGS = [(alias, resolver) for alias in HOSTS for resolver in RESOLVERS]
# Linux UAPI, 64-bit little-endian probe images.
SO_TIMESTAMPNS_NEW = 64
SO_ATTACH_FILTER = 26
ETH_P_ALL = 3
SKF_AD_PKTTYPE = 0xFFFFF004


def instructions():
    """Classic socket filter for outgoing IPv4 UDP A/AAAA questions only."""
    # Each tuple is (opcode, jump if true, jump if false, operand).
    accept = 0x06
    reject = (accept, 0, 0, 0)
    load = {1: 0x30, 2: 0x28, 4: 0x20}
    eq = 0x15
    program = []
    for width, offset, expected in (
        (1, SKF_AD_PKTTYPE, 4),
        (1, 0, 0x45),
        (1, 9, 17),
        (2, 22, 53),
        (2, 32, 1),  # exactly one question
    ):
        program.extend([(load[width], 0, 0, offset), (eq, 1, 0, expected), reject])
    # Reject fragments and responses.
    for offset, mask in ((6, 0x3FFF), (30, 0x8000)):
        program.extend([(load[2], 0, 0, offset), (0x45, 0, 1, mask), reject])
    for alias, host in HOSTS.items():
        name = (
            b"".join(
                bytes([len(part)]) + part.encode("ascii") for part in host.split(".")
            )
            + b"\0"
        )
        tests = []
        pos = 0
        while pos < len(name):
            size = next(n for n in (4, 2, 1) if n <= len(name) - pos)
            tests.append((load[size], 0, 0, 40 + pos))
            tests.append((eq, 0, 0, int.from_bytes(name[pos : pos + size], "big")))
            pos += size
        # The type and class occupy the next 4 bytes, in network order.
        match = [
            (load[4], 0, 0, 40 + pos),
            (eq, 2, 0, 0x00010001),
            (eq, 1, 0, 0x001C0001),
            reject,
            (load[4], 0, 0, 16),
        ]
        for resolver, ip in RESOLVERS.items():
            tag = 1 + TAGS.index((alias, resolver))
            match.extend(
                [
                    (eq, 0, 1, int.from_bytes(socket.inet_aton(ip), "big")),
                    (accept, 0, 0, tag),
                ]
            )
        match.append(reject)
        for i, (op, yes, no, arg) in enumerate(tests):
            skip = len(tests) + len(match) - i - 1
            program.append((op, yes, skip if op == eq else no, arg))
        program.extend(match)
    return program + [reject]


def open_observer():
    if (
        os.getenv("DOBBY_PROBE_DNS_PATH") != "1"
        or sys.platform != "linux"
        or struct.calcsize("P") != 8
    ):
        return None
    sock = None
    try:
        # Protocol zero receives nothing until the restricted filter is installed.
        sock = socket.socket(socket.AF_PACKET, socket.SOCK_DGRAM, 0)
        rules = instructions()
        buf = ctypes.create_string_buffer(
            b"".join(struct.pack("HBBI", *r) for r in rules)
        )
        program = struct.pack("HP", len(rules), ctypes.addressof(buf))
        sock.setsockopt(socket.SOL_SOCKET, SO_ATTACH_FILTER, program)
        sock.setsockopt(socket.SOL_SOCKET, SO_TIMESTAMPNS_NEW, 1)
        sock.setblocking(False)
        # Python requires a named device for AF_PACKET.bind. Use the Linux
        # wildcard ifindex so changing TUN indices do not leave stale bindings.
        addr = struct.pack("HHI12x", socket.AF_PACKET, socket.htons(ETH_P_ALL), 0)
        if ctypes.CDLL(None).bind(sock.fileno(), addr, len(addr)) != 0:
            raise OSError("DNS observer bind failed")
        return sock
    except (OSError, AttributeError, ValueError, struct.error):
        if sock is not None:
            sock.close()
        return None


def offset_ns():
    return time.time_ns() - time.monotonic_ns()


def read_events(sock, offset):
    if sock is None:
        return []
    events = []
    try:
        for _ in range(64):
            size, ancillary, _, address = sock.recvmsg_into(
                [bytearray(0)], socket.CMSG_SPACE(16), socket.MSG_TRUNC
            )
            if not 1 <= size <= len(TAGS) or address[2] != socket.PACKET_OUTGOING:
                continue
            interface = address[0]
            if not re.fullmatch(r"eth0|dobby[0-9]{1,6}", interface):
                continue
            for level, kind, value in ancillary:
                if level == socket.SOL_SOCKET and kind == SO_TIMESTAMPNS_NEW:
                    sec, ns = struct.unpack("qq", value)
                    alias, resolver = TAGS[size - 1]
                    events.append(
                        (sec * 10**9 + ns - offset, alias, resolver + "@" + interface)
                    )
    except BlockingIOError:
        if abs(offset_ns() - offset) <= 1_000_000:
            return events
    except (OSError, ValueError, IndexError, struct.error):
        pass
    return []


def paths(alias, windows, events):
    result = []
    for start, end in windows:
        hits = dict.fromkeys(
            path for at, target, path in events if target == alias and start <= at < end
        )
        result.append(",".join(hits) if len(hits) <= 2 else "")
    return result
