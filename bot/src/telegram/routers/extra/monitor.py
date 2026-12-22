import os

from aiogram import Bot, Router
from aiogram.filters import Command, CommandObject
from aiogram.types import Message
from dishka import FromDishka
from redis.asyncio import Redis

from src.application.dto import TelegramUserDto
from src.core.config import AppConfig
from src.core.enums import Role
from src.monitoring.route import (
    approval_key,
    configured,
    matches_target,
    new_approval,
    owner_request,
)
from src.telegram.monitor_migration import successor, validate_successor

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
        migrated = await successor(bot, plan)
        expected = [str(migrated or plan.chat)]
        if plan.topic is not None:
            expected.append(str(plan.topic))
        if (command.args or "").split() != expected:
            raise ValueError
        if migrated is not None:
            await validate_successor(bot, plan, migrated)
        else:
            target = await bot.get_chat(chat_id=plan.chat)
            if not matches_target(plan, target):
                raise ValueError
    except Exception:
        await message.answer("Проверьте локальный маршрут, ID группы и настройки тем.")
        return
    await redis.set(key, new_approval(plan, migrated))
    await message.answer(
        "Маршрут подтверждён. При следующей проверке бот отправит сообщение в группу."
    )
