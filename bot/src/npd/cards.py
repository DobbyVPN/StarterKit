"""Private receipt archive and short-lived bindings for Telegram success cards."""

import asyncio
import fcntl
import json
import re
import sqlite3
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AsyncExitStack, asynccontextmanager, closing
from decimal import Decimal
from typing import Any
from uuid import UUID

from aiogram.exceptions import TelegramBadRequest
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from aiogram_dialog.api.entities import OldMessage
from aiogram_dialog.api.internal import FakeChat
from cryptography.fernet import Fernet

from src.core.branding import ICONS
from src.core.config import AppConfig

from . import ledger

LINK = re.compile(r"https://lknpd\.nalog\.ru/api/v1/receipt/[0-9]{12}/[a-zA-Z0-9_-]{6,64}/print")
MARKER = re.compile(r"npdwait:([a-f0-9]{32})$")


def currency(value: Any) -> str:
    return f"{Decimal(value):,.2f}".replace(",", " ").replace(".", ",").removesuffix(",00") + " ₽"


def receipt_button(amount: Any, link: str) -> InlineKeyboardButton:
    if not LINK.fullmatch(link):
        raise ValueError("Invalid receipt reference")
    return InlineKeyboardButton(
        text="Посмотреть чек — " + currency(amount),
        url=link,
        icon_custom_emoji_id=ICONS.get("store"),
    )


def cipher() -> Fernet:
    return Fernet(AppConfig.get().crypt_key.get_secret_value().encode())


def seal(*values: Any) -> bytes:
    return cipher().encrypt(json.dumps(values).encode())


def unseal(blob: bytes) -> list[Any]:
    items = json.loads(cipher().decrypt(blob))
    if not isinstance(items, list):
        raise ValueError
    return items


def archive(db: sqlite3.Connection, key: str, chat: int, link: str) -> None:
    if not LINK.fullmatch(link):
        raise ValueError
    with db:
        db.execute(
            "INSERT OR REPLACE INTO archive VALUES(?,?,?)", (key, chat, seal(key, chat, link))
        )


def previous(db: sqlite3.Connection, key: str, chat: int) -> str | None:
    row = db.execute("SELECT payload FROM archive WHERE payment=?", (key,)).fetchone()
    if row:
        ref, recipient, link = unseal(row[0])
        if ref == key and chat == recipient and isinstance(link, str) and LINK.fullmatch(link):
            return link
    return None


def marker(markup: Any) -> tuple[str, list[InlineKeyboardButton], int] | None:
    if isinstance(markup, InlineKeyboardMarkup):
        for row in markup.inline_keyboard:
            for index, button in enumerate(row):
                match = MARKER.search(button.callback_data or "")
                if match:
                    return str(UUID(match[1])), row, index
    return None


@asynccontextmanager
async def serial(chat: int) -> AsyncIterator[None]:
    # Shared local directory across bot and workers. A navigation cannot race a keyboard edit.
    with (ledger.ROOT / f"card-{chat % 97}.lock").open("a") as lock:
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                await asyncio.sleep(0.025)
        yield


def personal(chat: Any) -> bool:
    # Background redirects use FakeChat with an empty type and the buyer's positive ID.
    return chat.id > 0 and (
        chat.type == "private" or (isinstance(chat, FakeChat) and chat.type == "")
    )


async def show(
    send: Callable[..., Awaitable[OldMessage]], bot: Any, message: Any, old: OldMessage | None
) -> OldMessage:
    chat = message.chat.id
    if not ledger.enabled() or not personal(message.chat):
        return await send(bot, message, old)
    async with AsyncExitStack() as stack:
        try:
            db = stack.enter_context(closing(ledger.connect()))
            await stack.enter_async_context(serial(chat))
            with db:
                db.execute("DELETE FROM cards WHERE chat=? OR expiry<?", (chat, time.time()))
            mark = marker(message.reply_markup)
            if mark:
                key, row, i = mark
                job = db.execute("SELECT state,amount FROM jobs WHERE payment=?", (key,)).fetchone()
                if job and job["state"] == "sent" and (link := previous(db, key, chat)):
                    row[i] = receipt_button(job["amount"], link)
                    mark = None
        except Exception:
            return await send(bot, message, old)
        result = await send(bot, message, old)
        if mark and result and result.chat.id == chat:
            try:
                payload = seal(
                    key,
                    chat,
                    result.message_id,
                    message.reply_markup.model_dump_json(exclude_none=True),
                )
                with db:
                    db.execute(
                        "INSERT OR REPLACE INTO cards VALUES(?,?,?,?)",
                        (chat, key, payload, time.time() + 600),
                    )
            except Exception:
                pass  # The worker falls back to a private message.
        return result


async def deliver_card(db: sqlite3.Connection, bot: Any, chat: int, key: str, button: Any) -> bool:
    async with serial(chat):
        entry = db.execute(
            "SELECT payload FROM cards WHERE chat=? AND payment=? AND expiry>?",
            (chat, key, time.time()),
        ).fetchone()
        if entry:
            ref, recipient, mid, raw = unseal(entry[0])
            markup = InlineKeyboardMarkup.model_validate_json(raw)
            match = marker(markup)
            if ref == key and recipient == chat and match and match[0] == key:
                match[1][match[2]] = button
                try:
                    await bot.edit_message_reply_markup(
                        chat_id=chat, message_id=mid, reply_markup=markup
                    )
                except TelegramBadRequest as exc:
                    if "message is not modified" not in exc.message.lower():
                        return False
                return True
        return False
