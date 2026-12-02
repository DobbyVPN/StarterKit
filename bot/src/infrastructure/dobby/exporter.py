import hashlib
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


def service_key(secret: str) -> str:
    """A key no user ever gets, listed only when every subscription has ended.

    The server refuses an empty list (it may be a reinstalled bot with an empty database), so
    when all subscriptions end for real, the bot lists this key alone and everyone else is
    revoked. Derived from the bot's secret: stable while .env is kept, and nobody can guess it.
    """
    return hashlib.sha256(b"dobby-service-key:" + secret.encode()).hexdigest()[:32]


def serialize_users(keys: Sequence[str], generation: int) -> bytes:
    """users.json for the VPN server: the whole list of active keys (agreed 02.12).

    Listed keys are served, omitted keys are revoked. No dates and no personal data: the bot
    decides who is served, including the cut-off at expiry. The server ignores an identical
    repeat and rejects a generation older than the last one it applied.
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
