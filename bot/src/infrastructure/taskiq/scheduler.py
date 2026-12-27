"""Publish periodic jobs without loading the handlers or their Telegram dependencies."""

import os
from uuid import uuid4

from redis.asyncio import Redis
from taskiq import BrokerMessage, ScheduledTask, ScheduleSource, TaskiqScheduler
from taskiq_redis import RedisStreamBroker

from src.core.logger import setup_log_sinks
from src.core.runtime import LogConfig, RedisConfig
from src.core.seller import manual
from src.npd.ledger import enabled

from .schedules import PERIODIC

# All PERIODIC entries are UTC cron jobs with minute precision. Keep one field per
# task, even across restarts. Never apply this to user actions or Taskiq retries.
_PUBLISH = """
local minute = math.floor(tonumber(redis.call('TIME')[1]) / 60)
local previous = redis.call('HGET', KEYS[2], ARGV[1])
if previous and tonumber(previous) >= minute then return 0 end
redis.call('XADD', KEYS[1], 'MAXLEN', '~', ARGV[2], '*', 'data', ARGV[3])
redis.call('HSET', KEYS[2], ARGV[1], minute)
return 1
"""


class PeriodicBroker(RedisStreamBroker):
    async def kick(self, message: BrokerMessage) -> None:
        queue = self.queue_name
        async with Redis(connection_pool=self.connection_pool) as client:
            # redis-py shares the synchronous and asynchronous eval signature.
            await client.eval(  # type: ignore[misc]
                _PUBLISH,
                2,
                queue,
                f"{queue}:periodic:minutes",
                message.task_name,
                1000,
                message.message,
            )


SALES_ONLY = {
    "app_updates:check_app_update",
    "dobby_payments:sweep_pending_payments_task",
    "dobby_reminders:renewal_reminders_task",
    "payments:cancel_old_transactions_task",
}


class PeriodicSource(ScheduleSource):
    def __init__(self) -> None:
        self.jobs = [
            ScheduledTask(
                task_name=f"src.infrastructure.taskiq.tasks.{name}",
                schedule_id=uuid4().hex,
                cron=spec["schedule"][0]["cron"],
                labels={k: v for k, v in spec.items() if k != "schedule"},
                args=[],
                kwargs={},
            )
            for name, spec in PERIODIC.items()
            if not (manual() and name in SALES_ONLY)
            if name != "npd:sync_receipts" or enabled()
        ]

    async def get_schedules(self) -> list[ScheduledTask]:
        return self.jobs


def build_scheduler() -> TaskiqScheduler:
    if os.getenv("DATABASE_SQLITE_PATH"):
        raise RuntimeError("SQLite schedules run inside the bot")
    broker = PeriodicBroker(url=RedisConfig().dsn, maxlen=1000)
    return TaskiqScheduler(broker=broker, sources=[PeriodicSource()])


def scheduler() -> TaskiqScheduler:
    setup_log_sinks(LogConfig())
    return build_scheduler()
