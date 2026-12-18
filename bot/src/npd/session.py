"""Private credentials shared only by the interactive login and the issuer."""

import base64
import fcntl
import json
import os
import stat
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import httpx
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

KEY = Path("/run/secrets/npd-session.key")
CONTEXT = b"StarterKit/npd/session/v1"
SESSION = Path("/npd-private/session.json")


def client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        base_url="https://lknpd.nalog.ru", trust_env=False, follow_redirects=False, timeout=10
    )


@contextmanager
def exclusive(path: Path) -> Iterator[None]:
    directory = path.parent
    info = directory.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_mode & 0o077:
        raise PermissionError
    with (directory / ".issuer.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def _private_bytes(path: Path) -> bytes:
    # Check the opened descriptor, not a path that can change between stat and read.
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077 or info.st_nlink != 1:
            raise PermissionError
        data = stream.read(65537)
        if len(data) > 65536:
            raise ValueError
        return data


def cipher() -> AESGCM:
    key = _private_bytes(KEY)
    if len(key) != 32:
        raise ValueError
    return AESGCM(key)


def load(path: Path) -> dict[str, Any]:
    envelope = json.loads(_private_bytes(path))
    if set(envelope) != {"v", "sealed"} or envelope["v"] != 1:
        raise ValueError("Unsupported NPD session")
    raw = base64.b64decode(envelope["sealed"], validate=True)
    data = json.loads(cipher().decrypt(raw[:12], raw[12:], CONTEXT))
    if not isinstance(data, dict):
        raise ValueError
    return data


def save(path: Path, data: Any) -> None:
    nonce = os.urandom(12)
    sealed = nonce + cipher().encrypt(nonce, json.dumps(data).encode(), CONTEXT)
    envelope = {"v": 1, "sealed": base64.b64encode(sealed).decode("ascii")}
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", delete=False) as f:
        try:
            json.dump(envelope, f)
            f.flush()
            os.fsync(f.fileno())
            os.replace(f.name, path)
        finally:
            Path(f.name).unlink(missing_ok=True)
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def device(device_id: str) -> dict[str, Any]:
    return {
        "sourceType": "WEB",
        "sourceDeviceId": device_id,
        "appVersion": "1.0.0",
        "metaDetails": {"userAgent": "StarterKit"},
    }


def required(data: Any, key: str) -> str:
    value = data[key]
    if not isinstance(value, str) or not value.strip():
        raise ValueError
    return value


async def validate(client: httpx.AsyncClient, data: Any, inn: str) -> str:
    token = required(data, "token")
    identities = [data.get("inn"), (data.get("profile") or {}).get("inn")]
    if not any(identities):
        response = await client.get("/api/v1/user", headers={"Authorization": f"Bearer {token}"})
        response.raise_for_status()
        identities.append(required(response.json(), "inn"))
    if any(value is not None and value != inn for value in identities):
        raise ValueError
    return token
