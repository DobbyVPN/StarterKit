import sqlite3
import time
from decimal import Decimal
from typing import Any
from uuid import UUID

from aiogram.types import InlineKeyboardMarkup

from src.core.enums import Currency, PaymentGatewayType, TransactionStatus

from .cards import archive, deliver_card, receipt_button
from .ledger import change, enabled, record, refund, verify

WARNINGS = {
    "held": "Заказ остановлен из-за паузы автовыдачи. Сверьте платёж и оформите чек вручную.",
    "invalid": "Данные платежа не совпали. Проверьте сумму, магазин и время.",
    "auth": "Нет доступа к налоговому кабинету. Чек не отправлялся в ФНС.",
    "unknown": "Результат неизвестен. Автоповтора не будет. Сначала сверьте чек в «Моём налоге».",
    "stale": "Превышено время ожидания. Проверьте чек вручную.",
    "refund": "Возврат. Сверьте сумму и скорректируйте чек вручную.",
    "delivery": "Чек сформирован. Не удалось передать его покупателю.",
    "check": "Не удалось сверить платёж с ЮKassa. Проверьте вручную.",
    "pending": "Нет ответа от сервиса выдачи чеков.",
}


def eligible(tx: Any) -> bool:
    return (
        tx
        and tx.gateway_type == PaymentGatewayType.YOOKASSA
        and tx.currency == Currency.RUB
        and not tx.is_test
        and tx.pricing.final_amount > 0
        and tx.status
        in (TransactionStatus.COMPLETED, TransactionStatus.FAILED, TransactionStatus.REFUNDED)
    )


async def collect(db: sqlite3.Connection, tx: Any, fetch: Any) -> None:
    if not eligible(tx):
        return
    key = str(tx.payment_id)
    if tx.status == TransactionStatus.REFUNDED:
        refund(db, key)
        return
    if db.execute("SELECT 1 FROM jobs WHERE payment=?", (key,)).fetchone():
        return
    try:
        data = await fetch(tx.payment_id)
    except Exception:
        record(db, key, "check")
        return
    verify(db, tx, data)


async def deliver(
    db: sqlite3.Connection, row: sqlite3.Row, transactions: Any, users: Any, bot: Any
) -> None:
    key = row["payment"]
    if not change(db, key, "ready", "sending"):
        return
    try:
        tx = await transactions.get_by_payment_id(UUID(key))
        if tx and tx.status == TransactionStatus.REFUNDED:
            refund(db, key)
            return
        if not eligible(tx) or tx.pricing.final_amount != Decimal(row["amount"]):
            raise ValueError
        user = await users.get_by_id(tx.user_id)
        if not user or user.id != tx.user_id or not user.telegram_id or user.telegram_id <= 0:
            raise ValueError
        link = row["receipt"]
        button = receipt_button(row["amount"], link)
        if enabled():
            archive(db, key, user.telegram_id, link)
        if not enabled() or not await deliver_card(db, bot, user.telegram_id, key, button):
            await bot.send_message(
                chat_id=user.telegram_id,
                text=f"Чек за подписку — {row['amount']} ₽",
                parse_mode=None,
                protect_content=True,
                reply_markup=InlineKeyboardMarkup(inline_keyboard=[[button]]),
            )
    except Exception:
        attempts = row["attempts"] + 1
        change(
            db,
            key,
            "sending",
            "ready" if attempts < 3 else "delivery",
            attempts=attempts,
            due=time.time() + 60,
        )
    else:
        change(db, key, "sending", "sent", receipt=None, checked=time.time())
        with db:
            db.execute("DELETE FROM cards WHERE payment=?", (key,))


async def flush(
    db: sqlite3.Connection, transactions: Any, users: Any, bot: Any, owner: int
) -> None:
    now = time.time()
    with db:
        db.execute("DELETE FROM cards WHERE expiry<=?", (now,))
        db.execute(
            """UPDATE jobs SET state=CASE state WHEN 'issuing' THEN 'unknown'
                    ELSE 'delivery' END,notified=0
                    WHERE state IN ('issuing','sending') AND changed<?""",
            (now - 120,),
        )
    for row in db.execute("SELECT * FROM jobs WHERE state='ready' AND due<=?", (now,)).fetchall():
        await deliver(db, row, transactions, users, bot)
    await notify_owner(db, bot, owner)


async def notify_owner(db: sqlite3.Connection, bot: Any, owner: int) -> None:
    now = time.time()
    if type(owner) is not int or owner <= 0:
        return
    for row in db.execute(
        """SELECT * FROM jobs WHERE notified BETWEEN ? AND 0 AND state NOT IN
           ('sent','sandbox','resolved')""",
        (-int(now),),
    ).fetchall():
        state, key = row["state"], row["payment"]
        if state not in WARNINGS or (state == "pending" and row["changed"] > now - 60):
            continue
        # Lease recovers after a crash between claiming and sending the alert.
        lease = -int(now + 180)
        with db:
            if not db.execute(
                "UPDATE jobs SET notified=? WHERE payment=? AND state=? AND notified=?",
                (lease, key, state, row["notified"]),
            ).rowcount:
                continue
        try:
            await bot.send_message(
                chat_id=owner,
                parse_mode=None,
                protect_content=True,
                text=(
                    f"Чеки и налоги — Заказ {UUID(key).hex[-8:].upper()}\n"
                    f"{WARNINGS[state]}\nАдминка → Чеки и налоги → Требуют внимания"
                ),
            )
        except Exception:
            result = 0
        else:
            result = 1
        with db:
            db.execute(
                "UPDATE jobs SET notified=? WHERE payment=? AND state=? AND notified=?",
                (result, key, state, lease),
            )
