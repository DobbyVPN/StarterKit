"""One-way import from a dedicated, quiescent Valkey/Redis copy. Never consume a stream."""

import argparse
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from typing import Any

from redis import Redis

from src.core.runtime import RedisConfig
from src.core.seller import require_manual

from .local_state import DB, initialize, state_path
from .sqlite_transfer import staging

MINUTES = "taskiq:periodic:minutes"
LOCKS = {"dobby:export:lock", "dobby:links:lock", "starterkit:ops:lock"}


def drained(source: Any) -> None:
    if source.exists("taskiq"):
        groups = source.xinfo_groups("taskiq")
        if (
            len(groups) != 1
            or groups[0]["name"] != "taskiq"
            or groups[0]["pending"] != 0
            or groups[0].get("lag") != 0
        ):
            raise ValueError("Require a drained Taskiq stream with known lag")
    if source.exists(*LOCKS):
        raise ValueError("Source locks still active")


def copy_state(source: Any, db: DB) -> None:
    drained(source)
    for name in source.scan_iter():
        if (
            name == "taskiq"
            or name.startswith("cache:")
            or name in {"starterkit:worker:tick", "dobby:links:fast-chain"}
        ):
            continue
        if name == MINUTES:
            db.executemany(
                "INSERT OR REPLACE INTO minutes VALUES(?,?)", source.hgetall(name).items()
            )
            continue
        now = time.time()
        ttl = source.pttl(name)
        kind = source.type(name)
        if ttl == -2 or kind == "none":
            continue
        expires = now + ttl / 1000 if ttl >= 0 else None
        value = source.get(name) if kind == "string" else None
        db.execute("INSERT OR REPLACE INTO state VALUES(?,?,?)", (name, value, expires))
        if kind == "set":
            db.executemany(
                "INSERT INTO members(key,member) VALUES(?,?)",
                ((name, m) for m in source.smembers(name)),
            )
        elif kind == "hash":
            db.executemany(
                "INSERT INTO members(key,member,value) VALUES(?,?,?)",
                ((name, m, v) for m, v in source.hgetall(name).items()),
            )
        elif kind == "zset":
            db.executemany(
                "INSERT INTO members(key,member,score) VALUES(?,?,?)",
                ((name, m, v) for m, v in source.zrange(name, 0, -1, withscores=True)),
            )
        elif kind != "string":
            raise ValueError("Unexpected source type")
    drained(source)


def transfer_state(source: Any, sales: Path) -> None:
    with closing(sqlite3.connect(sales.as_uri() + "?mode=ro", uri=True)) as db:
        if db.execute("SELECT 1 FROM subscriptions LIMIT 1").fetchone() and not source.get(
            "dobby:export:last"
        ):
            raise ValueError("Missing prior export for existing subscriptions")
    with staging(state_path(sales)) as path:
        initialize(path)
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("PRAGMA foreign_keys=ON")
            copy_state(source, db)


def main() -> None:
    require_manual()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sales", type=Path)
    args = parser.parse_args()
    with Redis.from_url(RedisConfig().dsn, decode_responses=True, socket_timeout=5) as source:
        transfer_state(source, args.sales)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        raise SystemExit(
            f"State import stopped ({type(exc).__name__}). Verify source, queue and destination."
        ) from None
