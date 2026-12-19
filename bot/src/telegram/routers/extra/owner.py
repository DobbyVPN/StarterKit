"""Private seller shortcuts. Reuse the existing access and receipt controls."""

import asyncio
import os
import sqlite3
from contextlib import closing
from html import escape

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandObject
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from aiogram_dialog import DialogManager, ShowMode, StartMode
from dishka import FromDishka
from redis.asyncio import Redis

from src.application.common.dao import SettingsDao
from src.application.dto import TelegramUserDto
from src.core.branding import ICONS
from src.core.config import AppConfig
from src.core.enums import Role
from src.core.utils.time import datetime_now
from src.infrastructure.dobby.admin import AdminSummaryService, format_amounts
from src.monitoring.route import activation, approval_key, configured, owner_request
from src.monitoring.status import status_key
from src.npd import ledger
from src.telegram.receipts import icon, problem
from src.telegram.states import DashboardAccess, Receipts

router = Router(name=__name__)


def private_owner(message: Message, sender: int, user: TelegramUserDto, owner: int) -> bool:
    return owner_request(
        owner,
        sender,
        message.chat.id,
        message.chat.type == "private",
        user.role == Role.OWNER and user.telegram_id == owner,
    )


def button(action: str, title: str, role: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(
        text=title, icon_custom_emoji_id=ICONS.get(role), callback_data=f"owner:{action}"
    )


def receipt_status() -> str:
    try:
        with closing(ledger.connect()) as db:
            paused, _, _ = ledger.control(db)
            issues = sum(
                problem(r)
                for r in db.execute(
                    "SELECT state, notified FROM jobs "
                    "WHERE state NOT IN ('sent','resolved','sandbox')"
                )
            )
        mode = "на паузе" if paused else "модуль подключён"
        return f"{mode}, требуют проверки — {issues}"
    except (sqlite3.Error, ValueError):
        return "нет данных о чеках"


async def monitor_status(redis: Redis, bot_id: int, owner: int) -> str:
    if os.getenv("DOBBY_MONITOR_ENABLED") != "1":
        return "Модуль отключён"
    try:
        plan = configured(owner, bot_id)
        session = activation(plan, await redis.get(approval_key(bot_id)))
        if session is None:
            return "Уведомления отключены. Для подключения используйте /monitor_on с ID группы."
        data = await redis.get(status_key(plan, session))
        if not data:
            return "Маршрут подтверждён. Свежей сводки пока нет."
        return escape(data.decode() if isinstance(data, bytes) else data)
    except Exception:
        return "Не удалось получить состояние мониторинга"


async def show(
    message: Message,
    page: str,
    manager: DialogManager,
    bot: Bot,
    config: AppConfig,
    redis: Redis,
    summary: AdminSummaryService,
    settings: SettingsDao,
    edit: bool,
) -> None:
    if page in ("access", "receipts"):
        if page == "receipts" and not ledger.enabled():
            await message.answer("Модуль чеков отключён.")
            return
        await manager.start(
            state=DashboardAccess.MAIN if page == "access" else Receipts.ADMIN,
            mode=StartMode.RESET_STACK,
            show_mode=ShowMode.SEND,
        )
        return
    lines = []
    links = []
    if page == "status":
        report = await summary.get(datetime_now())
        access = (await settings.get()).access
        lines = [
            f"<b>{icon('stats', '📊')} Сводка за сегодня</b>",
            f"{icon('pay', '💳')} Продаж — {report.sales_today} на "
            f"{format_amounts(report.revenue_today)}",
            f"{icon('users', '👥')} Активных подписок — {report.active}",
            "",
            f"{icon('settings', '⚙️')} Витрина {'включена' if access.storefront else 'выключена'}",
            "Платежи разрешены"
            if access.payments_allowed and not access.storefront
            else "Платежи закрыты",
            "Регистрация открыта"
            if access.registration_allowed and not access.storefront
            else "Регистрация закрыта",
        ]
    if page == "monitor" or os.getenv("DOBBY_MONITOR_ENABLED") == "1":
        status = await monitor_status(redis, bot.id, config.bot.owner_id)
        lines.append(f"\n<b>{icon('net', '🌐')} Мониторинг</b>\n<blockquote>{status}</blockquote>")
        if page == "status":
            links.append(button("monitor", "Мониторинг", "net"))
        else:
            lines.append("Отключить уведомления — /monitor_off")
    if page == "status" and ledger.enabled():
        state = await asyncio.to_thread(receipt_status)
        lines.append(f"{icon('store', '🧾')} Чеки — {state}")
        links.append(button("receipts", "Чеки", "store"))
    actions = [button(page, "Обновить", "refresh")]
    if page == "status":
        actions.append(button("access", "Доступ", "settings"))
    else:
        actions.append(button("status", "Сводка", "stats"))
    keyboard = InlineKeyboardMarkup(inline_keyboard=[links, actions] if links else [actions])
    text = "\n".join(lines).strip()
    await render(message, text, keyboard, edit)


async def render(message: Message, text: str, keyboard: InlineKeyboardMarkup, edit: bool) -> None:
    if edit:
        try:
            await message.edit_text(text, reply_markup=keyboard, parse_mode="HTML")
        except TelegramBadRequest as exc:
            if "message is not modified" not in exc.message:
                raise
    else:
        await message.answer(text, reply_markup=keyboard, parse_mode="HTML", protect_content=True)


@router.message(Command("status", "monitor", "receipts", "access"))
async def shortcut(
    message: Message,
    command: CommandObject,
    user: TelegramUserDto,
    config: AppConfig,
    dialog_manager: DialogManager,
    bot: Bot,
    redis: FromDishka[Redis],
    summary: FromDishka[AdminSummaryService],
    settings: FromDishka[SettingsDao],
) -> None:
    if not message.from_user or not private_owner(
        message, message.from_user.id, user, config.bot.owner_id
    ):
        return
    await show(
        message, command.command, dialog_manager, bot, config, redis, summary, settings, False
    )


@router.callback_query(
    F.data.in_({"owner:status", "owner:access", "owner:monitor", "owner:receipts"})
)
async def navigate(
    callback: CallbackQuery,
    user: TelegramUserDto,
    config: AppConfig,
    dialog_manager: DialogManager,
    bot: Bot,
    redis: FromDishka[Redis],
    summary: FromDishka[AdminSummaryService],
    settings: FromDishka[SettingsDao],
) -> None:
    await callback.answer()
    message = callback.message
    if not isinstance(message, Message) or not private_owner(
        message, callback.from_user.id, user, config.bot.owner_id
    ):
        return
    page = (callback.data or "").removeprefix("owner:")
    await show(message, page, dialog_manager, bot, config, redis, summary, settings, True)
