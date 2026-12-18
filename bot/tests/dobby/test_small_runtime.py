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
    count = 8 + int(enabled()) + int(os.environ["DOBBY_MONITOR_ENABLED"])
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
            assert len(rows) == len(jobs) == 9
            for (_, row), job in zip(rows, jobs, strict=True):
                msg = broker.formatter.loads(row[b"data"])
                assert msg.task_name == job.task_name
                assert msg.labels["schedule_id"] == job.schedule_id
        finally:
            await client.delete(stream)
            await instance.broker.connection_pool.disconnect()
