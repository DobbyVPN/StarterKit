"""Offline regression checks for the embedded queue, scheduler and state file."""

import asyncio
import os
import sqlite3
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest
from aiogram.fsm.storage.base import StorageKey
from taskiq.kicker import AsyncKicker
from taskiq.receiver import Receiver

from src.core.config import AppConfig
from src.infrastructure.database.local_state import LocalState, initialize, state_path
from src.infrastructure.database.sqlite_schema import create_sales_file
from src.infrastructure.database.state_transfer import transfer_state
from src.infrastructure.taskiq.local import LocalBroker
from src.telegram.dispatcher import get_dispatcher


@pytest.fixture
def store(tmp_path: Path) -> LocalState:
    path = tmp_path / "sales.sqlite"
    initialize(state_path(path))
    return LocalState(path)


async def test_storage_and_once_only(store):
    assert sum(await asyncio.gather(*(store.set("once", "yes", nx=True) for _ in range(40)))) == 1
    await asyncio.gather(*(store.incr("total") for _ in range(40)))
    assert await store.get("total") == "40"
    await store.setex(name="session", time=60, value=b"data")
    assert (await asyncio.gather(*(store.getdel("session") for _ in range(10)))).count("data") == 1
    await store.expire("once", -1)
    assert await store.set("once", "yes", nx=True)
    async with store.pipeline(transaction=True) as batch:
        batch.sadd("keys", "k1", "k2")
        batch.hset("pending", mapping={"user": "1"})
        batch.zadd("times", {"a": 1, "b": 2, "c": 3})
        await batch.execute()
    assert await store.smembers("keys") == {"k1", "k2"}
    assert await store.hgetall("pending") == {"user": "1"}
    assert await store.zcount("times", "(1", 3) == 2
    await store.zremrangebyrank("times", 0, -3)
    assert await store.zrevrange("times", 0, 10) == ["c", "b"]
    with pytest.raises(sqlite3.OperationalError):
        await store.pipeline().delete("keys").add("INVALID").execute()
    assert await store.sismember("keys", "k1")


async def test_fsm_after_restart(tmp_path, store, monkeypatch):
    monkeypatch.setenv("DATABASE_SQLITE_PATH", str(tmp_path / "sales.sqlite"))
    key = StorageKey(bot_id=10, chat_id=20, user_id=30)
    first = get_dispatcher(AppConfig.get()).storage
    await first.set_state(key, "checkout")
    await first.set_data(key, {"plan": "тест"})
    await first.close()
    second = get_dispatcher(AppConfig.get()).storage
    assert await second.get_state(key) == "checkout"
    assert await second.get_data(key) == {"plan": "тест"}
    await second.close()


async def test_restart_minute_and_queue(store):
    first = LocalBroker(store)
    with (
        first.ownership(),
        pytest.raises(RuntimeError, match="Another bot"),
        LocalBroker(store).ownership(),
    ):
        pytest.fail("Second owner admitted")
    task_name = "test:process"
    trigger = AsyncKicker(task_name, first, {"local_minute": 100})
    await asyncio.gather(*(trigger.kiq(10) for _ in range(6)))
    assert await store.run(first.claim)
    assert await store.run(first.claim) is None
    again = LocalBroker(store)
    seen = []

    @again.task(task_name=task_name)
    async def process(number: int) -> None:
        seen.append(number)

    await store.run(again.recover)
    await again.execute(Receiver(again), *await store.run(again.claim))
    await trigger.kiq(10)
    assert await store.run(again.claim) is None
    assert seen == [10]
    await AsyncKicker(task_name, again, {"delay": 60}).kiq(11)
    assert await store.run(again.claim) is None
    await AsyncKicker("test:send_broadcast_task", again, {}).kiq()
    assert await store.run(again.claim)
    await store.run(again.recover)
    assert await store.run(again.claim) is None
    with store.connect() as db:
        assert db.execute("SELECT count(*) FROM jobs WHERE running=2").fetchone() == (1,)


async def test_local_consumer_drains(store):
    queue = LocalBroker(store)
    seen = []

    @queue.task(task_name="test:increment")
    async def increment(value: int) -> None:
        seen.append(value)

    for i in range(30):
        await increment.kiq(i)
    stop = asyncio.Event()
    run = asyncio.create_task(queue.consume(stop))
    try:
        async with asyncio.timeout(10):
            while len(seen) < 30:
                await asyncio.sleep(0.03)
    finally:
        stop.set()
        queue.wake.set()
        await run
    assert sorted(seen) == list(range(30))
    with store.connect() as db:
        assert db.execute("SELECT count(*) FROM jobs").fetchone() == (0,)


async def test_state_import_refuses_busy_queue(tmp_path):
    path = tmp_path / "sales.sqlite"
    create_sales_file(path)
    client = Mock()
    client.exists.side_effect = lambda *keys: keys == ("taskiq",)
    group = {"name": "taskiq", "pending": 0, "lag": 1}
    client.xinfo_groups.return_value = [group]
    with pytest.raises(ValueError, match="drained"):
        transfer_state(client, path)
    assert not state_path(path).exists()
    group["lag"] = 0
    client.scan_iter.return_value = ["dobby:export:held", "taskiq", "taskiq:periodic:minutes"]
    client.hgetall.return_value = {"job": "42"}
    client.type.return_value = "string"
    client.get.return_value = "held"
    client.pttl.return_value = -1
    transfer_state(client, path)
    assert await LocalState(path).get("dobby:export:held") == "held"
    with pytest.raises(ValueError):
        transfer_state(client, path)


async def test_unavailable_state_fails_closed(tmp_path):
    missing = LocalState(tmp_path / "absent")
    with pytest.raises(FileNotFoundError):
        await missing.ping()
    assert not missing.path.exists()


def test_real_embedded_task(tmp_path):
    env = dict(
        os.environ,
        DATABASE_SQLITE_PATH=str(tmp_path / "sales.sqlite"),
        DOBBY_MONITOR_ENABLED="1",
        DOBBY_ACCESS_MODE="manual",
        DOBBY_OWNER_ONLY="1",
        STARTERKIT_RECEIPTS="",
    )
    subprocess.run(
        [sys.executable, "-m", "tests.dobby.embedded_smoke"], env=env, check=True, timeout=40
    )
