import posixpath
from pathlib import Path
from typing import Any

import asyncssh
from loguru import logger

from .exporter import UserExporter

CONNECT_TIMEOUT_SECONDS = 20


def known_host(host: str, port: int) -> str:
    """The host as known_hosts writes it: plain on port 22, [host]:port on any other."""
    return host if port == 22 else f"[{host}]:{port}"


def _known_hosts(host: str, port: int, host_key: str) -> Any:
    return asyncssh.import_known_hosts(f"{known_host(host, port)} {host_key}\n")


class SftpUserExporter(UserExporter):
    """Writes the key list to the VPN server over SFTP: whole file, then rename.

    The account starts in its upload folder, where it may only write and rename: no listing, no
    reading back, no shell, one session at a time. The server picks up users.sls once renamed.
    Whether the list was applied, the bot learns from the links themselves.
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
    ) -> None:
        self.host = host
        self.port = port
        self.username = username
        self.key_path = key_path
        self.host_key = host_key
        self.base_dir = base_dir

    def _path(self, *parts: str) -> str:
        return posixpath.join(self.base_dir, *parts) if self.base_dir else posixpath.join(*parts)

    def _connect(self) -> Any:
        return asyncssh.connect(
            self.host,
            port=self.port,
            username=self.username,
            client_keys=[str(self.key_path)],
            known_hosts=_known_hosts(self.host, self.port, self.host_key),
            connect_timeout=CONNECT_TIMEOUT_SECONDS,
        )

    async def export(self, content: bytes) -> None:
        final = self._path("users.sls")
        temp = self._path("users.sls.tmp")
        async with self._connect() as conn, conn.start_sftp_client() as sftp:
            async with sftp.open(temp, "wb") as f:
                await f.write(content)
            # posix-rename replaces the old file at once, so the server never sees half a list.
            await sftp.posix_rename(temp, final)
        logger.info(f"Wrote the key list over SFTP ({len(content)} bytes)")
