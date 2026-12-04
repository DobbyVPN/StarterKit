import os
import re
from pathlib import Path
from uuid import UUID

import pytest
import yaml

from src.infrastructure.dobby.exporter import (
    FileUserExporter,
    key_for,
    serialize_users,
)

A = UUID("00000000-0000-0000-0000-00000000000a")
B = UUID("00000000-0000-0000-0000-00000000000b")


# The VPN server's rules for users.sls (checked on the server 05.12): one field, users, a list
# of unique ids of 16-128 characters [A-Za-z0-9_-], plain YAML without tags or anchors.
SERVER_ID = re.compile(r"[A-Za-z0-9_-]{16,128}\Z")


def server_accepts(body: bytes) -> list[str]:
    assert b"!" not in body and b"&" not in body and b"*" not in body
    data = yaml.safe_load(body)
    assert isinstance(data, dict) and set(data) == {"users"}
    users = data["users"]
    assert isinstance(users, list) and len(set(users)) == len(users)
    assert all(isinstance(u, str) and SERVER_ID.fullmatch(u) for u in users)
    return users


def test_serialize_is_the_users_list_sorted_without_dates() -> None:
    body = serialize_users([B.hex, A.hex])
    assert body == f'users:\n  - "{A.hex}"\n  - "{B.hex}"\n'.encode()
    assert server_accepts(body) == [A.hex, B.hex]


def test_a_key_of_digits_only_stays_a_string() -> None:
    # 1 in 3 million random keys has no letters; unquoted, YAML reads it as a number.
    digits = "0" * 31 + "7"
    assert server_accepts(serialize_users([digits])) == [digits]


def test_empty_list_is_an_empty_users_field() -> None:
    assert serialize_users([]) == b"users: []\n"
    assert server_accepts(serialize_users([])) == []


def test_key_has_no_dashes_and_fits_the_server_rule() -> None:
    key = key_for(UUID("12345678-1234-5678-1234-567812345678"))
    assert key == "12345678123456781234567812345678"
    assert SERVER_ID.fullmatch(key)


async def test_file_exporter_writes_and_replaces(tmp_path: Path) -> None:
    target = tmp_path / "out" / "users.sls"
    exporter = FileUserExporter(target)

    await exporter.export(b"first")
    await exporter.export(b"second")

    assert target.read_bytes() == b"second"
    assert sorted(p.name for p in target.parent.iterdir()) == ["users.sls"]


async def test_file_exporter_keeps_old_file_on_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "users.sls"
    exporter = FileUserExporter(target)
    await exporter.export(b"old")

    def broken_replace(src: str, dst: str) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", broken_replace)
    with pytest.raises(OSError):
        await exporter.export(b"new")

    assert target.read_bytes() == b"old"
    assert [p.name for p in tmp_path.iterdir()] == ["users.sls"]
