import asyncio

from dishka.integrations.taskiq import FromDishka, inject
from redis.asyncio import Redis

from src.infrastructure.dobby.export_job import UserExportJob
from src.infrastructure.dobby.live_links import LinkWatcher
from src.infrastructure.dobby.signals import signal
from src.infrastructure.taskiq.broker import broker
from src.infrastructure.taskiq.schedules import PERIODIC

# Right after a key list goes out: probe new links every 2 seconds, so a user who just paid
# gets the key as soon as the server makes it work. Stops when none is pending, or after a
# minute (FAST_ROUNDS), when the owner is told; the per-minute pass takes over then.
FAST_DELAY_SECONDS = 2
FAST_ROUNDS = 30
CHAIN_KEY = "dobby:links:fast-chain"


async def start_fast_watch(redis: Redis) -> None:
    """One fast chain at a time: a new export while one runs needs no second chain."""
    if await redis.set(CHAIN_KEY, "1", nx=True, ex=FAST_DELAY_SECONDS * FAST_ROUNDS + 30):
        await watch_new_links_task.kiq(1)  # type: ignore[call-overload]


@broker.task(retry_on_error=False)
@inject(patch_module=True)
async def watch_new_links_task(
    round_number: int,
    job: FromDishka[UserExportJob],
    watcher: FromDishka[LinkWatcher],
    redis: FromDishka[Redis],
) -> None:
    await asyncio.sleep(FAST_DELAY_SECONDS)
    result = await watcher.run(await job.load_users())
    if result.pending and round_number < FAST_ROUNDS:
        await watch_new_links_task.kiq(round_number + 1)  # type: ignore[call-overload]
    else:
        await redis.delete(CHAIN_KEY)


# Every minute: links that were slow to open, links no longer active, and the owner alert.
@broker.task(**PERIODIC["dobby_links:watch_links_task"])
@inject(patch_module=True)
async def watch_links_task(
    job: FromDishka[UserExportJob], watcher: FromDishka[LinkWatcher], redis: FromDishka[Redis]
) -> None:
    result = await watcher.run(await job.load_users())
    await signal(redis, "links")
    await signal(redis, "delay_error" if result.delay_errors else "delay_ok")
