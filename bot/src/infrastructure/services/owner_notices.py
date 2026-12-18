"""Private lifecycle notices. Never delay a shutdown or merge across recipients."""

from typing import Any, Optional

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, Message
from loguru import logger
from redis.asyncio import Redis

from src.core.branding import ICONS, ROOT
from src.core.enums import Locale
from src.telegram.keyboards import get_close_notification_button

HELP_CALLBACK = "owner:inline-help"
EVENTS = {
    "event-bot.startup",
    "event-bot.shutdown",
    "event-bot.inline-mode-disabled",
    "event-bot.update",
}


def enabled(key: str, chat: int, owner: int, locale: Locale) -> bool:
    return (
        chat == owner
        and locale == Locale.RU
        and key in EVENTS
        and (ROOT / "ru" / "owner.ftl").is_file()
    )


class OwnerNotices:
    def __init__(self, bot: Bot, redis: Redis, owner: int, translator: Any):
        self.bot = bot
        self.redis = redis
        self.chat = owner
        self.i18n = translator
        self.prefix = f"owner-notices:{bot.id}:{owner}:"

    async def cache(
        self, name: str, value: Optional[int] = None, seconds: int = 90
    ) -> Optional[int]:
        try:
            if value is not None:
                await self.redis.set(self.prefix + name, str(value), ex=seconds)
            else:
                result = await self.redis.get(self.prefix + name)
                return int(result) if result else None
        except Exception:
            logger.warning("Owner notice cache unavailable")
        return None

    def keyboard(self, inline: bool) -> InlineKeyboardMarkup:
        close = get_close_notification_button().model_copy(
            update={
                "text": self.i18n.get("owner-close"),
                "icon_custom_emoji_id": ICONS.get("close"),
            }
        )
        buttons = [close]
        if inline:
            buttons.insert(
                0,
                InlineKeyboardButton(
                    text=self.i18n.get("owner-how"),
                    callback_data=HELP_CALLBACK,
                    icon_custom_emoji_id=ICONS.get("info"),
                ),
            )
        return InlineKeyboardMarkup(inline_keyboard=[buttons])

    async def send(self, key: str, data: dict[str, Any], silent: bool) -> Optional[Message]:
        kind = key.removeprefix("event-bot.")
        inline = kind == "inline-mode-disabled"
        if inline and await self.cache("inline"):
            return None
        keyboard = self.keyboard(inline)
        previous = await self.cache("stop") if kind == "startup" else None
        if previous:
            try:
                await self.redis.delete(self.prefix + "stop")
            except Exception:
                logger.warning("Could not clear previous stop marker")
            try:
                edited = await self.bot.edit_message_text(
                    chat_id=self.chat,
                    message_id=previous,
                    text=self.i18n.get("owner-restart", **data),
                    reply_markup=keyboard,
                )
                if isinstance(edited, Message):
                    return edited
                if edited:
                    return None
            except TelegramAPIError:
                logger.info("Shutdown notice unavailable, sending a new startup notice")
        msg = await self.bot.send_message(
            chat_id=self.chat,
            text=self.i18n.get("owner-" + kind, **data),
            reply_markup=keyboard,
            disable_notification=silent,
        )
        if kind == "shutdown":
            await self.cache("stop", msg.message_id)
        if inline:
            await self.cache("inline", msg.message_id, 86400)
        return msg
