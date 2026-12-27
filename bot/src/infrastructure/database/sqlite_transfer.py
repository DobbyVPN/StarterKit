"""Offline copy of a stopped StarterKit sales database. Never change the source."""

import argparse
import asyncio
import json
import os
import sqlite3
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Iterator
from uuid import UUID

import asyncpg  # type: ignore[import-untyped]
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.config.database import DatabaseConfig
from src.core.seller import require_sales

from .models import Subscription, User
from .models.portable import encode_version
from .sqlite_runtime import sales_engine
from .sqlite_schema import create_sales_file


@contextmanager
def staging(destination: Path) -> Iterator[Path]:
    if not destination.is_absolute() or any(
        Path(str(destination) + suffix).exists() for suffix in ("", "-wal", "-shm", "-journal")
    ):
        raise ValueError("An unused absolute destination is required")
    with TemporaryDirectory(dir=destination.parent) as tmp:
        path = Path(tmp) / "stage.db"
        yield path
        with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True)) as db:
            if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise ValueError("Database integrity check failed")
            if db.execute("PRAGMA foreign_key_check").fetchone():
                raise ValueError("Invalid reference")
            if db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]:
                raise ValueError("Could not checkpoint database")
        # Hard linking publishes only the complete file and cannot overwrite a target.
        os.link(path, destination)


def backup(source: Path, destination: Path) -> None:
    with staging(destination) as path:
        path.touch(mode=0o600, exist_ok=False)
        with (
            closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as db,
            closing(sqlite3.connect(path)) as target,
        ):
            db.backup(target, pages=256)


def convert(name: str, value: Any) -> Any:
    if isinstance(value, UUID):
        return value.hex
    if isinstance(value, datetime):
        if value.utcoffset() is None:
            raise ValueError("Expected timezone-aware timestamp")
        return value.astimezone(UTC).replace(tzinfo=None).isoformat(" ", timespec="microseconds")
    if isinstance(value, Decimal):
        if not value.is_finite() or Decimal(str(float(value))) != value:
            raise ValueError("Cannot preserve price")
        return float(value)
    if isinstance(value, list):
        return encode_version(value) if name == "version" else json.dumps(value, default=str)
    return value


async def copy_table(source: Any, target: sqlite3.Connection, table: str) -> int:
    # All identifiers come from the newly created local schema.
    info = target.execute(f'PRAGMA table_info("{table}")').fetchall()
    cols = [r[1] for r in info]
    pk = [i for i, r in enumerate(info) if r[5]]
    fields = ",".join(f'"{c}"' for c in cols)
    marks = ",".join("?" for _ in cols)
    predicate = " AND ".join(f'"{cols[i]}"=?' for i in pk)
    actual = await source.fetch(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_schema='public' AND table_name=$1",
        table,
    )
    if {r[0] for r in actual} != set(cols):
        raise ValueError(f"Unexpected columns in {table}")
    count = 0
    async for row in source.cursor(f'SELECT * FROM public."{table}"'):
        values = tuple(convert(c, row[c]) for c in cols)
        target.execute(f'INSERT INTO "{table}" ({fields}) VALUES ({marks})', values)
        stored = target.execute(
            f'SELECT {fields} FROM "{table}" WHERE {predicate}', tuple(values[i] for i in pk)
        ).fetchone()
        if stored != values:
            raise ValueError(f"Round trip failed for {table}")
        count += 1
    if target.execute(f'SELECT count(*) FROM "{table}"').fetchone()[0] != count:
        raise ValueError(f"Row count mismatch in {table}")
    if "id" in cols:
        # Keep the PostgreSQL high-water mark, even for an emptied table.
        seq = await source.fetchval(
            f'SELECT CASE WHEN is_called THEN last_value ELSE 0 END FROM public."{table}_id_seq"'
        )
        maximum = target.execute(f'SELECT coalesce(max(id),0) FROM "{table}"').fetchone()[0]
        target.execute("DELETE FROM sqlite_sequence WHERE name=?", (table,))
        target.execute(
            "INSERT INTO sqlite_sequence(name,seq) VALUES (?,?)", (table, max(seq, maximum))
        )
    return count


