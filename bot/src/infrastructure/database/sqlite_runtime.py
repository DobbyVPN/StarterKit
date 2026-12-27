"""Async SQLite connections for a local, explicitly prepared sales file."""

import hashlib
import json
from pathlib import Path
from typing import Any
from urllib.parse import quote

from sqlalchemy import event
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from src.infrastructure.database.models import BaseSql


def sqlite_url(path: Path) -> str:
    if not path.is_absolute():
        raise ValueError("DATABASE_SQLITE_PATH must be absolute")
    return "sqlite+aiosqlite:///file:" + quote(str(path), safe="/") + "?mode=rw&uri=true"


def sales_engine(path: Path) -> AsyncEngine:
    engine = create_async_engine(
        sqlite_url(path),
        hide_parameters=True,
        pool_size=4,
        max_overflow=0,
        connect_args={"timeout": 10},
    )

    @event.listens_for(engine.sync_engine, "connect")
    def configure(db: Any, record: Any) -> None:
        db.create_function(
            "object_merge", 2, lambda old, new: json.dumps({**json.loads(old), **json.loads(new)})
        )
        db.create_function(
            "login_digest",
            1,
            lambda value: hashlib.sha256(value.replace("-", "").encode()).hexdigest(),
        )
        db.create_function(
            "least", 2, lambda a, b: min(a, b) if a is not None and b is not None else (a or b)
        )
        cursor = db.cursor()
        try:
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA synchronous=FULL")
            cursor.execute("PRAGMA journal_mode")
            if cursor.fetchone() != ("wal",):
                raise ValueError("Expected SQLite WAL")
            cursor.execute("PRAGMA user_version")
            if cursor.fetchone() != (1,):
                raise ValueError("Unsupported SQLite schema")
            cursor.execute("SELECT name FROM sqlite_master WHERE type='table'")
            expected = set(BaseSql.metadata.tables) | {
                "customer_milestones",
                "release_channels",
                "release_recipients",
                "key_delays",
                "sqlite_sequence",
            }
            tables = {r[0] for r in cursor.fetchall()}
            if "manual_access" in tables:
                raise ValueError("Manual access database requires the manual branch")
            if not expected.issubset(tables):
                raise ValueError("Incomplete SQLite schema")
            cursor.execute("SELECT awaiting_access_at FROM transactions LIMIT 0")
        finally:
            cursor.close()

    @event.listens_for(engine.sync_engine, "before_cursor_execute")
    def reserve_writer(
        conn: Connection, cursor: Any, sql: str, params: Any, context: Any, many: bool
    ) -> None:
        # sqlite3 begins on DML, not SELECT or SAVEPOINT. A no-op write reserves
        # the writer before a locking read and gives nested savepoints an outer
        # transaction. Plain reads remain independent of other connections.
        if context.execution_options.get("reserve_writer") or sql.startswith("SAVEPOINT "):
            cursor.execute("UPDATE users SET id=id WHERE 0")

    return engine
