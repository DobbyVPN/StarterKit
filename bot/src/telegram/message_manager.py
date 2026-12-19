import asyncio
import re
from pathlib import Path

from aiogram import Bot
from aiogram.exceptions import TelegramNetworkError
from aiogram.types import BufferedInputFile, InlineKeyboardMarkup, InputFile, Message
from aiogram_dialog.api.entities import MediaAttachment, NewMessage, OldMessage
from aiogram_dialog.manager.message_manager import SEND_METHODS
from aiogram_dialog.manager.message_manager import MessageManager as MessageManagerProtocol

from src.core.branding import ROOT, SYMBOLS, load_map
from src.npd.cards import show as show_with_receipt
from src.telegram.cards import CardMedia

_BANNER_HEADINGS = load_map(ROOT / "banner-headings.json")
_HEADING = re.compile(r'<b>(?:<tg-emoji emoji-id="\d+">[^<]*</tg-emoji>\s*)?([^<>]+)</b>:?')


def banner_caption(path: str | Path, text: str) -> str:
    """Remove only matching leading headings on this theme's actual attachment."""
    try:
        relative = Path(path).relative_to(ROOT / "banners")
    except ValueError:
        return text
    titles = _BANNER_HEADINGS.get(relative.as_posix())
    if not titles:
        return text
    allowed = titles.split("|")
    while text:
        line, _, body = text.partition("\n")
        heading = _HEADING.fullmatch(line.strip())
        if not heading:
            break
        title = heading[1].strip()
        prefix, _, rest = title.partition(" ")
        if prefix.rstrip("\ufe0f") in SYMBOLS:
            title = rest.strip()
        if title not in allowed:
            break
        text = body.lstrip("\r\n")
    return text


class MessageManager(MessageManagerProtocol):
    async def show_message(
        self, bot: Bot, new_message: NewMessage, old_message: OldMessage | None
    ) -> OldMessage:
        media = new_message.media
        if media and media.path and new_message.text:
            new_message.text = banner_caption(media.path, new_message.text) or None
        return await show_with_receipt(super().show_message, bot, new_message, old_message)

    async def edit_message(
        self, bot: Bot, new_message: NewMessage, old_message: OldMessage
    ) -> Message:
        # Retry only in-place presentation edits. Never replay a callback or a send.
        edit = super().edit_message
        if not isinstance(new_message.reply_markup, InlineKeyboardMarkup) or (
            bool(old_message.has_protected_content) != bool(new_message.protect_content)
        ):
            return await edit(bot, new_message, old_message)
        try:
            result = await edit(bot, new_message, old_message)
        except TelegramNetworkError:
            await asyncio.sleep(0.35)
            result = await edit(bot, new_message, old_message)
        if not result.reply_markup and new_message.reply_markup.inline_keyboard:
            await bot.edit_message_reply_markup(
                chat_id=result.chat.id,
                message_id=result.message_id,
                business_connection_id=new_message.business_connection_id,
                reply_markup=new_message.reply_markup,
            )
        return result

    async def get_media_source(self, media: MediaAttachment, bot: Bot) -> InputFile | str:
        if isinstance(media, CardMedia) and not media.file_id:
            return BufferedInputFile(media.content, filename="card.png")
        return await super().get_media_source(media, bot)

    async def send_text(self, bot: Bot, new_message: NewMessage) -> Message:
        return await bot.send_message(
            new_message.chat.id,
            text=new_message.text,  # type: ignore[arg-type]
            message_thread_id=new_message.thread_id,
            business_connection_id=new_message.business_connection_id,
            reply_markup=new_message.reply_markup,
            parse_mode=new_message.parse_mode,
            link_preview_options=new_message.link_preview_options,
            message_effect_id=getattr(new_message, "message_effect_id", None),
        )

    async def send_media(self, bot: Bot, new_message: NewMessage) -> Message:
        method = getattr(bot, SEND_METHODS[new_message.media.type], None)  # type: ignore[union-attr]

        if not method:
            raise ValueError(
                f"ContentType {new_message.media.type} is not supported",  # type: ignore[union-attr]
            )

        return await method(  # type: ignore[no-any-return]
            new_message.chat.id,
            await self.get_media_source(new_message.media, bot),  # type: ignore[arg-type]
            message_thread_id=new_message.thread_id,
            business_connection_id=new_message.business_connection_id,
            caption=new_message.text,
            reply_markup=new_message.reply_markup,
            parse_mode=new_message.parse_mode,
            message_effect_id=getattr(new_message, "message_effect_id", None),
            **new_message.media.kwargs,  # type: ignore[union-attr]
        )