async def verify_access(source: Any, path: Path) -> None:
    """Compare every account and its current grant through the actual SQLite ORM."""
    rows = await source.fetch("""
        SELECT u.id, u.telegram_id, u.is_blocked, u.current_subscription_id,
               s.user_id, s.user_remna_id, s.expire_at, s.status::text, s.url, s.is_trial
        FROM public.users u LEFT JOIN public.subscriptions s ON s.id=u.current_subscription_id
        ORDER BY u.id
    """)
    query = (
        select(
            User.id,
            User.telegram_id,
            User.is_blocked,
            User.current_subscription_id,
            Subscription.user_id,
            Subscription.user_remna_id,
            Subscription.expire_at,
            Subscription.status,
            Subscription.url,
            Subscription.is_trial,
        )
        .outerjoin(Subscription, Subscription.id == User.current_subscription_id)
        .order_by(User.id)
    )
    engine = sales_engine(path)
    try:
        async with AsyncSession(engine) as session:
            actual = (await session.execute(query)).all()
            if len(rows) != len(actual):
                raise ValueError("Account count mismatch")
            for before, after in zip(rows, actual, strict=True):
                if tuple(before) != tuple(after):
                    raise ValueError("Account or current subscription changed during import")
                if after.current_subscription_id is not None and after.user_id != after.id:
                    raise ValueError("Invalid subscription owner")
    finally:
        await engine.dispose()


async def transfer(source: Any, destination: Path) -> dict[str, int]:
    require_sales()
    counts = {}
    async with source.transaction(isolation="repeatable_read", readonly=True):
        if await source.fetchval("SELECT version_num FROM public.alembic_version") != "0046":
            raise ValueError("Expected StarterKit PostgreSQL revision 0046")
        if await source.fetchval("""SELECT EXISTS (SELECT FROM public.manual_access)
            OR EXISTS (SELECT FROM public.users WHERE auth_type='manual')"""):
            raise ValueError("Manual accounts require separate migration")
        with staging(destination) as path:
            create_sales_file(path)
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("PRAGMA foreign_keys=ON")
                db.execute("BEGIN IMMEDIATE")
                db.execute("PRAGMA defer_foreign_keys=ON")
                tables = {
                    r[0]
                    for r in db.execute(
                        "SELECT name FROM sqlite_master WHERE type='table' "
                        "AND name!='sqlite_sequence'"
                    )
                }
                actual = {
                    r[0]
                    for r in await source.fetch(
                        "SELECT tablename FROM pg_tables WHERE schemaname='public'"
                    )
                }
                if actual != tables | {"alembic_version", "manual_access"}:
                    raise ValueError("Unexpected PostgreSQL table set")
                # Load the original milestones verbatim, including converted trials.
                triggers = db.execute(
                    "SELECT name,sql FROM sqlite_master WHERE type='trigger'"
                ).fetchall()
                for name, _ in triggers:
                    db.execute(f'DROP TRIGGER "{name}"')
                for table in sorted(tables):
                    counts[table] = await copy_table(source, db, table)
                for _, sql in triggers:
                    db.execute(sql)
            await verify_access(source, path)
    return counts


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    config = DatabaseConfig()
    if config.sqlite_path or not config.password:
        raise ValueError("Expected PostgreSQL source settings")
    source = await asyncpg.connect(
        host=config.host,
        port=config.port,
        user=config.user,
        database=config.name,
        password=config.password.get_secret_value(),
    )
    try:
        counts = await transfer(source, args.destination)
        print(f"Verified {sum(counts.values())} rows across {len(counts)} tables")  # noqa: T201
    finally:
        await source.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Exception as exc:
        raise SystemExit(
            f"Transfer stopped ({type(exc).__name__}). Check source and destination."
        ) from None
