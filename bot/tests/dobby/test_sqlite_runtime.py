import asyncio
import os
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from src.core.config.database import DatabaseConfig
from src.infrastructure.database.sqlite_check import validate
from src.infrastructure.database.sqlite_runtime import sales_engine
from src.infrastructure.database.sqlite_schema import create_sales_file
from src.infrastructure.database.sqlite_transfer import backup, staging, transfer


async def test_requires_existing_prepared_file(tmp_path):
    missing = tmp_path / "missing.sqlite"
    with pytest.raises(OperationalError):
        await validate(missing)
    assert not missing.exists()
    with pytest.raises(ValueError):
        sales_engine(Path("relative.sqlite"))


async def test_rollback_and_wal_backup(tmp_path):
    path = tmp_path / "sales database.sqlite"
    create_sales_file(path)
    engine = sales_engine(path)
    snapshot = tmp_path / "backup.sqlite"
    try:
        async with engine.connect() as conn:
            assert (await conn.exec_driver_sql("PRAGMA foreign_keys")).scalar_one() == 1
            assert (await conn.exec_driver_sql("PRAGMA synchronous")).scalar_one() == 2
            await conn.commit()
            async with conn.begin():
                async with conn.begin_nested():
                    await conn.execute(
                        text(
                            "INSERT INTO release_channels "
                            "VALUES ('app','',0,CURRENT_TIMESTAMP,'first','[]')"
                        )
                    )
                await conn.rollback()
            assert (
                await conn.exec_driver_sql("SELECT count(*) FROM release_channels")
            ).scalar_one() == 0
            await conn.execute(
                text(
                    "INSERT INTO release_channels "
                    "VALUES ('app','',0,CURRENT_TIMESTAMP,'saved','[]')"
                )
            )
            await conn.commit()
            await conn.execute(text("UPDATE release_channels SET notes='uncommitted'"))
            backup(path, snapshot)
            await conn.rollback()
    finally:
        await engine.dispose()
    await validate(snapshot)
    assert snapshot.stat().st_mode & 0o077 == 0
    with closing(sqlite3.connect(snapshot)) as db:
        assert db.execute("SELECT notes FROM release_channels").fetchone() == ("saved",)
    with pytest.raises(ValueError):
        backup(path, snapshot)


def test_failed_stage_never_publishes(tmp_path):
    destination = tmp_path / "final.sqlite"
    with pytest.raises(RuntimeError), staging(destination) as path:
        create_sales_file(path)
        raise RuntimeError("interrupted")
    assert not destination.exists()


@pytest.mark.skipif(os.getenv("DOBBY_DB_TESTS") != "1", reason="needs test PostgreSQL")
async def test_postgres_snapshot_matches_sqlite(tmp_path, monkeypatch):
    import asyncpg  # noqa: PLC0415

    monkeypatch.delenv("DATABASE_SQLITE_PATH", raising=False)
    monkeypatch.setenv("DOBBY_ACCESS_MODE", "manual")
    config = DatabaseConfig()
    source = await asyncpg.connect(
        host=config.host,
        port=config.port,
        user=config.user,
        database=config.name,
        password=config.password.get_secret_value(),
    )
    dest = tmp_path / "transfer.sqlite"
    try:
        if await source.fetchval("SELECT EXISTS (SELECT FROM public.transactions)"):
            with pytest.raises(ValueError, match="billing history"):
                await transfer(source, dest)
            assert not dest.exists()
            return
        counts = await transfer(source, dest)
        assert len(counts) == 21
        await validate(dest)
        with closing(sqlite3.connect(dest)) as db:
            assert db.execute("PRAGMA foreign_key_check").fetchall() == []
            for name, count in counts.items():
                assert db.execute(f'SELECT count(*) FROM "{name}"').fetchone()[0] == count
            assert db.execute("SELECT count(*) FROM sqlite_sequence").fetchone() == (16,)
        with pytest.raises(ValueError):
            await transfer(source, dest)
    finally:
        await source.close()


async def test_concurrent_bootstrap_without_enabling_checkout(tmp_path, monkeypatch):
    from aiogram_dialog import BgManagerFactory  # noqa: PLC0415
    from dishka import make_async_container  # noqa: PLC0415

    from src.core.config import AppConfig  # noqa: PLC0415
    from src.infrastructure.di.providers import get_taskiq_providers  # noqa: PLC0415
    from src.infrastructure.startup import ensure_defaults  # noqa: PLC0415
    from tests.dobby.database import storage  # noqa: PLC0415

    monkeypatch.setenv("DOBBY_FIRST_PLAN_DAYS", "30")
    monkeypatch.setenv("DOBBY_FIRST_PLAN_RUB", "199")
    monkeypatch.delenv("DOBBY_YOOKASSA_SHOP_ID", raising=False)
    monkeypatch.delenv("DOBBY_YOOKASSA_SECRET_KEY", raising=False)
    cache = storage(tmp_path, monkeypatch, "sqlite")
    config = AppConfig.get()

    async def start():
        container = make_async_container(
            *get_taskiq_providers(),
            cache,
            context={AppConfig: config, BgManagerFactory: object()},
            skip_validation=True,
        )
        try:
            await ensure_defaults(container)
        finally:
            await container.close()

    await asyncio.gather(start(), start())
    await start()
    with closing(sqlite3.connect(config.database.sqlite_path)) as db:
        assert db.execute("SELECT count(*) FROM settings").fetchone() == (1,)
        assert db.execute("SELECT count(*) FROM plans WHERE NOT is_trial").fetchone() == (1,)
        assert db.execute("SELECT count(*) FROM payment_gateways").fetchone()[0] > 0
        assert db.execute(
            "SELECT access->>'storefront',access->>'payments_allowed' FROM settings"
        ).fetchone() == (1, 0)
