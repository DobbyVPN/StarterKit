import os
import re
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID

import pytest

from src.infrastructure.dobby.exporter import (
    ExportedUser,
    FileUserExporter,
    key_for,
    serialize_users,
)

A = UUID("00000000-0000-0000-0000-00000000000a")
B = UUID("00000000-0000-0000-0000-00000000000b")
NOW = datetime(2026, 11, 19, 12, 0, tzinfo=timezone.utc)


def test_serialize_lists_one_key_per_line_without_dates() -> None:
    users = [ExportedUser(id=B), ExportedUser(id=A)]
    text = serialize_users(users, generated_at=NOW).decode()
    assert text == f"# dobby keys, 2026-11-19T12:00:00Z\n{A.hex}\n{B.hex}\n"


def test_key_has_no_dashes_and_fits_the_server_rule() -> None:
    key = key_for(UUID("12345678-1234-5678-1234-567812345678"))
    assert key == "12345678123456781234567812345678"
    assert re.fullmatch(r"[A-Za-z0-9_-]{16,64}", key)


def test_empty_list_is_still_a_whole_file() -> None:
    assert serialize_users([], generated_at=NOW).decode().startswith("# dobby keys")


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
