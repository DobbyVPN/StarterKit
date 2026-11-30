import os
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional, Protocol, Sequence
from uuid import UUID


@dataclass(frozen=True, order=True)
class ExportedUser:
    # The permanent random login the bot issues to a user, never a Telegram id or name.
    # The key in the subscription link is built from it, so it must not change.
    id: UUID


def key_for(login: UUID) -> str:
    """The key in the subscription link: 32 hex characters of the random login."""
    return login.hex


def serialize_users(users: Sequence[ExportedUser], generated_at: datetime) -> bytes:
    """The whole list of active keys, one per line. A key missing from the list loses access.

    No dates and no personal data: the bot decides who is served, including the cut-off at
    expiry. generated_at only goes into a comment line, which the server skips.
    """
    lines = [f"# dobby keys, {_iso(generated_at)}"]
    lines += [key_for(user.id) for user in sorted(users)]
    return ("\n".join(lines) + "\n").encode()


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


class UserExporter(Protocol):
    """Hands the whole key list to the VPN server. Must replace, not append."""

    async def export(self, content: bytes) -> None: ...

    async def read_status(self) -> Optional[str]:
        """What the server last reported about the list, if it reports anything."""
        ...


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

    async def read_status(self) -> Optional[str]:
        status = self.path.parent / "status.json"
        return status.read_text(encoding="utf-8") if status.exists() else None
