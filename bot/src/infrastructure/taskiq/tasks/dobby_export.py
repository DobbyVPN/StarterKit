import asyncio

from dishka.integrations.taskiq import FromDishka, inject
from redis.asyncio import Redis

from src.infrastructure.dobby.export_job import UserExportJob
from src.infrastructure.taskiq.broker import broker
from src.infrastructure.taskiq.schedules import PERIODIC
from src.infrastructure.taskiq.tasks.dobby_links import start_fast_watch

# Gives the caller's database transaction time to commit before the export reads it.
AFTER_CHANGE_DELAY_SECONDS = 2


@broker.task()
@inject(patch_module=True)
async def export_users_after_change_task(
    job: FromDishka[UserExportJob], redis: FromDishka[Redis]
) -> None:
    await asyncio.sleep(AFTER_CHANGE_DELAY_SECONDS)
    if await job.run():
        await start_fast_watch(redis)


# Every minute: retries failed exports, catches changes made outside the backend adapter, and
# forces a full export once the last one is older than DOBBY_FORCE_EXPORT_INTERVAL_SECONDS.
@broker.task(**PERIODIC["dobby_export:export_users_task"])
@inject(patch_module=True)
async def export_users_task(job: FromDishka[UserExportJob], redis: FromDishka[Redis]) -> None:
    if await job.run():
        await start_fast_watch(redis)
    await redis.set("starterkit:worker:tick", "1", ex=150)
