import json
import os
import re
from pathlib import Path
from uuid import UUID

import pytest

from src.infrastructure.dobby.exporter import (
    FileUserExporter,
    key_for,
    serialize_users,
)

A = UUID("00000000-0000-0000-0000-00000000000a")
B = UUID("00000000-0000-0000-0000-00000000000b")


def test_serialize_is_the_agreed_json_sorted_without_dates() -> None:
    data = json.loads(serialize_users([B.hex, A.hex], generation=1764633600))
    assert data == {"schema": 1, "generation": 1764633600, "users": [A.hex, B.hex]}


def test_key_has_no_dashes_and_fits_the_server_rule() -> None:
    key = key_for(UUID("12345678-1234-5678-1234-567812345678"))
    assert key == "12345678123456781234567812345678"
    assert re.fullmatch(r"[A-Za-z0-9_-]{16,64}", key)


async def test_file_exporter_writes_and_replaces(tmp_path: Path) -> None:
    target = tmp_path / "out" / "users.json"
    exporter = FileUserExporter(target)

    await exporter.export(b"first")
    await exporter.export(b"second")

    assert target.read_bytes() == b"second"
    assert sorted(p.name for p in target.parent.iterdir()) == ["users.json"]


async def test_file_exporter_keeps_old_file_on_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "users.json"
    exporter = FileUserExporter(target)
    await exporter.export(b"old")

    def broken_replace(src: str, dst: str) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", broken_replace)
    with pytest.raises(OSError):
        await exporter.export(b"new")

    assert target.read_bytes() == b"old"
    assert [p.name for p in tmp_path.iterdir()] == ["users.json"]
