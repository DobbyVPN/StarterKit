"""Use an independent temporary SQLite database for every sales integration test."""

import os
from pathlib import Path

import pytest
from dishka import Provider

from src.infrastructure.database.local_state import initialize, state_path
from src.infrastructure.database.sqlite_schema import create_sales_file

DATABASES = [
    "sqlite",
    pytest.param(
        "postgres",
        marks=pytest.mark.skipif(os.getenv("DOBBY_DB_TESTS") != "1", reason="needs Postgres"),
    ),
]


def storage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, backend: str) -> Provider:
    if backend == "postgres":
        monkeypatch.delenv("DATABASE_SQLITE_PATH", raising=False)
        return Provider()

    path = tmp_path / "sales.sqlite"
    create_sales_file(path)
    monkeypatch.setenv("DATABASE_SQLITE_PATH", str(path))

    initialize(state_path(path))
    return Provider()
