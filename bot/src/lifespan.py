import asyncio
from contextlib import AsyncExitStack, asynccontextmanager
from typing import AsyncGenerator, Optional

from adaptix import Retort
from aiogram import Bot, Dispatcher
from aiogram.types import WebhookInfo
from dishka import AsyncContainer, Scope
from fastapi import FastAPI
from loguru import logger
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncEngine

from src.application.common import BotService, Remnawave
from src.application.common.dao import SettingsDao
from src.application.events import (
    BotInlineModeDisabledEvent,
    BotShutdownEvent,
    BotStartupEvent,
    RemnawaveErrorEvent,
    RemnawaveVersionWarningEvent,
    WebhookErrorEvent,
)
from src.application.events.system import StarterKitWelcomeEvent
from src.core.config import AppConfig
from src.core.constants import REMNAWAVE_MAX_VERSION
from src.core.safe_log import StartupStage
from src.core.seller import manual, require_manual
from src.core.utils.i18n_helpers import i18n_format_seconds
from src.core.utils.time import get_uptime
from src.infrastructure.dobby.config import DobbyConfig
from src.infrastructure.dobby.operations import supervise
from src.infrastructure.dobby.signals import enabled
from src.infrastructure.dobby.telegram_polling import run_polling
from src.infrastructure.dobby.telegram_startup import startup_checks
from src.infrastructure.redis.keys import WelcomedVersionKey
from src.infrastructure.services import (
    CommandService,
    EventBusImpl,
    NotificationWorker,
    WebhookService,
)
from src.infrastructure.startup import ensure_defaults
from src.infrastructure.taskiq.broker import broker
from src.infrastructure.taskiq.local import LocalBroker, background
from src.telegram.service_status import access_summary
from src.web.endpoints import TelegramWebhookEndpoint


async def sales_notices(
    bot_service: BotService,
    redis: Redis,
    event_bus: EventBusImpl,
    retort: Retort,
    current_version: str,
) -> None:
    if manual():
        return

    if not await bot_service.is_inline_enabled():
        logger.warning(
            "Bot is not enabled for inline mode. "
            "Please enable Inline Mode in BotFather for correct work of some features"
        )
        if await redis.set("notice:inline-disabled", "1", nx=True, ex=86400 * 30):
            await event_bus.publish(BotInlineModeDisabledEvent())
    else:
        await redis.delete("notice:inline-disabled")

    welcomed_key = retort.dump(WelcomedVersionKey(version="*"))
    last_welcomed = await redis.get(welcomed_key)

    if last_welcomed != current_version:
        await redis.set(welcomed_key, current_version)
        await event_bus.publish(StarterKitWelcomeEvent())


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    async with AsyncExitStack() as stack:
        if isinstance(broker, LocalBroker):
            require_manual()
            stack.enter_context(broker.ownership())
            await broker.store.ping()
        await stack.enter_async_context(bot_lifespan(app))
        if isinstance(broker, LocalBroker):
            await stack.enter_async_context(
                background(broker, AppConfig.get(), app.state.dishka_container)
            )
        yield


