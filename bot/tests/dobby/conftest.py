import os

import pytest

from src.npd import session


@pytest.fixture
def npd_key(tmp_path, monkeypatch):
    directory = tmp_path / "keys"
    directory.mkdir(mode=0o700)
    key = directory / "npd-session.key"
    key.touch(mode=0o600)
    key.write_bytes(os.urandom(32))
    monkeypatch.setattr(session, "KEY", key)
    return key
