"""Validate the scheduler contract without executing a job or contacting Telegram."""

import os
import subprocess
import sys
from pathlib import Path

import aiogram.types as types
import pytest
from pydantic import BaseModel


@pytest.mark.parametrize("receipts", ["off", "self-employed-b2c-yookassa"])
@pytest.mark.parametrize("monitor", ["0", "1"])
def test_periodic_wire_contract(receipts: str, monitor: str) -> None:
    script = """
import asyncio
import importlib
import os
import sys
from pathlib import Path
from unittest.mock import AsyncMock

from src.infrastructure.taskiq.scheduler import scheduler

async def main():
    instance = scheduler()
    source = instance.sources[0]
    await source.startup()
    jobs = await source.get_schedules()
    assert 'aiogram' not in sys.modules and 'sqlalchemy' not in sys.modules
    from src.infrastructure.taskiq.broker import broker
    from taskiq.schedule_sources import LabelScheduleSource
    from src.npd.ledger import enabled
    for path in Path('src/infrastructure/taskiq/tasks').glob('*.py'):
        importlib.import_module('.'.join(path.with_suffix('').parts))
    full = LabelScheduleSource(broker)
    await full.startup()
    def signature(job):
        return job.cron, job.labels, job.args, job.kwargs, job.interval, job.time
    expected = {j.task_name: signature(j) for j in await full.get_schedules()}
    count = 11 + int(enabled()) + int(os.environ["DOBBY_MONITOR_ENABLED"])
    assert len(jobs) == len(expected) == count
    assert {j.task_name: signature(j) for j in jobs} == expected
    instance.broker.kick = AsyncMock()
    for job in jobs:
        await instance.on_ready(source, job)
        wire = instance.broker.kick.await_args.args[0]
        message = broker.formatter.loads(wire.message)
        assert broker.find_task(message.task_name) is not None
        assert message.task_name == job.task_name
        assert message.labels['schedule_id'] == job.schedule_id
        assert message.args == [] and message.kwargs == {}
    assert instance.broker.kick.await_count == len(jobs)

asyncio.run(main())
"""
    subprocess.run(
        [sys.executable, "-c", script],
        cwd=Path(__file__).resolve().parents[2],
        env={
            **os.environ,
            "STARTERKIT_RECEIPTS": receipts,
            "DOBBY_MONITOR_ENABLED": monitor,
            "LOG_TO_FILE": "false",
        },
        check=True,
        timeout=90,
    )


def test_telegram_models_can_resolve_forward_references() -> None:
    for name in types.__all__:
        cls = getattr(types, name)
        if isinstance(cls, type) and issubclass(cls, BaseModel):
            cls.model_rebuild()
            assert cls.__pydantic_complete__, name


@pytest.mark.skipif(os.getenv("DOBBY_DB_TESTS") != "1", reason="needs test Valkey")
@pytest.mark.asyncio
async def test_periodic_stream(monkeypatch, tmp_path) -> None:
    from uuid import uuid4  # noqa: PLC0415

    from redis.asyncio import Redis  # noqa: PLC0415

    from src.core import logger  # noqa: PLC0415
    from src.core.runtime import RedisConfig  # noqa: PLC0415
    from src.infrastructure.taskiq.broker import broker  # noqa: PLC0415
    from src.infrastructure.taskiq.scheduler import scheduler  # noqa: PLC0415

    monkeypatch.setattr(logger, "LOG_DIR", tmp_path)
    monkeypatch.setenv("STARTERKIT_RECEIPTS", "self-employed-b2c-yookassa")
    # GitHub publishes its disposable Valkey on the runner. Compose uses service DNS.
    expected_host = "localhost" if os.getenv("GITHUB_ACTIONS") == "true" else "test-redis"
    assert RedisConfig().host == expected_host
    instance = scheduler()
    instance.broker.queue_name = stream = f"test-periodic-{uuid4().hex}"
    source = instance.sources[0]
    jobs = await source.get_schedules()
    async with Redis.from_url(RedisConfig().dsn) as client:
        try:
            for job in jobs:
                await instance.on_ready(source, job)
            rows = await client.xrange(stream)
            assert len(rows) == len(jobs) == 12
            for (_, row), job in zip(rows, jobs, strict=True):
                msg = broker.formatter.loads(row[b"data"])
                assert msg.task_name == job.task_name
                assert msg.labels["schedule_id"] == job.schedule_id
        finally:
            await client.delete(stream, f"{stream}:periodic:minutes")
            await instance.broker.connection_pool.disconnect()


