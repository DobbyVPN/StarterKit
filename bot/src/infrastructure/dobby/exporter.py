import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, Sequence
from uuid import UUID

SCHEMA_VERSION = 1


@dataclass(frozen=True, order=True)
class ExportedUser:
    # The permanent random login the bot issues to a user, never a Telegram id or name.
    # The key in the subscription link is built from it, so it must not change.
    id: UUID


def key_for(login: UUID) -> str:
    """The key in the subscription link: 32 hex characters of the random login."""
    return login.hex


def serialize_users(keys: Sequence[str], generation: int) -> bytes:
    """users.json for the VPN server: the whole list of active keys (agreed 02.12).

    Listed keys are served, omitted keys are revoked. No dates and no personal data: the bot
    decides who is served, including the cut-off at expiry. An empty list revokes everyone. The
    server ignores an identical repeat and rejects a generation older than the last one it
    applied.
    """
    payload = {"schema": SCHEMA_VERSION, "generation": generation, "users": sorted(keys)}
    return json.dumps(payload, separators=(",", ":")).encode()


class UserExporter(Protocol):
    """Hands the whole key list to the VPN server. Must replace, not append."""

    async def export(self, content: bytes) -> None: ...


class FileUserExporter(UserExporter):
    """Writes the file to a local path atomically: temp file in the same dir, fsync, rename."""

    def __init__(self, path: Path) -> None:
        self.path = path

    async def export(self, content: bytes) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=f".{self.path.name}.", dir=self.path.parent)
        try:
            with os.fdopen(fd, "wb") as tmp:
                tmp.write(content)
                tmp.flush()
                os.fsync(tmp.fileno())
            os.chmod(tmp_name, 0o644)
            os.replace(tmp_name, self.path)
        except BaseException:
            Path(tmp_name).unlink(missing_ok=True)
            raise
