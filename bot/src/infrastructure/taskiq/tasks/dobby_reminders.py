from dishka.integrations.taskiq import FromDishka, inject
from redis.asyncio import Redis

from src.core.seller import manual
from src.infrastructure.dobby.reminders import RenewalReminders
from src.infrastructure.dobby.signals import signal
from src.infrastructure.taskiq.broker import broker
from src.infrastructure.taskiq.schedules import PERIODIC


# Every minute, like the user export, so "subscription expired" goes out in the same minute
# the user drops out of the export file.
@broker.task(**PERIODIC["dobby_reminders:renewal_reminders_task"])
@inject(patch_module=True)
async def renewal_reminders_task(
    reminders: FromDishka[RenewalReminders], redis: FromDishka[Redis]
) -> None:
    if not manual():
        await reminders.run()
        await signal(redis, "reminders")
