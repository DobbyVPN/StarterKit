import os
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest
from cryptography.exceptions import InvalidTag

from src.npd import login, session
from src.npd.issuer import Cabinet

DATA = {
    "refreshToken": "synthetic-refresh-token",
    "inn": "000000000000",
    "shop": "123456789",
    "deviceId": "synthetic-device",
}


def test_sealed_at_rest_and_atomic_on_error(npd_key, tmp_path, monkeypatch):
    path = tmp_path / "session.json"
    session.save(path, DATA)
    first = path.read_bytes()
    session.save(path, DATA)
    second = path.read_bytes()
    assert first != second and session.load(path) == DATA
    for value in DATA.values():
        assert value.encode() not in second

    def interrupt(source, target):
        assert b"replacement-secret" not in Path(source).read_bytes()
        raise OSError("interrupted")

    monkeypatch.setattr(os, "replace", interrupt)
    with pytest.raises(OSError):
        session.save(path, {**DATA, "refreshToken": "replacement-secret"})
    assert path.read_bytes() == second
    assert set(tmp_path.iterdir()) == {path, npd_key.parent}


@pytest.mark.parametrize(
    "reason",
    ["lost", "short", "wrong", "public", "tampered", "plaintext", "symlink", "link", "truncated"],
)
async def test_fail_closed(npd_key, tmp_path, reason):
    path = tmp_path / "session.json"
    session.save(path, DATA)
    if reason == "lost":
        npd_key.unlink()
    elif reason == "short":
        npd_key.write_bytes(os.urandom(16))
    elif reason == "wrong":
        npd_key.write_bytes(os.urandom(32))
    elif reason == "public":
        npd_key.chmod(0o644)
    elif reason == "tampered":
        content = bytearray(path.read_bytes())
        content[-10] = ord("A") if content[-10] != ord("A") else ord("B")
        path.write_bytes(content)
    elif reason == "plaintext":
        path.write_text('{"shop":"123456789","refreshToken":"legacy"}')
    elif reason == "symlink":
        real = npd_key.rename(npd_key.with_suffix(".original"))
        npd_key.symlink_to(real)
    elif reason == "link":
        os.link(path, tmp_path / "duplicate")
    elif reason == "truncated":
        path.write_bytes(path.read_bytes()[:20])

    original = path.read_bytes()
    client = AsyncMock()
    cabinet = Cabinet(client, path)
    cabinet.token, cabinet.inn, cabinet.until = "cached", DATA["inn"], float("inf")
    errors = (InvalidTag, OSError, ValueError)
    with pytest.raises(errors):
        await cabinet.authorize(DATA["shop"])
    with pytest.raises(errors):
        await login.enroll(client, path, DATA["shop"], Mock(return_value=DATA["inn"]))
    assert not client.mock_calls
    assert path.read_bytes() == original


async def test_no_key_before_first_login(npd_key, tmp_path):
    npd_key.unlink()
    client, ask = AsyncMock(), Mock()
    with pytest.raises(FileNotFoundError):
        await login.enroll(client, tmp_path / "session.json", "123", ask)
    ask.assert_not_called()
    assert not client.mock_calls
