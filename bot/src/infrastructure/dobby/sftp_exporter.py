import posixpath
from pathlib import Path
from typing import Any, Optional

import asyncssh
from loguru import logger

from .exporter import UserExporter

CONNECT_TIMEOUT_SECONDS = 20


class SftpUserExporter(UserExporter):
    """Writes the key list to the VPN server over SFTP: whole file, then rename.

    The server side gives this user SFTP only: no shell, no commands. The bot writes
    inbox/keys.txt and reads outbox/status.json, where the server explains a refused list.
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
        known_hosts = asyncssh.import_known_hosts(f"[{self.host}]:{self.port} {self.host_key}\n")
        return asyncssh.connect(
            self.host,
            port=self.port,
            username=self.username,
            client_keys=[str(self.key_path)],
            known_hosts=known_hosts,
            connect_timeout=CONNECT_TIMEOUT_SECONDS,
        )

    async def export(self, content: bytes) -> None:
        final = self._path("inbox", "keys.txt")
        temp = self._path("inbox", ".keys.txt.tmp")
        async with self._connect() as conn, conn.start_sftp_client() as sftp:
            async with sftp.open(temp, "wb") as f:
                await f.write(content)
            # posix-rename replaces the old file at once, so the server never sees half a list.
            await sftp.posix_rename(temp, final)
        logger.info(f"Wrote the key list over SFTP ({len(content)} bytes)")

    async def read_status(self) -> Optional[str]:
        try:
            async with self._connect() as conn, conn.start_sftp_client() as sftp:
                async with sftp.open(self._path("outbox", "status.json"), "r") as f:
                    data = await f.read()
                    return data if isinstance(data, str) else data.decode()
        except (OSError, asyncssh.Error) as e:
            logger.warning(f"Could not read the server status over SFTP: {e}")
            return None
