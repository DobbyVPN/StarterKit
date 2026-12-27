"""Private, owner-managed access. The sales routers are absent from this dispatcher."""

import os
from html import escape

from aiogram import Bot, Router
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.types import CallbackQuery, CopyTextButton, InlineKeyboardMarkup, Message
from aiogram.types import InlineKeyboardButton as Button
from dishka import FromDishka
from redis.asyncio import Redis
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from src.application.common.dao import SettingsDao, SubscriptionDao
from src.application.dto import TelegramUserDto
from src.application.use_cases.settings.commands.notifications import ToggleNotification
from src.core.config import AppConfig
from src.core.enums import Role, SystemNotificationType
from src.core.seller import owner_only, requests_enabled
from src.core.utils.converters import days_to_datetime
from src.infrastructure.database.models import User
from src.infrastructure.dobby.config import DobbyConfig
from src.infrastructure.dobby.downloads import AndroidDownloadLink
from src.infrastructure.dobby.live_links import LiveLinkStore, key_ready
from src.infrastructure.dobby.manual import (
    AccessError,
    create_account,
    decide,
    recipient_filter,
    state,
)
from src.telegram.monitor_panels import allowed, load_panel

router = Router(name=__name__)
View = tuple[str, list[Button]]


def button(label: str, action: str) -> Button:
    return Button(text=label, callback_data=action)


def keyboard(rows: list[Button]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[b] for b in rows])


def duration(days: int) -> str:
    return f"{days} дн." if days else "Бессрочно"


async def customer(
    db: AsyncSession, subs: SubscriptionDao, live: LiveLinkStore, uid: int, support: str
) -> View:
    current, revision = await state(db, uid)
    sub = await subs.get_current(uid)
    rows = []
    title = escape(os.getenv("BOT_BRAND_NAME", "VPN"))
    body = "Доступ предоставляет администратор."
    if sub and sub.is_active:
        until = (
            "бессрочно"
            if sub.expire_at.year >= days_to_datetime(0).year
            else sub.expire_at.strftime("до %d.%m.%Y %H:%M UTC")
        )
        body = f"✅ Доступ открыт {until}."
        if await key_ready(sub.url, live):
            body += "\nСкопируйте ключ и вставьте его в приложение."
            if len(sub.url) <= 256:
                rows.append(Button(text="Скопировать ключ", copy_text=CopyTextButton(text=sub.url)))
            else:
                body += f"\n<code>{escape(sub.url)}</code>"
        else:
            body += "\nГотовим ключ. Бот сообщит, когда он будет готов."
    elif current == "pending" and requests_enabled():
        body = "🕓 Заявка у администратора. Бот сообщит о решении."
    else:
        if current == "denied":
            body = "Заявка отклонена. Если возник вопрос, напишите в поддержку."
        if requests_enabled():
            rows.append(button("👤 Запросить доступ", f"request:{revision}"))
        else:
            body += " Обратитесь в поддержку."
    rows.extend(
        [
            button("📥 Скачать приложение", "apps"),
            Button(text="🎧 Поддержка", url=f"https://t.me/{support.lstrip('@')}"),
            button("🔄 Обновить", "me"),
        ]
    )
    return f"<b>{title}</b>\n\n{body}", rows


async def directory(db: AsyncSession, pending: bool, offset: int) -> View:
    clause = " AND a.state='pending'" if pending else ""
    rows = (
        await db.execute(
            text(
                """SELECT COALESCE(CAST(u.telegram_id AS TEXT),'m'||u.id),u.name FROM users u
        LEFT JOIN manual_access a ON u.id=a.user_id
        WHERE (u.telegram_id IS NOT NULL OR u.auth_type='manual')
        AND (NOT :private OR u.auth_type='manual'
                    OR u.current_subscription_id IS NOT NULL)"""
                + clause
                + " ORDER BY u.id DESC LIMIT 9 OFFSET :offset"
            ),
            {"offset": offset, "private": owner_only()},
        )
    ).all()
    buttons = [button(f"{name[:22]} — {tid}", f"person:{tid}") for tid, name in rows[:8]]
    page = "pending" if pending else "users"
    if offset:
        buttons.append(button("← Предыдущие", f"{page}:{offset - 8}"))
    if len(rows) > 8:
        buttons.append(button("Следующие →", f"{page}:{offset + 8}"))
    title = "📩 Заявки" if pending else "👥 Пользователи"
    return title + ("\nВыберите пользователя." if rows else "\nСписок пуст."), buttons


