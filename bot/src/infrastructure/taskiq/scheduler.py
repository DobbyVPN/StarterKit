"""Publish periodic jobs without loading the handlers or their Telegram dependencies."""

from uuid import uuid4

from taskiq import ScheduledTask, ScheduleSource, TaskiqScheduler
from taskiq_redis import RedisStreamBroker

from src.core.logger import setup_log_sinks
from src.core.runtime import LogConfig, RedisConfig
from src.npd.ledger import enabled

from .schedules import PERIODIC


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
            if name != "npd:sync_receipts" or enabled()
        ]

    async def get_schedules(self) -> list[ScheduledTask]:
        return self.jobs


def scheduler() -> TaskiqScheduler:
    setup_log_sinks(LogConfig())
    broker = RedisStreamBroker(url=RedisConfig().dsn, maxlen=1000)
    return TaskiqScheduler(broker=broker, sources=[PeriodicSource()])
