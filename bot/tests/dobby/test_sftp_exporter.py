"""The SFTP exporter against a real SFTP server (asyncssh, in process, on localhost)."""

from pathlib import Path
from typing import Any, AsyncIterator

import asyncssh
import pytest

from src.infrastructure.dobby.sftp_exporter import SftpUserExporter, known_host


@pytest.fixture
async def server(tmp_path: Path) -> AsyncIterator[dict[str, Any]]:
    root = tmp_path / "root"
    (root / "inbox").mkdir(parents=True)
    host_key = asyncssh.generate_private_key("ssh-ed25519")
    client_key = asyncssh.generate_private_key("ssh-ed25519")
    key_path = tmp_path / "client_key"
    client_key.write_private_key(str(key_path))
    authorized = asyncssh.import_authorized_keys(client_key.export_public_key().decode())

    def sftp_factory(chan: Any) -> asyncssh.SFTPServer:
        return asyncssh.SFTPServer(chan, chroot=str(root).encode())

    listener = await asyncssh.listen(
        "127.0.0.1",
        0,
        server_host_keys=[host_key],
        authorized_client_keys=authorized,
        sftp_factory=sftp_factory,
        allow_scp=False,
    )
    port = listener.sockets[0].getsockname()[1]
    yield {
        "root": root,
        "port": port,
        "key_path": key_path,
        "host_key": host_key.export_public_key().decode().strip(),
    }
    listener.close()
    await listener.wait_closed()


def exporter(server: dict[str, Any], host_key: str = "") -> SftpUserExporter:
    return SftpUserExporter(
        host="127.0.0.1",
        port=server["port"],
        username="dobbybot",
        key_path=server["key_path"],
        host_key=host_key or server["host_key"],
    )


async def test_writes_the_whole_list_and_replaces_it(server: dict[str, Any]) -> None:
    await exporter(server).export(b"# keys\naaaa\n")
    await exporter(server).export(b"# keys\nbbbb\n")
    inbox = server["root"] / "inbox"
    assert (inbox / "users.json").read_bytes() == b"# keys\nbbbb\n"
    # No temporary file is left behind for the server to pick up.
    assert sorted(p.name for p in inbox.iterdir()) == ["users.json"]


async def test_unknown_host_key_is_refused(server: dict[str, Any]) -> None:
    other = asyncssh.generate_private_key("ssh-ed25519").export_public_key().decode().strip()
    with pytest.raises(asyncssh.Error):
        await exporter(server, host_key=other).export(b"# keys\n")
    assert not (server["root"] / "inbox" / "users.json").exists()


def test_host_key_line_matches_known_hosts_on_any_port() -> None:
    # Port 22 is written without brackets; with them the pinned key never matched on port 22.
    assert known_host("vpn.example.com", 22) == "vpn.example.com"
    assert known_host("vpn.example.com", 2222) == "[vpn.example.com]:2222"
