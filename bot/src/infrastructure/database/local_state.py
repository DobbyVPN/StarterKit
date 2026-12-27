"""Small transactional state store for the single-process SQLite deployment."""

import asyncio
import builtins
import sqlite3
import time
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager, closing, contextmanager
from datetime import timedelta
from pathlib import Path
from typing import Any, TypeVar
from uuid import uuid4

from redis.exceptions import LockError, LockNotOwnedError

T = TypeVar("T")
DB = sqlite3.Connection
SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE state (key TEXT PRIMARY KEY, value TEXT, expires REAL);
CREATE INDEX expiration ON state(expires) WHERE expires IS NOT NULL;
CREATE TABLE members (
    key TEXT REFERENCES state(key) ON DELETE CASCADE,
    member TEXT, value TEXT, score REAL, PRIMARY KEY(key,member)
);
CREATE INDEX scores ON members(key,score,member);
CREATE TABLE jobs (id INTEGER PRIMARY KEY AUTOINCREMENT, payload BLOB NOT NULL,
    due REAL NOT NULL, running INTEGER DEFAULT 0, periodic TEXT UNIQUE);
CREATE INDEX due_jobs ON jobs(running,due);
CREATE TABLE minutes (name TEXT PRIMARY KEY, minute INTEGER NOT NULL);
PRAGMA user_version=1;
"""


def state_path(sales: Path) -> Path:
    return sales.with_name(sales.name + ".state")


def initialize(path: Path) -> None:
    path.touch(mode=0o600, exist_ok=False)
    with closing(sqlite3.connect(path)) as db:
        db.executescript(SCHEMA)


def text(value: Any) -> str:
    return value.decode() if isinstance(value, bytes) else str(value)


def deadline(ttl: int | timedelta | None) -> float | None:
    if ttl is None:
        return None
    return time.time() + (ttl.total_seconds() if isinstance(ttl, timedelta) else ttl)


class LocalState:
    def __init__(self, sales: Path) -> None:
        self.path = state_path(sales)

    @contextmanager
    def connect(self) -> Iterator[DB]:
        if self.path.is_symlink() or self.path.stat().st_mode & 0o077:
            raise ValueError("Private SQLite state file required")
        with closing(sqlite3.connect(self.path.as_uri() + "?mode=rw", uri=True)) as db:
            if db.execute("PRAGMA user_version").fetchone() != (1,):
                raise ValueError("Unexpected local state schema")
            if db.execute("PRAGMA journal_mode").fetchone() != ("wal",):
                raise ValueError("SQLite state requires WAL")
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA synchronous=FULL")
            yield db

    def transact(self, action: Callable[[DB], T]) -> T:
        with self.connect() as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM state WHERE expires<=?", (time.time(),))
            return action(db)

    async def run(self, action: Callable[[DB], T]) -> T:
        return await asyncio.to_thread(self.transact, action)

    async def aclose(self, **kwargs: Any) -> None:
        pass

    async def ping(self) -> bool:
        return await self.run(lambda db: bool(db.execute("SELECT 1 FROM jobs LIMIT 0").description))

    @staticmethod
    def read(db: DB, key: str) -> str | None:
        row = db.execute(
            "SELECT value FROM state WHERE key=? AND (expires IS NULL OR expires>?)",
            (key, time.time()),
        ).fetchone()
        return row[0] if row else None

    async def get(self, name: str) -> str | None:
        return await self.run(lambda db: self.read(db, name))

    async def mget(self, keys: list[str]) -> list[str | None]:
        return await self.run(lambda db: [self.read(db, k) for k in keys])

    async def getdel(self, name: str) -> str | None:
        def take(db: DB) -> str | None:
            row = db.execute("DELETE FROM state WHERE key=? RETURNING value", (name,)).fetchone()
            return row[0] if row else None

        return await self.run(take)

    async def exists(self, name: str) -> int:
        return await self.run(
            lambda db: int(bool(db.execute("SELECT 1 FROM state WHERE key=?", (name,)).fetchone()))
        )

    async def scan_iter(self, match: str) -> AsyncIterator[str]:
        rows = await self.run(
            lambda db: db.execute("SELECT key FROM state WHERE key GLOB ?", (match,)).fetchall()
        )
        for row in rows:
            yield row[0]

    async def incr(self, name: str) -> int:
        def add(db: DB) -> int:
            value = int(self.read(db, name) or 0) + 1
            db.execute(
                "INSERT INTO state(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET "
                "value=excluded.value",
                (name, str(value)),
            )
            return value

        return await self.run(add)

    async def set(
        self, name: str, value: Any, ex: int | timedelta | None = None, nx: bool = False
    ) -> bool:
        return bool((await self.pipeline().set(name, value, ex, nx).execute())[0])

    async def setex(self, name: str, time: int | timedelta, value: Any) -> bool:
        return await self.set(name, value, time)

    async def expire(self, name: str, time: int | timedelta) -> bool:
        return bool((await self.pipeline().expire(name, time).execute())[0])

    async def delete(self, *names: str) -> int:
        return sum(await self.pipeline().delete(*names).execute())

    async def sadd(self, name: str, *values: str) -> int:
        return sum((await self.pipeline().sadd(name, *values).execute())[1:])

    async def srem(self, name: str, value: str) -> int:
        return await self.run(
            lambda db: db.execute(
                "DELETE FROM members WHERE key=? AND member=?", (name, value)
            ).rowcount
        )

    async def sismember(self, name: str, value: str) -> bool:
        return await self.run(
            lambda db: bool(
                db.execute(
                    "SELECT 1 FROM members WHERE key=? AND member=?", (name, value)
                ).fetchone()
            )
        )

    async def smembers(self, name: str) -> builtins.set[str]:
        return await self.run(
            lambda db: {r[0] for r in db.execute("SELECT member FROM members WHERE key=?", (name,))}
        )

    async def hgetall(self, name: str) -> dict[str, str]:
        return await self.run(
            lambda db: dict(db.execute("SELECT member,value FROM members WHERE key=?", (name,)))
        )

    async def zadd(self, name: str, mapping: dict[str, float]) -> None:
        await self.pipeline().zadd(name, mapping).execute()

    async def zremrangebyrank(self, name: str, start: int, end: int) -> None:
        if start != 0 or end >= 0:
            raise ValueError("Expected a trailing activity window")
        await self.run(
            lambda db: db.execute(
                "DELETE FROM members WHERE key=? AND member IN (SELECT member FROM members "
                "WHERE key=? ORDER BY score DESC,member DESC LIMIT -1 OFFSET ?)",
                (name, name, -end - 1),
            ).rowcount
        )

    async def zrevrange(self, name: str, start: int, end: int) -> list[str]:
        return await self.run(
            lambda db: [
                r[0]
                for r in db.execute(
                    "SELECT member FROM members WHERE key=? ORDER BY score DESC,member DESC "
                    "LIMIT ? OFFSET ?",
                    (name, end - start + 1, start),
                )
            ]
        )

    async def zrangebyscore(self, name: str, lower: str, upper: float) -> list[str]:
        if not lower.startswith("("):
            raise ValueError("Expected an exclusive lower bound")
        return await self.run(
            lambda db: [
                r[0]
                for r in db.execute(
                    "SELECT member FROM members WHERE key=? AND score>? AND score<=? ORDER BY "
                    "score,member",
                    (name, float(lower[1:]), upper),
                )
            ]
        )

    async def zcount(self, name: str, lower: str, upper: float) -> int:
        if not lower.startswith("("):
            raise ValueError("Expected an exclusive lower bound")
        return await self.run(
            lambda db: int(
                db.execute(
                    "SELECT count(*) FROM members WHERE key=? AND score>? AND score<=?",
                    (name, float(lower[1:]), upper),
                ).fetchone()[0]
            )
        )

    @asynccontextmanager
    async def lock(self, name: str, timeout: int, blocking_timeout: int) -> AsyncIterator[None]:
        token = uuid4().hex
        until = time.monotonic() + blocking_timeout
        while not await self.set(name, token, ex=timeout, nx=True):
            if time.monotonic() >= until:
                raise LockError("Local lock busy")  # type: ignore[no-untyped-call]
            await asyncio.sleep(0.1)
        try:
            yield
        finally:
            if not await self.run(
                lambda db: db.execute(
                    "DELETE FROM state WHERE key=? AND value=?", (name, token)
                ).rowcount
            ):
                raise LockNotOwnedError("Local lock expired")  # type: ignore[no-untyped-call]

    def pipeline(self, transaction: bool = True) -> "Batch":
        return Batch(self)


class Batch:
    """Collect writes for a single transaction, including replacement of entire sets."""

    def __init__(self, store: LocalState) -> None:
        self.store = store
        self.commands: list[tuple[str, tuple[Any, ...]]] = []

    async def __aenter__(self) -> "Batch":
        return self

    async def __aexit__(self, *args: Any) -> None:
        self.commands.clear()

    def add(self, sql: str, *args: Any) -> "Batch":
        self.commands.append((sql, args))
        return self

    def set(
        self, name: str, value: Any, ex: int | timedelta | None = None, nx: bool = False
    ) -> "Batch":
        sql = "INSERT OR IGNORE" if nx else "INSERT OR REPLACE"
        return self.add(sql + " INTO state VALUES(?,?,?)", name, text(value), deadline(ex))

    def expire(self, name: str, ttl: int | timedelta) -> "Batch":
        return self.add("UPDATE state SET expires=? WHERE key=?", deadline(ttl), name)

    def delete(self, *names: str) -> "Batch":
        for name in names:
            self.add("DELETE FROM state WHERE key=?", name)
        return self

    def ensure(self, name: str) -> None:
        self.add("INSERT OR IGNORE INTO state(key) VALUES(?)", name)

    def sadd(self, name: str, *values: str) -> "Batch":
        self.ensure(name)
        for v in values:
            self.add("INSERT OR IGNORE INTO members(key,member) VALUES(?,?)", name, text(v))
        return self

    def hset(self, name: str, mapping: dict[str, str]) -> "Batch":
        self.ensure(name)
        for k, v in mapping.items():
            self.add(
                "INSERT OR REPLACE INTO members(key,member,value) VALUES(?,?,?)",
                name,
                text(k),
                text(v),
            )
        return self

    def zadd(self, name: str, mapping: dict[str, float]) -> "Batch":
        self.ensure(name)
        for k, v in mapping.items():
            self.add(
                "INSERT OR REPLACE INTO members(key,member,score) VALUES(?,?,?)", name, text(k), v
            )
        return self

    def zremrangebyscore(self, name: str, lower: str, upper: float) -> "Batch":
        return self.add(
            "DELETE FROM members WHERE key=? AND score BETWEEN ? AND ?", name, float(lower), upper
        )

    async def execute(self) -> list[int]:
        commands, self.commands = self.commands, []
        return await self.store.run(
            lambda db: [db.execute(sql, args).rowcount for sql, args in commands]
        )
