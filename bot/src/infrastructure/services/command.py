import os
from typing import Optional

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import BotCommand, BotCommandScopeAllPrivateChats, BotCommandScopeChat
from loguru import logger

from src.application.common import TranslatorHub
from src.core.config import AppConfig
from src.core.enums import Command, Locale
from src.core.seller import manual, owner_only
from src.npd import ledger


def owner_commands() -> list[BotCommand]:
    items = [BotCommand(command="status", description="📊 Сводка за сегодня")]
    if os.getenv("DOBBY_MONITOR_ENABLED") == "1":
        items.append(BotCommand(command="monitor", description="📡 Состояние подключений"))
    if manual():
        items.append(BotCommand(command="add", description="➕ Добавить без Telegram"))
        return items
    if ledger.enabled():
        items.append(BotCommand(command="receipts", description="🧾 Чеки и налоги"))
    items.append(BotCommand(command="access", description="⚙️ Витрина и продажи"))
    return items


class CommandService:
    def __init__(
        self,
        bot: Bot,
        config: AppConfig,
        translator_hub: TranslatorHub,
    ) -> None:
        self.bot = bot
        self.config = config
        self.translator_hub = translator_hub

    async def setup_commands(self) -> None:
        if not self.config.bot.setup_commands:
            logger.debug("Bot commands setup is disabled")
            await self.delete_commands()
            return

        locales: list[Optional[Locale]] = list(self.config.locales) + [None]

        for lang in locales:
            display_lang = lang if lang else "default"

            i18n = self.translator_hub.get_translator_by_locale(
                locale=lang or self.config.default_locale
            )

            commands = [
                BotCommand(
                    command=cmd.value.command,
                    description=i18n.get(cmd.value.description),
                )
                for cmd in Command
                if not manual() or cmd != Command.RULES
            ]

            success = await self.bot.set_my_commands(
                commands=[] if owner_only() else commands,
                scope=BotCommandScopeAllPrivateChats(),
                language_code=lang,
            )

            try:
                await self.bot.set_my_commands(
                    commands=[*owner_commands(), *commands],
                    scope=BotCommandScopeChat(chat_id=self.config.bot.owner_id),
                    language_code=lang,
                )
            except TelegramBadRequest:
                logger.warning("Owner command menu unavailable in private chat")

            if success:
                cmd_list = [c.command for c in commands]
                logger.info(
                    f"Commands successfully set for language '{display_lang}': '{cmd_list}'"
                )
            else:
                logger.error(f"Failed to set commands for language '{display_lang}'")

    async def delete_commands(self) -> None:
        locales: list[Optional[str]] = list(self.config.locales) + [None]

        for lang in locales:
            display_lang = lang if lang else "default"

            success = await self.bot.delete_my_commands(
                scope=BotCommandScopeAllPrivateChats(),
                language_code=lang,
            )

            try:
                await self.bot.delete_my_commands(
                    scope=BotCommandScopeChat(chat_id=self.config.bot.owner_id),
                    language_code=lang,
                )
            except TelegramBadRequest:
                logger.warning("Owner command menu was unavailable")
            if success:
                logger.info(f"Commands deleted for language '{display_lang}'")
            else:
                logger.error(f"Failed to delete commands for language '{display_lang}'")
