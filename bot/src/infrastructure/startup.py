from dishka import AsyncContainer, Scope

from src.application.common.dao import PaymentGatewayDao, SettingsDao
from src.application.common.uow import UnitOfWork
from src.application.use_cases.gateways.commands.payment import CreateDefaultPaymentGateway
from src.application.use_cases.settings.commands.defaults import CreateDefaultSettings
from src.core.seller import manual, owner_only
from src.infrastructure.dobby.config import DobbyConfig
from src.infrastructure.dobby.install_defaults import apply_payment_gateway_from_env, first_plan


async def ensure_defaults(container: AsyncContainer) -> None:
    """Creates the default settings row and payment gateways if they are missing.

    Runs first on startup of the bot and of the task worker, before anything can publish an
    event: notification handlers read the settings, and on a fresh database the row does not
    exist yet ("Settings row is missing").
    """
    async with container(scope=Scope.REQUEST) as request:
        if manual():
            owner_only()  # Validate the policy before accepting updates.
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
