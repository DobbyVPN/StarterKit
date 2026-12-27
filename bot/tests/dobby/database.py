"""Use an independent temporary SQLite database for every sales integration test."""

import asyncio
import os
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from dishka import Provider, Scope, provide
from redis.asyncio import Redis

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

    class TestCache(Provider):
        @provide(scope=Scope.APP)
        def cache(self) -> Redis:
            seen = set()

            async def mark(key, value, *, nx=False, **options):
                if nx and key in seen:
                    return False
                seen.add(key)
                return True

            return AsyncMock(
                get=AsyncMock(return_value=None),
                set=mark,
                scan_iter=MagicMock(),
                lock=MagicMock(return_value=asyncio.Lock()),
            )

    return TestCache()
