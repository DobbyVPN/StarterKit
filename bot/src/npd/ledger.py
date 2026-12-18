"""One private local volume per shop. Never create a replacement ledger implicitly."""

import os
import re
import sqlite3
import time
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from uuid import UUID

ROOT = Path("/npd")
MODE = "self-employed-b2c-yookassa"


def enabled() -> bool:
    return os.getenv("STARTERKIT_RECEIPTS") == MODE


def initialize(root: Path, shop: str) -> None:
    if not shop.isascii() or not shop.isdigit():
        raise ValueError("Invalid shop")
    path = root / "receipts.sqlite"
    path.touch(mode=0o600, exist_ok=False)
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE config(shop TEXT, since TEXT)")
        db.execute(
            "INSERT INTO config VALUES (?,?)", (shop, datetime.now(timezone.utc).isoformat())
        )
        db.execute("""CREATE TABLE jobs(
            payment TEXT PRIMARY KEY, amount TEXT, days INTEGER, paid TEXT,
            state TEXT NOT NULL, changed REAL NOT NULL, receipt TEXT,
            notified INTEGER DEFAULT 0, attempts INTEGER DEFAULT 0,
            due REAL DEFAULT 0, checked REAL DEFAULT 0)""")


def connect(root: Path | None = None) -> sqlite3.Connection:
    root = root or ROOT
    db = sqlite3.connect(f"file:{root}/receipts.sqlite?mode=rw", uri=True, timeout=1)
    db.row_factory = sqlite3.Row
    db.execute(
        "CREATE TABLE IF NOT EXISTS archive(payment TEXT PRIMARY KEY,chat INTEGER,payload BLOB)"
    )
    db.execute("""CREATE TABLE IF NOT EXISTS cards(chat INTEGER PRIMARY KEY,
                payment TEXT,payload BLOB,expiry REAL)""")
    return db


def change(db, key, old, new, **values):
    fields = dict(state=new, changed=time.time(), notified=0, **values)
    with db:
        return (
            db.execute(
                "UPDATE jobs SET "
                + ",".join(f"{k}=?" for k in fields)
                + " WHERE payment=? AND state=?",
                (*fields.values(), key, old),
            ).rowcount
            == 1
        )


def record(db, key, state, amount=None, days=None, paid=None):
    with db:
        db.execute(
            """INSERT OR IGNORE INTO jobs(payment,state,amount,days,paid,changed)
            VALUES(?,?,?,?,?,?)""",
            (key, state, amount, days, paid, time.time()),
        )


def money(raw):
    if not isinstance(raw, str) or not re.fullmatch(r"[0-9]{1,9}(?:\.[0-9]{1,2})?", raw):
        raise ValueError
    return Decimal(raw)


def verify(db, tx, data):
    """Use only the authenticated GET response, never a webhook amount or Telegram input."""
    key = str(UUID(str(tx.payment_id)))
    shop, since = db.execute("SELECT shop,since FROM config").fetchone()
    try:
        if data["id"] != key or str(data["recipient"]["account_id"]) != shop:
            raise ValueError
        if data["test"] is True:
            record(db, key, "sandbox")
            return
        if data["test"] is not False or data["paid"] is not True or data["status"] != "succeeded":
            raise ValueError
        amount = money(data["amount"]["value"])
        if data["amount"]["currency"] != "RUB" or amount != tx.pricing.final_amount or amount <= 0:
            raise ValueError
        paid = datetime.fromisoformat(data["captured_at"].replace("Z", "+00:00"))
        if paid < datetime.fromisoformat(since) or paid > datetime.now(timezone.utc):
            raise ValueError
        days = tx.plan_snapshot.duration
        if type(days) is not int or not 1 <= days <= 36500:
            raise ValueError
        refunded = money(data.get("refunded_amount", {"value": "0"})["value"])
    except (KeyError, TypeError, AttributeError, ValueError):
        record(db, key, "invalid")
        return
    if refunded:
        refund(db, key)
        return
    record(db, key, "pending", str(amount), days, paid.isoformat())


def refund(db, key):
    # No automatic cancellation: partial refunds may require a replacement receipt.
    record(db, key, "refund")
    with db:
        db.execute("DELETE FROM archive WHERE payment=?", (key,))
        db.execute("DELETE FROM cards WHERE payment=?", (key,))
        db.execute(
            """UPDATE jobs SET state='refund',notified=0,changed=?
            WHERE payment=? AND state NOT IN ('refund','sandbox','resolved')""",
            (time.time(), key),
        )


def receipt_url(inn, number):
    if not re.fullmatch("[0-9]{12}", inn) or not re.fullmatch("[a-zA-Z0-9_-]{6,64}", number):
        raise ValueError("Invalid receipt reference")
    return f"https://lknpd.nalog.ru/api/v1/receipt/{inn}/{number}/print"
