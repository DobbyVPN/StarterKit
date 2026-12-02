import posixpath
from contextlib import AsyncExitStack
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

import asyncssh
from loguru import logger

from .exporter import UserExporter

CONNECT_TIMEOUT_SECONDS = 20


def known_host(host: str, port: int) -> str:
    """The host as known_hosts writes it: plain on port 22, [host]:port on any other."""
    return host if port == 22 else f"[{host}]:{port}"


@dataclass(frozen=True)
class JumpHost:
    """The seller's ingress in Russia: the VPN server is reachable only through it.

    The bot's account there may only forward to the VPN server's SSH port; its host key is
    pinned like the VPN server's. The same bot key logs in to both.
    """

    host: str
    port: int
    username: str
    host_key: str


def _known_hosts(host: str, port: int, host_key: str) -> Any:
    return asyncssh.import_known_hosts(f"{known_host(host, port)} {host_key}\n")


class SftpUserExporter(UserExporter):
    """Writes the key list to the VPN server over SFTP: whole file, then rename.

    The server gives this account SFTP write access to inbox/ only: no shell, no commands, no
    reading back. Whether the list was applied, the bot learns from the links themselves.
    The server's host key is pinned: an unknown key is refused, never trusted on first use.
    """

    def __init__(
        self,
        host: str,
        port: int,
        username: str,
        key_path: Path,
        host_key: str,
        base_dir: str = "",
        jump: Optional[JumpHost] = None,
    ) -> None:
        self.host = host
        self.port = port
        self.username = username
        self.key_path = key_path
        self.host_key = host_key
        self.base_dir = base_dir
        self.jump = jump

    def _path(self, *parts: str) -> str:
        return posixpath.join(self.base_dir, *parts) if self.base_dir else posixpath.join(*parts)

    def _connect(self, tunnel: Any = None) -> Any:
        return asyncssh.connect(
            self.host,
            port=self.port,
            username=self.username,
            client_keys=[str(self.key_path)],
            known_hosts=_known_hosts(self.host, self.port, self.host_key),
            connect_timeout=CONNECT_TIMEOUT_SECONDS,
            tunnel=tunnel,
        )

    def _connect_jump(self, jump: JumpHost) -> Any:
        return asyncssh.connect(
            jump.host,
            port=jump.port,
            username=jump.username,
            client_keys=[str(self.key_path)],
            known_hosts=_known_hosts(jump.host, jump.port, jump.host_key),
            connect_timeout=CONNECT_TIMEOUT_SECONDS,
        )

    async def export(self, content: bytes) -> None:
        final = self._path("inbox", "users.json")
        temp = self._path("inbox", "users.json.tmp")
        async with AsyncExitStack() as stack:
            tunnel = None
            if self.jump:
                tunnel = await stack.enter_async_context(self._connect_jump(self.jump))
            conn = await stack.enter_async_context(self._connect(tunnel))
            sftp = await stack.enter_async_context(conn.start_sftp_client())
            async with sftp.open(temp, "wb") as f:
                await f.write(content)
            # posix-rename replaces the old file at once, so the server never sees half a list.
            await sftp.posix_rename(temp, final)
        logger.info(f"Wrote the key list over SFTP ({len(content)} bytes)")
