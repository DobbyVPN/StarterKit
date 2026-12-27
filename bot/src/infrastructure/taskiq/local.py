"""One durable queue and one in-process consumer per SQLite sales deployment."""

import asyncio
import fcntl
import os
import signal
import time
from collections.abc import AsyncGenerator, AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from datetime import UTC, datetime
from importlib import import_module
from pkgutil import iter_modules

from aiogram_dialog import BgManagerFactory
from dishka import AsyncContainer
from dishka.integrations.taskiq import setup_dishka
from loguru import logger
from taskiq import AsyncBroker, BrokerMessage
from taskiq.cli.scheduler.run import is_cron_task_now
from taskiq.kicker import AsyncKicker
from taskiq.receiver import Receiver

from src.core.config import AppConfig
from src.infrastructure.database.local_state import DB, LocalState


class LocalBroker(AsyncBroker):
    def __init__(self, store: LocalState) -> None:
        super().__init__()
        self.store = store
        self.wake = asyncio.Event()

    def listen(self) -> AsyncGenerator[bytes, None]:
        raise RuntimeError("SQLite jobs run in the bot only")

    async def kick(self, message: BrokerMessage) -> None:
        minute = message.labels.get("local_minute")
        periodic = (
            message.task_name if minute is not None and not message.labels.get("delay") else None
        )
        due = time.time() + float(message.labels.get("delay", 0))

        def enqueue(db: DB) -> None:
            if periodic and minute is not None:
                changed = db.execute(
                    "INSERT INTO minutes VALUES(?,?) ON CONFLICT(name) DO UPDATE SET "
                    "minute=excluded.minute WHERE minutes.minute<excluded.minute",
                    (periodic, int(minute)),
                ).rowcount
                if not changed:
                    return
            # A slow periodic job already in flight covers this pass. Never coalesce user jobs.
            db.execute(
                "INSERT INTO jobs(payload,due,periodic) VALUES(?,?,?) ON CONFLICT(periodic) DO "
                "NOTHING",
                (message.message, due, periodic),
            )

        await self.store.run(enqueue)
        self.wake.set()

    @contextmanager
    def ownership(self) -> Iterator[None]:
        # Lock a separate inode. On macOS flock on the database also blocks SQLite.
        lock_path = self.store.path.with_name(self.store.path.name + ".lock")
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "rb") as stream:
            try:
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise RuntimeError("Another bot owns the SQLite queue") from None
            yield

    def recover(self, db: DB) -> None:
        for index, payload in db.execute("SELECT id,payload FROM jobs WHERE running=1").fetchall():
            name = self.formatter.loads(payload).task_name
            # A Telegram send may already have succeeded. Do not replay an ambiguous broadcast.
            if name.endswith((":send_broadcast_task", ":notify_payments_restored")):
                logger.error("Interrupted notification job held for review (row {})", index)
                db.execute("UPDATE jobs SET running=2 WHERE id=?", (index,))
            else:
                db.execute("UPDATE jobs SET running=0 WHERE id=?", (index,))

    @staticmethod
    def claim(db: DB) -> tuple[int, bytes] | None:
        row = db.execute(
            "UPDATE jobs SET running=1 WHERE id=(SELECT id FROM jobs WHERE running=0 AND due<=? "
            "ORDER BY due,id LIMIT 1) RETURNING id,payload",
            (time.time(),),
        ).fetchone()
        return (row[0], row[1]) if row else None

    async def execute(self, receiver: Receiver, index: int, payload: bytes) -> None:
        message = self.formatter.loads(payload)
        if self.find_task(message.task_name) is None:
            logger.error("Unregistered job held for review (row {})", index)
            await self.store.run(
                lambda db: db.execute(
                    "UPDATE jobs SET running=2,periodic=NULL WHERE id=?", (index,)
                ).rowcount
            )
            return
        await receiver.callback(payload)
        current = asyncio.current_task()
        if current and current.cancelling():
            raise asyncio.CancelledError
        await self.store.run(
            lambda db: db.execute("DELETE FROM jobs WHERE id=?", (index,)).rowcount
        )

    async def consume(self, stop: asyncio.Event) -> None:
        receiver = Receiver(self)
        active: set[asyncio.Task[None]] = set()
        try:
            while not stop.is_set():
                self.wake.clear()
                for job in list(active):
                    if job.done():
                        active.remove(job)
                        job.result()
                if len(active) < 16:
                    row = await self.store.run(self.claim)
                    if row:
                        job = asyncio.create_task(self.execute(receiver, *row))
                        active.add(job)
                        job.add_done_callback(lambda _: self.wake.set())
                        continue
                try:
                    await asyncio.wait_for(self.wake.wait(), 1)
                except TimeoutError:
                    pass
        finally:
            if active:
                _, pending = await asyncio.wait(active, timeout=10)
                for job in pending:
                    job.cancel()
                await asyncio.gather(*active, return_exceptions=True)

    async def clock(self) -> None:
        from .scheduler import PeriodicSource  # noqa: PLC0415

        jobs = PeriodicSource().jobs
        if any(self.find_task(job.task_name) is None for job in jobs):
            raise RuntimeError("Missing SQLite periodic job")
        while True:
            now = datetime.now(UTC)
            minute = int(now.timestamp() // 60)
            for job in jobs:
                if job.cron and is_cron_task_now(job.cron, now):
                    await AsyncKicker(
                        job.task_name, self, dict(job.labels, local_minute=minute)
                    ).kiq()
            await asyncio.sleep(max(0.1, 60 - time.time() % 60))


def discover() -> None:
    from src.core.seller import manual  # noqa: PLC0415

    from . import tasks  # noqa: PLC0415

    for module in iter_modules(tasks.__path__, tasks.__name__ + "."):
        if manual() and module.name.rsplit(".", 1)[-1] in {
            "npd",
            "payments",
            "dobby_payments",
            "dobby_reminders",
            "app_updates",
        }:
            continue
        import_module(module.name)


@asynccontextmanager
async def background(
    broker: LocalBroker, config: AppConfig, container: AsyncContainer
) -> AsyncIterator[None]:
    from src.application.common import EventSubscriber  # noqa: PLC0415
    from src.infrastructure.di import create_taskiq_container  # noqa: PLC0415
    from src.infrastructure.services import NotificationWorker  # noqa: PLC0415

    discover()
    await broker.store.run(broker.recover)
    jobs = create_taskiq_container(config, await container.get(BgManagerFactory))
    broker.add_dependency_context({AsyncContainer: jobs})
    setup_dishka(jobs, broker)
    broker.is_worker_process = True
    stop = asyncio.Event()

    def supervise(task: asyncio.Task[None]) -> None:
        if not stop.is_set():
            logger.critical("SQLite background loop stopped unexpectedly. Restarting bot.")
            os.kill(os.getpid(), signal.SIGTERM)

    try:
        events = await jobs.get(EventSubscriber)
        events.set_container_factory(lambda: jobs)
        events.autodiscover()
        notices = await jobs.get(NotificationWorker)
        notices.set_container_factory(lambda: jobs)
        await broker.startup()
        clock = asyncio.create_task(broker.clock())
        consumer = asyncio.create_task(broker.consume(stop))
        for loop in (clock, consumer):
            loop.add_done_callback(supervise)
        try:
            yield
        finally:
            stop.set()
            clock.cancel()
            broker.wake.set()
            await asyncio.gather(clock, consumer, return_exceptions=True)
            await broker.shutdown()
            await events.shutdown()
            await notices.shutdown()
    finally:
        await jobs.close()