def test_manual_schedule_filters_sales_only(monkeypatch):
    from src.infrastructure.taskiq.scheduler import PeriodicSource  # noqa: PLC0415

    monkeypatch.setenv("DOBBY_ACCESS_MODE", "manual")
    monkeypatch.setenv("DOBBY_MONITOR_ENABLED", "0")
    monkeypatch.setenv("STARTERKIT_RECEIPTS", "self-employed-b2c-yookassa")
    names = {job.task_name.split(":")[-1] for job in PeriodicSource().jobs}
    assert "send_release_alerts" in names
    assert "check_bot_update" in names and "check_app_update" not in names
    assert {"export_users_task", "watch_links_task", "auto_backup_task"} <= names
    assert not names.intersection(
        {
            "cancel_old_transactions_task",
            "renewal_reminders_task",
            "sweep_pending_payments_task",
            "sync_receipts",
        }
    )


@pytest.mark.skipif(os.getenv("DOBBY_DB_TESTS") != "1", reason="needs test Valkey")
@pytest.mark.asyncio
async def test_two_publishers_and_restart(monkeypatch):
    import asyncio  # noqa: PLC0415
    from uuid import uuid4  # noqa: PLC0415

    from redis.asyncio import Redis  # noqa: PLC0415

    from src.core.runtime import RedisConfig  # noqa: PLC0415
    from src.infrastructure.taskiq import scheduler as module  # noqa: PLC0415

    expected_host = "localhost" if os.getenv("GITHUB_ACTIONS") == "true" else "test-redis"
    assert RedisConfig().host == expected_host
    queue = f"test-compact-{uuid4().hex}"
    markers = f"{queue}:periodic:minutes"
    # Freeze the minute only inside this test's script, including boundary runs.
    script = module._PUBLISH
    now = "math.floor(tonumber(redis.call('TIME')[1]) / 60)"
    assert now in script

    async def publish():
        scheduler = module.build_scheduler()
        scheduler.broker.queue_name = queue
        source = scheduler.sources[0]
        jobs = await source.get_schedules()
        try:
            for job in jobs:
                await scheduler.on_ready(source, job)
        finally:
            await scheduler.broker.connection_pool.disconnect()

    count = len(module.PeriodicSource().jobs)
    async with Redis.from_url(RedisConfig().dsn) as client:
        try:
            monkeypatch.setattr(module, "_PUBLISH", script.replace(now, "100"))
            await asyncio.gather(publish(), publish())
            await publish()
            assert await client.xlen(queue) == count
            monkeypatch.setattr(module, "_PUBLISH", script.replace(now, "101"))
            await publish()
            assert await client.xlen(queue) == 2 * count
            assert await client.hlen(markers) == count
        finally:
            await client.delete(queue, markers)


@pytest.mark.parametrize("mode", ["manual", "sales"])
def test_worker_router_imports(mode: str) -> None:
    script = """
import sys
from src.infrastructure.taskiq.worker import worker
from src.core.seller import manual
from src.infrastructure.taskiq.single import main
worker()
assert ('src.telegram.routers.dashboard' in sys.modules) == (not manual())
assert ('src.telegram.routers.manual' in sys.modules) == manual()
"""
    subprocess.run(
        [sys.executable, "-c", script],
        cwd=Path(__file__).resolve().parents[2],
        env={
            **os.environ,
            "DOBBY_ACCESS_MODE": mode,
            "DOBBY_OWNER_ONLY": "1",
            "STARTERKIT_SCHEDULERS": "0",
            "LOG_TO_FILE": "false",
        },
        check=True,
        timeout=60,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("fail", [False, True])
async def test_clock_only_requests_restart_on_unexpected_exit(monkeypatch, fail):
    import asyncio  # noqa: PLC0415
    import signal  # noqa: PLC0415
    from unittest.mock import AsyncMock, Mock  # noqa: PLC0415

    from taskiq import TaskiqEvents  # noqa: PLC0415

    from src.infrastructure.taskiq import worker as module  # noqa: PLC0415

    handlers = {}
    target = Mock()
    target.on_event.side_effect = lambda event: lambda fn: handlers.setdefault(event, fn)
    clock = AsyncMock()
    clock.sources = []
    loop = Mock()
    started = asyncio.Event()
    restarted = Mock()

    async def run():
        started.set()
        if fail:
            raise RuntimeError("Simulated scheduler failure")
        await asyncio.Event().wait()

    loop.run = run
    monkeypatch.setattr(module, "os", Mock(kill=restarted, getpid=lambda: 123))
    monkeypatch.setattr(module, "build_scheduler", lambda: clock)
    monkeypatch.setattr(module, "SchedulerLoop", lambda _: loop)
    module.enable_clock(target)
    await handlers[TaskiqEvents.WORKER_STARTUP](Mock())
    await asyncio.wait_for(started.wait(), 2)
    await asyncio.sleep(0)
    await handlers[TaskiqEvents.WORKER_SHUTDOWN](Mock())
    if fail:
        restarted.assert_called_once_with(123, signal.SIGTERM)
    else:
        restarted.assert_not_called()
    clock.shutdown.assert_awaited_once()
