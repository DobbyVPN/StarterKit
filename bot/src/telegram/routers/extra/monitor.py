import os

from aiogram import Bot, Router
from aiogram.filters import Command, CommandObject
from aiogram.types import Message
from dishka import FromDishka
from redis.asyncio import Redis

from src.application.dto import TelegramUserDto
from src.core.config import AppConfig
from src.core.enums import Role
from src.monitoring.route import approval_key, configured, fingerprint, owner_request

router = Router(name=__name__)


@router.message(Command("monitor_on", "monitor_off"))
async def monitor_route(
    message: Message,
    command: CommandObject,
    user: TelegramUserDto,
    config: FromDishka[AppConfig],
    redis: FromDishka[Redis],
    bot: Bot,
) -> None:
    owner = config.bot.owner_id
    if not message.from_user or not owner_request(
        owner,
        message.from_user.id,
        message.chat.id,
        message.chat.type == "private",
        user.role == Role.OWNER and user.telegram_id == owner,
    ):
        return
    key = approval_key(bot.id)
    if command.command == "monitor_off":
        await redis.delete(key)
        await message.answer("Уведомления мониторинга выключены.")
        return
    if os.getenv("DOBBY_MONITOR_ENABLED") != "1":
        return
    try:
        plan = configured(owner, bot.id)
        if (command.args or "").split() != [str(plan.chat), str(plan.topic)]:
            raise ValueError
        target = await bot.get_chat(chat_id=plan.chat)
        if target.id != plan.chat or not target.is_forum:
            raise ValueError
    except Exception:
        await message.answer("Проверьте локальный маршрут, ID группы и номер темы.")
        return
    await redis.set(key, fingerprint(plan))
    await message.answer("Маршрут мониторинга подтверждён. Доставка в тему ещё не проверена.")
