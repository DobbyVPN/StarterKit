"""Private, opt-in NPD screens. Fiscal retries are deliberately unavailable here."""

import re
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from typing import Any
from uuid import UUID

from aiogram.types import InlineKeyboardButton, KeyboardButton
from aiogram_dialog import Dialog, StartMode
from aiogram_dialog.api.entities.events import EVENT_CONTEXT_KEY
from aiogram_dialog.widgets.kbd import Keyboard
from aiogram_dialog.widgets.text import Const, Format
from cryptography.fernet import InvalidToken

from src.core.branding import ICONS, personalize
from src.core.constants import CONFIG_KEY, USER_KEY
from src.core.enums import BannerName, Role
from src.npd import ledger
from src.npd.cards import currency, personal, previous
from src.npd.delivery import WARNINGS
from src.telegram.states import MainMenu, Receipts
from src.telegram.widgets import Banner, IgnoreUpdate
from src.telegram.widgets.kbd import Cancel, Start
from src.telegram.window import Window

MSK = timezone(timedelta(hours=3))
MONTHS = "Январь Февраль Март Апрель Май Июнь Июль Август Сентябрь Октябрь Ноябрь Декабрь".split()
LABELS = {
    "held": "На ручной сверке",
    "pending": "В очереди",
    "issuing": "Формируется",
    "lookup": "Сверяем с ФНС",
    "document": "Ждём готовности чека",
    "ready": "К отправке",
    "sending": "Отправляется",
    "sent": "Доставлен",
    "delivery": "Не доставлен",
    "refund": "Возврат",
    "unknown": "Сверить с ФНС",
    "resolved": "Проверен вручную",
    "auth": "Нет доступа",
    "invalid": "Ошибка проверки",
    "check": "Проверить оплату",
    "stale": "Время истекло",
}


def allowed(manager: Any, owner: bool) -> bool:
    if not ledger.enabled():
        return False
    data = manager.middleware_data
    user = data[USER_KEY]
    event = data.get(EVENT_CONTEXT_KEY)
    if not event or not event.chat or not personal(event.chat) or event.chat.id != user.telegram_id:
        return False
    if getattr(event, "user", None) and event.user.id != user.telegram_id:
        return False
    return not owner or (
        user.role == Role.OWNER and data[CONFIG_KEY].bot.owner_id == user.telegram_id
    )


def icon(name: str, fallback: str) -> str:
    return personalize(f"[[icon:{name}|{fallback}]]")


def entry(owner: bool) -> Start:
    return Start(
        text=Const(icon("store", "🧾") + (" Чеки и налоги" if owner else " Мои чеки")),
        id="tax" if owner else "my_receipts",
        state=Receipts.ADMIN if owner else Receipts.MINE,
        when=lambda data, widget, manager: allowed(manager, owner),
    )


def button(
    title: str,
    role: str,
    action: str | None = None,
    link: str | None = None,
    style: str | None = None,
) -> InlineKeyboardButton:
    return InlineKeyboardButton(
        text=title,
        icon_custom_emoji_id=ICONS.get(role),
        url=link,
        callback_data="rc:" + action if action else None,
        style=style,
    )


def month(dt: datetime) -> int:
    return dt.year * 12 + dt.month - 1


def stamp(r: sqlite3.Row) -> datetime:
    if r["paid"]:
        return datetime.fromisoformat(r["paid"]).astimezone(MSK)
    return datetime.fromtimestamp(r["changed"], MSK)


def problem(r: sqlite3.Row) -> bool:
    return r["state"] in WARNINGS and (r["state"] != "pending" or r["notified"])


