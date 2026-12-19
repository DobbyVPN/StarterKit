"""Optional Telegram side of NPD receipts. This process has no tax credentials."""

import asyncio
import os
import sqlite3
import time
from contextlib import closing
from datetime import datetime
from typing import Any
from uuid import UUID

from aiogram import Bot
from dishka.integrations.taskiq import FromDishka, inject
from loguru import logger
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.application.common.dao import TransactionDao, UserDao
from src.application.use_cases.gateways.queries.providers import GetPaymentGatewayInstance
from src.core.config import AppConfig
from src.core.enums import Currency, PaymentGatewayType, TransactionStatus
from src.infrastructure.database.models import Transaction
from src.infrastructure.taskiq.broker import broker
from src.infrastructure.taskiq.schedules import PERIODIC
from src.npd.browser_worker import browser_step
from src.npd.delivery import collect, flush
from src.npd.ledger import connect, enabled, refund, verify
from src.npd.recovery import follow_up


async def process(
    db: sqlite3.Connection,
    session: Any,
    transactions: Any,
    users: Any,
    gateways: Any,
    bot: Any,
    owner: int,
    payment: Any,
) -> None:
    shop, since = db.execute("SELECT shop,since FROM config").fetchone()
    gateway = None

    async def fetch(key: UUID) -> Any:
        nonlocal gateway
        if not gateway:
            gateway = await gateways.system(PaymentGatewayType.YOOKASSA)
        if str(gateway.data.settings.shop_id) != shop:
            raise ValueError
        return await gateway.receipt_payment(key)

    await _collect_orders(db, session, transactions, since, payment, fetch)
    if (
        os.getenv("NPD_BRIDGE") == "browser"
        and os.getenv("NPD_BROWSER_RELEASE") == "confirmed"
        and db.execute("SELECT 1 FROM jobs WHERE state='pending'").fetchone()
    ):
        gateway = gateway or await gateways.system(PaymentGatewayType.YOOKASSA)
        await browser_step(db, transactions, gateway)
    if db.execute(
        "SELECT 1 FROM jobs WHERE state IN ('lookup','document') AND due<=?", (time.time(),)
    ).fetchone():
        gateway = gateway or await gateways.system(PaymentGatewayType.YOOKASSA)
        await follow_up(db, transactions, gateway, os.getenv("NPD_BRIDGE", "off"))
    if payment:
        await _wait_for_card(db, payment)
    await flush(db, transactions, users, bot, owner)
    if not payment:
        await _refunds(db, transactions, fetch)


async def _wait_for_card(db: sqlite3.Connection, payment: str) -> None:
    for _ in range(10):
        row = db.execute("SELECT state FROM jobs WHERE payment=?", (payment,)).fetchone()
        # The issuer may finish before the success dialog opens.
        if (
            row
            and row[0] == "ready"
            and not db.execute("SELECT 1 FROM cards WHERE payment=?", (payment,)).fetchone()
        ):
            await asyncio.sleep(0.5)
            continue
        if not row or row[0] not in ("pending", "issuing"):
            break
        await asyncio.sleep(1)


async def _collect_orders(
    db: sqlite3.Connection, session: Any, transactions: Any, since: Any, payment: Any, fetch: Any
) -> None:
    stmt = select(Transaction.payment_id, Transaction.status).where(
        Transaction.gateway_type == PaymentGatewayType.YOOKASSA,
        Transaction.currency == Currency.RUB,
        Transaction.is_test.is_(False),
        Transaction.created_at >= datetime.fromisoformat(since),
        Transaction.status.in_(
            [TransactionStatus.COMPLETED, TransactionStatus.FAILED, TransactionStatus.REFUNDED]
        ),
    )
    if payment:
        stmt = stmt.where(Transaction.payment_id == UUID(payment))
    rows = (await session.execute(stmt)).all()
    existing = (
        {r[0]: r[1] for r in db.execute("SELECT payment,state FROM jobs")} if not payment else {}
    )
    for key, status in rows:
        if status == TransactionStatus.REFUNDED:
            if existing.get(str(key)) not in ("refund", "resolved", "sandbox"):
                refund(db, str(key))
        elif str(key) not in existing:
            await collect(db, await transactions.get_by_payment_id(key), fetch)


async def _refunds(db: sqlite3.Connection, transactions: Any, fetch: Any) -> None:
    # YooKassa refunds need not generate a local REFUNDED transition.
    for row in db.execute(
        """SELECT payment FROM jobs WHERE state='sent' AND checked<?
                           ORDER BY checked LIMIT 10""",
        (time.time() - 86400,),
    ).fetchall():
        key = row["payment"]
        try:
            tx = await transactions.get_by_payment_id(UUID(key))
            if tx:
                verify(db, tx, await fetch(tx.payment_id))
        except Exception:
            logger.warning("NPD refund reconciliation unavailable")
            continue
        with db:
            db.execute("UPDATE jobs SET checked=? WHERE payment=?", (time.time(), key))


_next_alert = 0.0


if enabled():

    @broker.task(**PERIODIC["npd:sync_receipts"])
    @inject(patch_module=True)
    async def sync_receipts(
        session: FromDishka[AsyncSession],
        transactions: FromDishka[TransactionDao],
        users: FromDishka[UserDao],
        gateways: FromDishka[GetPaymentGatewayInstance],
        bot: FromDishka[Bot],
        config: FromDishka[AppConfig],
        payment: str = "",
    ) -> None:
        if not enabled():
            return
        try:
            with closing(connect()) as db:
                await process(
                    db, session, transactions, users, gateways, bot, config.bot.owner_id, payment
                )
        except Exception:
            global _next_alert
            logger.error("NPD receipt worker unavailable; check local ledger and configuration")
            if config.bot.owner_id > 0 and time.monotonic() >= _next_alert:
                _next_alert = time.monotonic() + 3600
                try:
                    await bot.send_message(
                        chat_id=config.bot.owner_id,
                        text="Админка — Чеки НПД\nСверка недоступна. Проверьте оплаты вручную.",
                        parse_mode=None,
                        protect_content=True,
                    )
                except Exception:
                    logger.error("NPD owner notification unavailable")
