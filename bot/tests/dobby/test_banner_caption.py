from unittest.mock import AsyncMock

import pytest
from aiogram import Bot
from aiogram.enums import ContentType
from aiogram.types import Chat, InlineKeyboardButton, InlineKeyboardMarkup, Message
from aiogram_dialog.api.entities import MediaAttachment, NewMessage

from src.telegram import message_manager as mm


def test_exact_banner_only(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mm, "_BANNER_HEADINGS", {"ru/users.png": "Пользователи"})
    monkeypatch.setattr(mm, "SYMBOLS", {"👥": "users"})
    path = mm.ROOT / "banners/ru/users.png"
    text = "<b>👥 Пользователи</b>\n\nВведите ID."
    assert mm.banner_caption(path, text) == "Введите ID."
    assert mm.banner_caption(path.with_name("default.png"), text) == text
    assert mm.banner_caption("assets.default/banners/ru/users.png", text) == text
    for other in ("<b>Поиск пользователя</b>", "<b>Пользователи за неделю</b>", "Пользователи"):
        assert mm.banner_caption(path, other) == other


async def test_navigation_with_and_without_caption(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mm, "_BANNER_HEADINGS", {"ru/users.png": "Админка · Пользователи"})
    title = '<b><tg-emoji emoji-id="123">👥</tg-emoji> Админка · Пользователи</b>'
    chat = Chat(id=1, type="private")
    keys = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="Поиск", callback_data="search")]]
    )
    photo = MediaAttachment(type=ContentType.PHOTO, path=mm.ROOT / "banners/ru/users.png")
    manager = mm.MessageManager()
    bot = AsyncMock(spec=Bot)
    reply = Message(message_id=7, chat=chat, date=1)
    bot.send_photo.return_value = bot.send_message.return_value = reply
    monkeypatch.setattr(manager, "get_media_source", AsyncMock(return_value="file"))
    await manager.show_message(
        bot, NewMessage(chat, text=title, media=photo, reply_markup=keys), None
    )
    sent = bot.send_photo.await_args.kwargs
    assert sent["caption"] is None and sent["reply_markup"] == keys
    await manager.show_message(bot, NewMessage(chat, text=title, reply_markup=keys), None)
    assert bot.send_message.await_args.kwargs["text"] == title
