import asyncio
import os
import signal
from contextlib import suppress

from dishka import AsyncContainer
from dishka.integrations.aiogram import setup_dishka as setup_aiogram_dishka
from dishka.integrations.taskiq import setup_dishka as setup_taskiq_dishka
from loguru import logger
from taskiq import TaskiqEvents, TaskiqState
from taskiq.cli.scheduler.run import SchedulerLoop
from taskiq_redis import RedisStreamBroker

from src.application.common import EventSubscriber
from src.core.config import AppConfig
from src.core.logger import setup_logger
from src.infrastructure.di import create_taskiq_container
from src.infrastructure.services import NotificationWorker
from src.infrastructure.startup import ensure_defaults
from src.telegram.dispatcher import get_bg_manager_factory, get_dispatcher, setup_worker_dispatcher

from .broker import broker
from .scheduler import build_scheduler


def enable_clock(target: RedisStreamBroker) -> None:
    clock = build_scheduler()
    clock.broker.is_scheduler_process = True
    stopping = False
    ticker: asyncio.Task[None] | None = None

    def supervise(task: asyncio.Task[None]) -> None:
        if not stopping:
            logger.critical("Periodic scheduler stopped unexpectedly. Restarting worker.")
            # Use Taskiq’s shutdown path to let in-flight tasks finish.
            os.kill(os.getpid(), signal.SIGTERM)

    @target.on_event(TaskiqEvents.WORKER_STARTUP)
    async def start_clock(state: TaskiqState) -> None:
        nonlocal ticker
        for source in clock.sources:
            await source.startup()
        await clock.startup()
        ticker = asyncio.create_task(SchedulerLoop(clock).run())
        ticker.add_done_callback(supervise)

    @target.on_event(TaskiqEvents.WORKER_SHUTDOWN)
    async def stop_clock(state: TaskiqState) -> None:
        nonlocal stopping
        stopping = True
        if ticker is not None:
            ticker.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await ticker
        await clock.shutdown()
        for source in clock.sources:
            await source.shutdown()


def worker() -> RedisStreamBroker:
    if not isinstance(broker, RedisStreamBroker):
        raise RuntimeError("SQLite jobs run inside the bot")
    setup_logger(AppConfig.get())

    config = AppConfig.get()
    dispatcher = get_dispatcher(config)
    bg_manager_factory = get_bg_manager_factory(dispatcher)

    setup_worker_dispatcher(dispatcher)

    container = create_taskiq_container(config, bg_manager_factory)
    broker.add_dependency_context({AsyncContainer: container})

    setup_taskiq_dishka(container, broker)
    setup_aiogram_dishka(container, dispatcher, auto_inject=True)

    @broker.on_event(TaskiqEvents.WORKER_STARTUP)
    async def startup(state: TaskiqState) -> None:
        # Tasks publish events too; on a fresh database the settings row must exist first.
        await ensure_defaults(container)

        event_bus = await container.get(EventSubscriber)
        event_bus.set_container_factory(lambda: container)
        event_bus.autodiscover()

        notification_worker = await container.get(NotificationWorker)
        notification_worker.set_container_factory(lambda: container)

    @broker.on_event(TaskiqEvents.WORKER_SHUTDOWN)
    async def shutdown(state: TaskiqState) -> None:
        event_bus = await container.get(EventSubscriber)
        await event_bus.shutdown()
        notification_worker = await container.get(NotificationWorker)
        await notification_worker.shutdown()

    if os.getenv("STARTERKIT_SCHEDULERS", "1") == "0":
        enable_clock(broker)
    return broker
