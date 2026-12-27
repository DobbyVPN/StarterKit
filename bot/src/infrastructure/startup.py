import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from dishka import AsyncContainer, Scope

from src.application.common.dao import PaymentGatewayDao, SettingsDao
from src.application.common.uow import UnitOfWork
from src.application.use_cases.gateways.commands.payment import CreateDefaultPaymentGateway
from src.application.use_cases.settings.commands.defaults import CreateDefaultSettings
from src.core.seller import manual, owner_only
from src.core.config import AppConfig
from src.infrastructure.dobby.config import DobbyConfig
from src.infrastructure.dobby.install_defaults import apply_payment_gateway_from_env, first_plan


@asynccontextmanager
async def startup_lock(path: Path | None) -> AsyncIterator[None]:
    if path is None:
        yield
        return

    # The bot and consumer may restart together. Seeding settings and gateways
    # spans several commits. Keep one advisory lock across the entire bootstrap.
    import fcntl  # noqa: PLC0415

    with path.with_name(path.name + ".startup").open("a") as lock:
        async with asyncio.timeout(60):
            while True:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    await asyncio.sleep(0.1)
        yield


async def ensure_defaults(container: AsyncContainer) -> None:
    """Creates the default settings row and payment gateways if they are missing.

    Runs first on startup of the bot and of the task worker, before anything can publish an
    event: notification handlers read the settings, and on a fresh database the row does not
    exist yet ("Settings row is missing").
    """
    config = await container.get(AppConfig)
    async with startup_lock(config.database.sqlite_path), container(scope=Scope.REQUEST) as request:
        if manual():
            owner_only()
            await (await request.get(CreateDefaultSettings)).system()
            return
        await (await request.get(CreateDefaultSettings)).system(first_plan())
        await (await request.get(CreateDefaultPaymentGateway)).system()
        await apply_payment_gateway_from_env(
            await request.get(DobbyConfig),
            await request.get(UnitOfWork),
            await request.get(PaymentGatewayDao),
            await request.get(SettingsDao),
        )