async def person(db: AsyncSession, subs: SubscriptionDao, tid: str, live: LiveLinkStore) -> View:
    record = await db.scalar(select(User).where(recipient_filter(tid)))
    if not record:
        raise AccessError("Пользователь не найден.")
    local = record.telegram_id is None
    status, rev = await state(db, record.id)
    sub = await subs.get_current(record.id)
    title = f"<b>{escape(record.name)}</b>\n<code>{tid}</code>"
    if local:
        title += " (без Telegram)"
    prefix = f"confirm:{tid}:{rev}:"
    grant = "Выдать"
    rows = []
    if sub and sub.is_active:
        grant = "Продлить на"
        unlimited = sub.expire_at.year >= days_to_datetime(0).year
        title += (
            "\nБессрочный доступ"
            if unlimited
            else "\nДоступ до " + sub.expire_at.strftime("%d.%m.%Y")
        )
        if local or owner_only():
            if await key_ready(sub.url, live):
                title += "\nКлюч готов. Передайте его пользователю лично."
                if len(sub.url) <= 256:
                    rows.append(
                        Button(text="📋 Скопировать ключ", copy_text=CopyTextButton(text=sub.url))
                    )
                else:
                    title += f"\n<code>{escape(sub.url)}</code>"
            else:
                title += "\nГотовим ключ. Обновите карточку через минуту."
                rows.append(button("🔄 Проверить готовность", f"person:{tid}"))
        rows.append(button("Отключить доступ", prefix + "revoke"))
        if unlimited:
            return title, rows
    else:
        title += "\nДоступ не активен."
    if status == "revoked" and not (sub and sub.is_active):
        title += "\nОтключение на VPN-сервере вступит в силу после синхронизации."
    if status == "pending" and requests_enabled():
        rows.append(button("Отклонить заявку", prefix + "deny"))
    rows.extend(
        button(f"{grant} {duration(n)}" if n else "Бессрочный доступ", prefix + str(n))
        for n in (30, 90, 0)
    )
    return title + f"\nДругой срок в днях — <code>/grant {tid} 45</code>", rows


def confirm(tid: str, rev: int, action: str, name: str, *, active: bool) -> View:
    verb = {"deny": "Отклонить заявку", "revoke": "Отключить доступ"}.get(action)
    if not verb:
        if not action.isascii() or not action.isdigit() or not 0 <= int(action) <= 3650:
            raise AccessError("Укажите число дней от 1 до 3650 или 0 для бессрочного доступа.")
        days = int(action)
        if days:
            verb = ("Продлить доступ на " if active else "Выдать доступ на ") + duration(days)
        else:
            verb = "Сделать доступ бессрочным" if active else "Выдать бессрочный доступ"
    return f"{verb}\n{escape(name)}\n<code>{tid}</code>\nПодтвердить действие?", [
        button("Подтвердить", f"apply:{tid}:{rev}:{action}"),
        button("Отмена", f"person:{tid}"),
    ]


async def notify(bot: Bot, recipient: int, body: str, action: str) -> str:
    try:
        await bot.send_message(recipient, body, reply_markup=keyboard([button("Открыть", action)]))
    except TelegramAPIError:
        return "\nУведомление не доставлено. Решение сохранено."
    return ""


async def owner_page(  # noqa: C901
    parts: list[str],
    db: AsyncSession,
    subs: SubscriptionDao,
    cfg: DobbyConfig,
    owner: int,
    bot: Bot,
    redis: Redis,
    live: LiveLinkStore,
) -> View:
    match parts:
        case ["add"]:
            return (
                "<b>Новый пользователь без Telegram</b>\nОтправьте команду с именем, например "
                "<code>/add Иван из отдела продаж</code>. Затем выберите срок доступа."
            ), []
        case ["add", *words]:
            ref = await create_account(db, owner, owner, " ".join(words))
            return await person(db, subs, ref, live)
        case ["users" | "pending" as page, index]:
            if page == "pending" and not requests_enabled():
                raise PermissionError
            if not index.isdecimal() or len(index) > 8:
                raise PermissionError
            return await directory(db, page == "pending", int(index))
        case ["person", target]:
            return await person(db, subs, target, live)
        case ["grant", target, days] | ["confirm", target, _, days]:
            record = await db.scalar(select(User).where(recipient_filter(target)))
            if record is None:
                raise AccessError("Пользователь не найден.")
            rev = (await state(db, record.id))[1]
            if parts[0] == "confirm" and int(parts[2]) != rev:
                raise AccessError("Карточка устарела. Обновите список.")
            current = await subs.get_current(record.id)
            return confirm(
                target, rev, days, record.name, active=bool(current and current.is_active)
            )
        case ["apply", target, revision, action] if action != "request":
            await decide(db, subs, cfg, owner, owner, target, int(revision), action)
            if target.startswith("m") or owner_only():
                return await person(db, subs, target, live)
            tid = int(target)
            note = {"deny": "Заявка отклонена.", "revoke": "Администратор отключил доступ."}.get(
                action, "Доступ одобрен. Откройте бот, чтобы проверить готовность ключа."
            )
            warning = await notify(bot, tid, note, "me")
            return "✅ Решение сохранено." + warning, [button("К пользователю", f"person:{tid}")]
        case _:
            counts = (
                await db.execute(
                    text("""SELECT count(*), count(*) FILTER (
                WHERE s.status='ACTIVE' AND s.expire_at>CURRENT_TIMESTAMP AND NOT u.is_blocked)
                FROM users u LEFT JOIN subscriptions s ON s.id=u.current_subscription_id
                WHERE (u.telegram_id IS NOT NULL OR u.auth_type='manual')
                AND (NOT :private OR u.auth_type='manual'
                    OR u.current_subscription_id IS NOT NULL)"""),
                    {"private": owner_only()},
                )
            ).one()
            rows = [button("➕ Добавить без Telegram", "add"), button("👥 Пользователи", "users:0")]
            if requests_enabled():
                rows.append(button("📩 Заявки", "pending:0"))
            if os.getenv("DOBBY_MONITOR_ENABLED") == "1":
                rows.append(button("📡 Мониторинг", "monitor"))
            return (
                f"<b>Управление доступом</b>\n"
                f"Пользователей — {counts[0]}\nАктивных доступов — {counts[1]}",
                rows if owner_only() else rows + [button("Мой доступ", "me")],
            )


