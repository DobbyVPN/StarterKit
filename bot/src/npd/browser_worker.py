"""Consume confirmed YooKassa jobs using a private bridge or the test adapter."""

import os
import sqlite3
from datetime import datetime
from typing import Any
from uuid import UUID

from src.core.enums import TransactionStatus

from . import ledger
from .bridge import Bridge
from .browser_preview import PreviewCabinet
from .delivery import eligible
from .issuer import issue_one


async def browser_step(
    db: sqlite3.Connection,
    transactions: Any,
    gateway: Any,
    exchange: Any = None,
    *,
    session_active: bool = True,
) -> bool:
    """One queue item per call. Call again for the next job, never replay a browser action."""
    mode = os.getenv("NPD_BRIDGE", "off") if exchange is None else "preview"
    if mode not in ("preview", "simulation", "browser") or not ledger.enabled():
        return False
    if os.getenv("NPD_ALLOW_SUBMISSION") != "no":
        return False
    if mode == "browser" and os.getenv("NPD_BROWSER_RELEASE") != "confirmed":
        return False
    shop = db.execute("SELECT shop FROM config").fetchone()[0]
    if mode == "preview" and shop != "123":
        return False

    async def recheck(job: sqlite3.Row) -> str:
        return await _recheck(db, transactions, gateway, shop, job)

    cabinet: PreviewCabinet | Bridge
    if mode == "preview":
        cabinet = PreviewCabinet(exchange, session_active=session_active)
    else:
        cabinet = Bridge(db, recheck, mode)
    return await issue_one(db, cabinet, recheck=recheck)


async def _recheck(
    db: sqlite3.Connection, transactions: Any, gateway: Any, shop: str, job: sqlite3.Row
) -> str:
    pid = UUID(job["payment"])
    tx = await transactions.get_by_payment_id(pid)
    if not eligible(tx) or UUID(str(tx.payment_id)) != pid:
        return "invalid"
    if tx.status == TransactionStatus.REFUNDED:
        ledger.refund(db, str(pid))
        return "refund"
    if tx.status != TransactionStatus.COMPLETED or str(gateway.data.settings.shop_id) != shop:
        return "invalid"
    data = await gateway.receipt_payment(pid)
    state, details = ledger.inspect_payment(db, tx, data)
    if state == "refund":
        ledger.refund(db, str(pid))
        return "refund"
    expected = (ledger.money(job["amount"]), job["days"], datetime.fromisoformat(job["paid"]))
    return "pending" if state == "pending" and details == expected else "invalid"
