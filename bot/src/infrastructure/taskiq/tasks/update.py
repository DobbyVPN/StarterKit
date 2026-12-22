"""Notify only the configured owner, never install software from the scheduler."""

from html import escape

from aiogram import Bot
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from dishka.integrations.taskiq import FromDishka, inject
from sqlalchemy.ext.asyncio import AsyncSession

from src.__version__ import __version__
from src.application.common.dao import SettingsDao
from src.core.config import AppConfig
from src.core.enums import SystemNotificationType
from src.core.seller import manual
from src.infrastructure.dobby.config import DobbyConfig
from src.infrastructure.dobby.release_delivery import deliver, in_window, pending, remember
from src.infrastructure.dobby.releases import APP, KIT, app_notice, latest
from src.infrastructure.taskiq.broker import broker
from src.infrastructure.taskiq.schedules import PERIODIC


async def alerts_enabled(db: AsyncSession, dao: SettingsDao) -> bool:
    settings = await dao.get()
    enabled = settings.notifications.is_enabled(SystemNotificationType.BOT_UPDATE)
    await db.commit()
    return enabled


async def check_kit(db: AsyncSession, dao: SettingsDao) -> None:
    if not await alerts_enabled(db, dao):
        return
    release = await latest(KIT)
    if release:
        await remember(db, release)


async def notify_owner(db: AsyncSession, bot: Bot, owner: int, dao: SettingsDao) -> None:
    release = await pending(db, KIT)
    if not release or release.version <= [int(n) for n in __version__.split(".")]:
        return
    if not await alerts_enabled(db, dao):
        return
    body = f"<b>Доступен StarterKit {release.tag}</b>\nУстановлена версия {__version__}."
    if release.notes:
        body += "\n\n" + escape(release.notes)
    body += "\n\nОбновление устанавливается вручную. Сначала сделайте резервную копию."
    markup = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="Посмотреть релиз", url=release.url)]]
    )
    await deliver(db, bot, owner, release, (body, markup))


@broker.task(**PERIODIC["update:check_bot_update"])
@inject(patch_module=True)
async def check_bot_update(
    db: FromDishka[AsyncSession],
    dao: FromDishka[SettingsDao],
) -> None:
    await check_kit(db, dao)


@broker.task(**PERIODIC["update:send_release_alerts"])
@inject(patch_module=True)
async def send_release_alerts(
    dobby: FromDishka[DobbyConfig],
    db: FromDishka[AsyncSession],
    bot: FromDishka[Bot],
    config: FromDishka[AppConfig],
    dao: FromDishka[SettingsDao],
) -> None:
    if not in_window():
        return
    await notify_owner(db, bot, config.bot.owner_id, dao)
    if not manual() and dobby.releases_repository == APP:
        release = await pending(db, APP)
        if release:
            await deliver(db, bot, config.bot.owner_id, release, app_notice(release))