@router.message()
@router.callback_query()
async def handle(  # noqa: C901
    event: Message | CallbackQuery,
    user: TelegramUserDto,
    bot: Bot,
    config: FromDishka[AppConfig],
    db: FromDishka[AsyncSession],
    subs: FromDishka[SubscriptionDao],
    cfg: FromDishka[DobbyConfig],
    live: FromDishka[LiveLinkStore],
    redis: FromDishka[Redis],
    android: FromDishka[AndroidDownloadLink],
    settings: FromDishka[SettingsDao],
    toggle: FromDishka[ToggleNotification],
) -> None:
    message = event.message if isinstance(event, CallbackQuery) else event
    sender = event.from_user
    if (
        not isinstance(message, Message)
        or message.chat.type != "private"
        or not sender
        or sender.id != message.chat.id
        or user.telegram_id != sender.id
    ):
        return
    owner = config.bot.owner_id
    admin = sender.id == owner and user.role == Role.OWNER
    if owner_only() and not admin:
        return
    if isinstance(event, CallbackQuery):
        await event.answer()
        parts = (event.data or "").split(":")
    else:
        parts = (event.text or "").lstrip("/").split()
        if parts and parts[0] not in ("add", "grant", "start", "status", "monitor", "help"):
            parts = ["start"]
    if admin and len(parts) == 1 and allowed(parts[0]):
        panel = await load_panel(redis, bot.id, owner)
        content, keys = panel.render(parts[0], manual=True)
        if isinstance(event, CallbackQuery):
            try:
                await message.edit_text(content, reply_markup=keys, parse_mode="HTML")
            except TelegramBadRequest as exc:
                if "message is not modified" not in str(exc):
                    raise
        else:
            await message.answer(
                content, reply_markup=keys, parse_mode="HTML", protect_content=True
            )
        return
    try:
        if owner_only() and parts and parts[0] in ("apps", "me", "request"):
            raise PermissionError
        if parts == ["apps"]:
            body = "Установите приложение и вставьте в него ключ."
            rows = [
                Button(text=k, url=v)
                for k, v in [
                    ("Android", await android.get()),
                    ("iOS", cfg.download_url_ios),
                    ("Windows", cfg.download_url_windows),
                    ("macOS", cfg.download_url_macos),
                ]
            ]
        elif parts and parts[0] == "request" and len(parts) == 2:
            await decide(db, subs, cfg, owner, sender.id, sender.id, int(parts[1]), "request")
            warning = await notify(
                bot, owner, f"📩 Новая заявка — {sender.id}", f"person:{sender.id}"
            )
            body, rows = "Заявка сохранена." + warning, [button("Мой доступ", "me")]
        elif not admin or parts == ["me"]:
            body, rows = await customer(
                db, subs, live, user.id, config.bot.support_username.get_secret_value()
            )
        else:
            if parts == ["updates"]:
                await toggle(user, SystemNotificationType.BOT_UPDATE)
                parts = ["start"]
            body, rows = await owner_page(parts, db, subs, cfg, owner, bot, redis, live)
            if parts == ["start"]:
                enabled = (await settings.get()).notifications.is_enabled(
                    SystemNotificationType.BOT_UPDATE
                )
                label = "вкл" if enabled else "выкл"
                rows.append(button(f"Уведомления о версиях StarterKit — {label}", "updates"))
    except (ValueError, PermissionError) as error:
        body, rows = (
            escape(str(error)) if isinstance(error, AccessError) else "Действие недоступно.",
            [],
        )
    if admin and parts and parts[0] in ("person", "apply", "add"):
        rows.append(button("👥 К списку", "users:0"))
    if admin and parts != ["start"]:
        rows.append(button("← Управление", "start"))
    elif not admin and (parts == ["apps"] or not rows):
        rows.append(button("← Назад", "me"))
    markup = keyboard(rows) if rows else None
    if isinstance(event, CallbackQuery):
        try:
            await message.edit_text(body, reply_markup=markup)
        except TelegramBadRequest as exc:
            if "message is not modified" not in str(exc):
                await message.answer(body, reply_markup=markup)
    else:
        await message.answer(body, reply_markup=markup)