@asynccontextmanager
async def bot_lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    with startup_checks() as checks:
        dispatcher: Dispatcher = app.state.dispatcher
        telegram_webhook_endpoint: TelegramWebhookEndpoint = app.state.telegram_webhook_endpoint
        container: AsyncContainer = app.state.dishka_container

        event_bus = await container.get(EventBusImpl)
        event_bus.set_container_factory(lambda: container)
        event_bus.autodiscover()

        notification_worker = await container.get(NotificationWorker)
        notification_worker.set_container_factory(lambda: container)

        # Before anything publishes an event: notification handlers need the settings row.
        checks.stage = StartupStage.DEFAULTS
        await ensure_defaults(container)

        checks.stage = StartupStage.DEPENDENCIES
        async with container(scope=Scope.REQUEST) as startup_container:
            config = await startup_container.get(AppConfig)
            bot_service = await startup_container.get(BotService)
            settings_dao = await startup_container.get(SettingsDao)
            webhook_service = await startup_container.get(WebhookService)
            command_service = await startup_container.get(CommandService)
            remnawave_service = await startup_container.get(Remnawave)
            redis = await startup_container.get(Redis)
            retort = await startup_container.get(Retort)

            bot = await startup_container.get(Bot)
            checks.attach(bot)
            checks.stage = StartupStage.BOT_INFO
            states = await bot_service.get_bot_states()
            checks.stage = StartupStage.SETTINGS
            settings = await settings_dao.get()
            allowed_updates = dispatcher.resolve_used_update_types()
            use_polling = DobbyConfig().telegram_mode == "polling"

            checks.stage = StartupStage.WEBHOOK
            if use_polling:
                webhook_info: Optional[WebhookInfo] = None
            elif not config.domain.get_secret_value():
                raise RuntimeError("DOBBY_TELEGRAM_MODE=webhook needs APP_DOMAIN")
            else:
                webhook_info = await webhook_service.setup_webhook(allowed_updates)

            if webhook_info and webhook_service.has_error(webhook_info):
                logger.critical(
                    f"Webhook has a last error message: '{webhook_info.last_error_message}'"
                )
                webhook_error_event = WebhookErrorEvent(
                    error_message=webhook_info.last_error_message,
                )
                await event_bus.publish(webhook_error_event)

            checks.stage = StartupStage.COMMANDS
            await command_service.setup_commands()

        checks.stage = StartupStage.DISPATCHER
        await telegram_webhook_endpoint.startup()

        if use_polling:
            checks.stage = StartupStage.POLLING
            await bot.delete_webhook(drop_pending_updates=False)

        logger.opt(colors=True).info(
            rf"""
        <cyan> _____                                _                 </>
        <cyan>|  __ \                              | |                </>
        <cyan>| |__) |___ _ __ ___  _ __   __ _ ___| |__   ___  _ __  </>
        <cyan>|  _  // _ \ '_ ` _ \| '_ \ / _` / __| '_ \ / _ \| '_ \ </>
        <cyan>| | \ \  __/ | | | | | | | | (_| \__ \ | | | (_) | |_) |</>
        <cyan>|_|  \_\___|_| |_| |_|_| |_|\__,_|___/_| |_|\___/| .__/ </>
        <cyan>                                                 | |    </>
        <cyan>                                                 |_|    </>

            <green>Build Time: {config.build.time}</>
            <green>Branch: {config.build.branch} ({config.build.tag})</>
            <green>Commit: {config.build.commit}</>
            <cyan>------------------------</>
            Groups Mode  - {states["groups_mode"]}"
            Privacy Mode - {states["privacy_mode"]}"
            Inline Mode  - {states["inline_mode"]}"
            <cyan>------------------------</>
            <yellow>Bot in access mode: '{settings.access.mode}'</>
            <yellow>Payments allowed: '{settings.access.payments_allowed}'</>
            <yellow>Registration allowed: '{settings.access.registration_allowed}'</>
            """  # noqa: W605
        )

        checks.stage = StartupStage.NOTICES
        await sales_notices(bot_service, redis, event_bus, retort, config.build.tag or "dev")

        checks.stage = StartupStage.EVENTS
        bot_startup_event = BotStartupEvent(
            **config.build.data,
            access_mode=settings.access.mode,
            access_summary=access_summary(settings.access),
            payments_allowed=settings.access.payments_allowed,
            registration_allowed=settings.access.registration_allowed,
        )
        await event_bus.publish(bot_startup_event)

        try:
            panel_version = await remnawave_service.try_connection()
            if panel_version >= REMNAWAVE_MAX_VERSION:
                await event_bus.publish(
                    RemnawaveVersionWarningEvent(
                        **config.build.data,
                        panel_version=str(panel_version),
                    )
                )
        except Exception as e:
            remnawave_error_event = RemnawaveErrorEvent(**config.build.data, exception=e)
            await event_bus.publish(remnawave_error_event)

    polling_task = (
        asyncio.create_task(run_polling(bot, telegram_webhook_endpoint, allowed_updates, redis))
        if use_polling
        else None
    )

    supervisor = None
    if enabled() and config.bot.owner_id > 0:
        supervisor = asyncio.create_task(
            supervise(
                bot, config.bot.owner_id, redis, await container.get(AsyncEngine), use_polling
            )
        )
    try:
        yield
    finally:
        if supervisor:
            supervisor.cancel()
            await asyncio.gather(supervisor, return_exceptions=True)

    bot_shutdown_event = BotShutdownEvent(
        **config.build.data,
        uptime=i18n_format_seconds(get_uptime()),
    )
    await event_bus.publish(bot_shutdown_event)

    await asyncio.sleep(2)

    if polling_task:
        polling_task.cancel()

    await event_bus.shutdown()
    await notification_worker.shutdown()
    await telegram_webhook_endpoint.shutdown()
    await command_service.delete_commands()
    await webhook_service.delete_webhook()
    await container.close()