def page_rows(
    rows: list[list[InlineKeyboardButton]], page: int
) -> list[list[InlineKeyboardButton]]:
    page = min(max(0, page), max(0, (len(rows) - 1) // 6))
    nav = []
    if page:
        nav.append(button("← Новее", "back", f"p{page - 1}"))
    if (page + 1) * 6 < len(rows):
        nav.append(button("Старее →", "clock", f"p{page + 1}"))
    return rows[page * 6 : page * 6 + 6] + ([nav] if nav else [])


def month_summary(rows: list[sqlite3.Row], selected: int) -> str:
    total = sum(
        (
            Decimal(r["amount"])
            for r in rows
            if r["paid"] and r["amount"] and r["state"] not in ("refund", "resolved")
        ),
        Decimal(0),
    )
    tax = (total * Decimal("0.04")).quantize(Decimal(".01"), rounding=ROUND_HALF_UP)
    sent = sum(r["state"] == "sent" for r in rows)
    problems = sum(map(problem, rows))
    pending = sum(
        r["state"] in ("pending", "issuing", "lookup", "document", "ready", "sending")
        and not problem(r)
        for r in rows
    )
    text = (
        f"<b>{MONTHS[selected % 12]} {selected // 12}</b>\n\n"
        f"{icon('pay', '💳')} Оплачено в боте — <b>{currency(total)}</b>\n"
        f"{icon('stats', '📊')} Налог ≈ <b>{currency(tax)}</b> (4%)\n\n"
        f"{icon('status_check', '✅')} Доставлено {sent} из {len(rows)}"
    )
    if problems:
        text += f"\n{icon('warn', '⚠️')} Требуют внимания — {problems}"
    if pending:
        text += f"\nВ обработке — {pending}"
    if any(r["state"] in ("refund", "resolved", "invalid", "check") for r in rows):
        text += "\nСуммы после возвратов и ручных сверок проверьте отдельно."
    return text


def overview(
    rows: list[sqlite3.Row], selected: int, now: int, first: int
) -> tuple[str, list[list[InlineKeyboardButton]]]:
    text = month_summary(rows, selected)
    problems = sum(map(problem, rows))
    nav = [button(MONTHS[(selected - 1) % 12], "back", "prev")] if selected > first else []
    if selected < now:
        nav.append(button(MONTHS[(selected + 1) % 12] + " →", "clock", "next"))
    else:
        nav.append(button(MONTHS[selected % 12], "clock", "refresh", style="success"))
    keys = [
        nav,
        [button("По месяцам", "stats", "months")],
        [button("История чеков", "store", "history")],
    ]
    if problems:
        keys.append([button(f"Требует внимания — {problems}", "warn", "issues", style="primary")])
    keys.append([button("Как рассчитан налог", "info", "tax")])
    return text, keys


def month_bounds(db: sqlite3.Connection) -> tuple[int, int]:
    now = month(datetime.now(MSK))
    first = min(
        now,
        month(
            datetime.fromisoformat(db.execute("SELECT since FROM config").fetchone()[0]).astimezone(
                MSK
            )
        ),
    )
    return first, now


def monthly_comparison(
    db: sqlite3.Connection, first: int, now: int, page: int
) -> tuple[str, list[list[InlineKeyboardButton]]]:
    page = min(max(page, 0), (now - first) // 3)
    latest = now - page * 3
    oldest = max(first, latest - 2)
    groups: dict[int, list[sqlite3.Row]] = {m: [] for m in range(latest, oldest - 1, -1)}
    for row in db.execute(
        "SELECT paid, changed, amount, state, notified FROM jobs WHERE state!='sandbox'"
    ):
        period = month(stamp(row))
        if period in groups:
            groups[period].append(row)
    body = "\n\n".join(month_summary(rows, period) for period, rows in groups.items())
    nav = []
    if page:
        nav.append(button("Новее", "back", f"p{page - 1}"))
    if oldest > first:
        nav.append(button("Старее", "clock", f"p{page + 1}"))
    return body, ([nav] if nav else []) + [[button("Назад", "back", "main")]]


def _monthly_rows(
    db: sqlite3.Connection, state: dict[str, Any], first: int, now: int
) -> tuple[list[sqlite3.Row], int]:
    selected = max(first, min(now, state.get("month", now)))
    rows = [
        r
        for r in db.execute("SELECT * FROM jobs WHERE state!='sandbox'")
        if month(stamp(r)) == selected
    ]
    rows.sort(key=stamp, reverse=True)
    return rows, selected


def _mode_banner(
    db: sqlite3.Connection, text: str, keys: list[list[InlineKeyboardButton]]
) -> tuple[str, list[list[InlineKeyboardButton]]]:
    paused, revision, _ = ledger.control(db)
    if paused:
        text = f"<b>Автовыдача остановлена</b>\n\n{text}"
        keys.append([button("Возобновить автовыдачу", "refresh", f"resume{revision}")])
    else:
        keys.append([button("Остановить автовыдачу", "warn", "pause", style="danger")])
    return text, keys


def admin_view(
    db: sqlite3.Connection, state: dict[str, Any]
) -> tuple[str, list[list[InlineKeyboardButton]]]:
    first, now = month_bounds(db)
    view = state.get("view", "main")
    if view == "months":
        return monthly_comparison(db, first, now, state.get("page", 0))
    rows, selected = _monthly_rows(db, state, first, now)
    if view == "main":
        state["month"] = selected
        text, keys = overview(rows, selected, now, first)
        return _mode_banner(db, text, keys)
    if view == "confirm":
        return (
            "<b>Возобновить автовыдачу?</b>\n\nТолько для новых оплат. "
            "Остановленные заказы останутся на ручной сверке. "
            "Разрешение на реальную выдачу эта кнопка не меняет.",
            [
                [
                    button(
                        "Да, возобновить",
                        "status_check",
                        f"confirm{state['revision']}",
                        style="success",
                    )
                ],
                [button("Оставить на паузе", "back", "main")],
            ],
        )
    back = [[button("Назад", "back", "main")]]
    if view == "tax":
        return (
            "<b>Предварительный расчёт</b>\n\nСумма подтверждённых оплат физлиц "
            "через ЮKassa в боте до вычета комиссии × 4%. "
            "Период определяется по времени Москвы. Возвраты и ручные сверки исключены. "
            "Бонус и другие доходы здесь не учтены.\n\nИтоговую сумму проверьте в «Моём налоге».",
            back,
        )
    if view == "detail":
        r = next((x for x in rows if x["payment"] == state.get("order")), None)
        if not r:
            return "Платёж не найден.", back
        status = r["state"]
        paid_at = stamp(r)
        text = (
            f"<b>{LABELS[status]}</b>\n\n"
            f"{icon('renew', '📅')} {paid_at:%d.%m.%Y}   "
            f"{icon('clock', '🕓')} {paid_at:%H:%M} МСК\n"
        )
        if r["amount"]:
            text += f"Подписка на {r['days']} дн. — <b>{currency(r['amount'])}</b>\n"
        text += f"Заказ — {UUID(r['payment']).hex[-8:].upper()}"
        keys = []
        if status == "delivery":
            text += "\n\nДоход зарегистрирован. Повторится только отправка чека покупателю."
            keys.append(
                [
                    button(
                        "Отправить чек ещё раз",
                        "store",
                        "retry" + UUID(r["payment"]).hex,
                        style="primary",
                    )
                ]
            )
        elif problem(r):
            text += "\n\n" + WARNINGS[status]
        return text, keys + [[button("Назад", "back", "list")]]
    return receipt_list(rows, selected, state, view == "issues")


def receipt_list(
    rows: list[sqlite3.Row], selected: int, state: dict[str, Any], issues: bool
) -> tuple[str, list[list[InlineKeyboardButton]]]:
    back = [[button("Назад", "back", "main")]]
    title = "Требуют внимания" if issues else "История чеков"
    items = [
        [
            button(
                f"{stamp(r):%d.%m} — "
                + (currency(r["amount"]) + " — " if r["amount"] else "")
                + LABELS[r["state"]],
                "warn" if problem(r) else "store",
                "d" + UUID(r["payment"]).hex,
            )
        ]
        for r in rows
        if not issues or problem(r)
    ]
    text = f"<b>{title}</b> — {MONTHS[selected % 12]} {selected // 12}"
    if not items:
        text += "\n\nНет записей за этот месяц."
    return text, page_rows(items, state.get("page", 0)) + back


def buyer_view(
    db: sqlite3.Connection, chat: int, page: int
) -> tuple[str, list[list[InlineKeyboardButton]]]:
    items = []
    rows = db.execute(
        """SELECT jobs.* FROM jobs JOIN archive USING(payment)
                       WHERE state IN ('sent','delivery') AND archive.chat=? ORDER BY paid DESC""",
        (chat,),
    )
    for r in rows:
        link = previous(db, r["payment"], chat)
        if link:
            items.append(
                [
                    button(
                        f"{stamp(r):%d.%m.%Y} — {r['days']} дн. — {currency(r['amount'])}",
                        "store",
                        link=link,
                    )
                ]
            )
    return "<b>Мои чеки</b>\n\n" + (
        "Выберите оплату." if items else "Здесь появятся чеки за ваши оплаты."
    ), page_rows(items, page)


async def receipt_data(dialog_manager: Any, **kwargs: dict[str, Any]) -> dict[str, Any]:
    owner = dialog_manager.current_context().state == Receipts.ADMIN
    if not allowed(dialog_manager, owner):
        return {"body": "Раздел недоступен.", "rows": [], "exit": True}
    state = dialog_manager.dialog_data
    try:
        with closing(ledger.connect()) as db:
            if owner:
                body, rows = admin_view(db, state)
                body = "<b>Чеки и налоги</b>\n\n" + body
            else:
                body, rows = buyer_view(
                    db, dialog_manager.middleware_data[USER_KEY].telegram_id, state.get("page", 0)
                )
    except (sqlite3.Error, InvalidToken, ValueError):
        return {"body": "История временно недоступна. Попробуйте позже.", "rows": [], "exit": True}
    return {"body": body, "rows": rows, "exit": not owner or state.get("view", "main") == "main"}


class Actions(Keyboard):
    async def _render_keyboard(
        self, data: Any, manager: Any
    ) -> list[list[InlineKeyboardButton | KeyboardButton]]:
        rows: list[list[InlineKeyboardButton | KeyboardButton]] = data["rows"]
        return rows

    async def _process_item_callback(
        self, callback: Any, data: str, dialog: Any, manager: Any
    ) -> bool:
        owner = manager.current_context().state == Receipts.ADMIN
        if not allowed(manager, owner):
            return True
        state = manager.dialog_data
        if data.startswith("p") and data[1:].isdigit():
            state["page"] = int(data[1:])
        elif not owner:
            return True
        elif data == "pause" or re.fullmatch(r"(?:resume|confirm)[0-9]{1,18}", data):
            return await self._set_mode(callback, data, manager)
        elif data in ("main", "history", "issues", "tax", "months"):
            state.update(view=data, page=0)
        elif data in ("prev", "next"):
            now = month(datetime.now(MSK))
            state.update(
                month=min(now, state.get("month", now) + (1 if data == "next" else -1)), page=0
            )
        elif data == "list":
            state["view"] = state.get("parent", "history")
        elif re.fullmatch(r"d[a-f0-9]{32}", data):
            state.update(parent=state.get("view"), view="detail", order=str(UUID(data[1:])))
        else:
            return await self._retry(callback, data, state)
        return True

    async def _retry(self, callback: Any, data: str, state: dict[str, Any]) -> bool:
        if (
            re.fullmatch(r"retry[a-f0-9]{32}", data)
            and state.get("view") == "detail"
            and data[5:] == state.get("order", "").replace("-", "")
        ):
            try:
                with closing(ledger.connect()) as db:
                    ok = ledger.change(db, state["order"], "delivery", "ready", attempts=0, due=0)
            except sqlite3.Error:
                await callback.answer("Очередь временно недоступна")
                return True
            await callback.answer("Чек поставлен в очередь" if ok else "Статус уже изменился")
        return True

    async def _set_mode(self, callback: Any, data: str, manager: Any) -> bool:
        state = manager.dialog_data
        if callback.from_user.id != manager.middleware_data[CONFIG_KEY].bot.owner_id:
            return True
        try:
            with closing(ledger.connect()) as db:
                if data == "pause":
                    ledger.set_pause(db, True)
                    message = (
                        "Автовыдача остановлена. Уже начатый запрос может завершиться. "
                        "Оплаты продолжаются."
                    )
                elif data.startswith("resume"):
                    paused, revision, _ = ledger.control(db)
                    if paused and data == f"resume{revision}":
                        state.update(view="confirm", revision=revision)
                        return True
                    message = "Кнопка устарела"
                elif (
                    state.get("view") == "confirm"
                    and data == f"confirm{state.get('revision')}"
                    and ledger.set_pause(db, False, state["revision"])
                ):
                    message = "Пауза снята только для новых оплат"
                else:
                    message = "Подтверждение устарело"
        except sqlite3.Error:
            await callback.answer("Не удалось изменить режим. Проверьте журнал.", show_alert=True)
            return True
        state.pop("revision", None)
        state.update(view="main", page=0)
        await callback.answer(message, show_alert=True)
        return True


def window(state: Any, screen: str) -> Window:
    return Window(
        Banner(BannerName.MENU, screen),
        Format("{body}"),
        Actions("rc"),
        Start(
            Const(icon("back", "⬅️") + " В главное меню"),
            id="leave",
            when="exit",
            state=MainMenu.MAIN,
            mode=StartMode.RESET_STACK,
        )
        if state == Receipts.ADMIN
        else Cancel(Const(icon("back", "⬅️") + " Назад"), id="leave", when="exit"),
        IgnoreUpdate(),
        state=state,
        getter=receipt_data,
    )


router = Dialog(window(Receipts.ADMIN, "receipts"), window(Receipts.MINE, "subscription"))


class Waiting(Keyboard):
    async def _render_keyboard(
        self, data: Any, manager: Any
    ) -> list[list[InlineKeyboardButton | KeyboardButton]]:
        if not data.get("receipt_id") or not allowed(manager, False):
            return []
        try:
            with closing(ledger.connect()) as db:
                row = db.execute(
                    "SELECT state FROM jobs WHERE payment=?", (str(UUID(str(data["receipt_id"]))),)
                ).fetchone()
                if (row and row[0] == "held") or (not row and ledger.control(db)[0]):
                    return []
        except (sqlite3.Error, ValueError):
            return []
        return [
            [
                InlineKeyboardButton(
                    text="Статус чека",
                    icon_custom_emoji_id=ICONS.get("clock"),
                    callback_data=self._item_callback_data(UUID(data["receipt_id"]).hex),
                )
            ]
        ]

    async def _process_item_callback(
        self, callback: Any, data: str, dialog: Any, manager: Any
    ) -> bool:
        notice = "Чек формируется. Когда он будет готов, здесь появится кнопка «Чек»."
        try:
            if (
                not allowed(manager, False)
                or callback.from_user.id != manager.middleware_data[USER_KEY].telegram_id
            ):
                await callback.answer()
                return True
            with closing(ledger.connect()) as db:
                row = db.execute(
                    "SELECT j.state FROM jobs j JOIN cards c ON c.payment=j.payment "
                    "WHERE c.chat=? AND j.payment=?",
                    (callback.from_user.id, str(UUID(data))),
                ).fetchone()
            if row and row[0] in ("lookup", "document"):
                notice = "Ждём чек от ФНС. Бот пришлёт его автоматически."
            elif row and row[0] in WARNINGS and row[0] != "pending":
                notice = "Чек задерживается. Обратитесь в поддержку. Повторно платить не нужно."
            elif row and row[0] == "sent":
                notice = "Чек доступен в разделе «Мои чеки»."
            elif not row:
                notice = "Проверьте раздел «Мои чеки». Если чека нет, обратитесь в поддержку."
        except (sqlite3.Error, ValueError):
            notice = "Не удалось проверить чек. Повторно платить не нужно."
        await callback.answer(notice, show_alert=True)
        return True
