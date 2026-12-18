"""Local Firefox protocol restricted to the disconnected container."""
import json
import socket
import sys
import time
from pathlib import Path


def offline():
    return all(name == "lo" or not int(Path("/sys/class/net", name, "flags").read_text(), 16) & 1
               for _, name in socket.if_nameindex())


class Firefox:
    def __init__(self):
        self.sock = socket.create_connection(("127.0.0.1", 2828), 18)
        self.stream = self.sock.makefile('rb')
        self.counter = 0
        if self.receive().get("marionetteProtocol") != 3:
            raise RuntimeError
        self.call("NewSession", {"capabilities": {"alwaysMatch": {"unhandledPromptBehavior": "ignore"}}})

    def receive(self):
        size = bytearray()
        while len(size) < 9:
            c = self.stream.read(1)
            if c == b':':
                return json.loads(self.stream.read(int(size)))
            if not c.isdigit():
                break
            size.extend(c)
        raise ValueError

    def call(self, cmd, args):
        if not offline():
            raise RuntimeError
        self.counter += 1
        data = json.dumps([0, self.counter, "WebDriver:" + cmd, args]).encode()
        self.sock.sendall(str(len(data)).encode()+b':'+data)
        kind, seq, err, answer = self.receive()
        if kind != 1 or seq != self.counter or err:
            raise RuntimeError
        return answer
