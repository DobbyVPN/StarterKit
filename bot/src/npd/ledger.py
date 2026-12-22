"""One private local volume per shop. Never create a replacement ledger implicitly."""

import hashlib
import os
import re
import sqlite3
import time
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

ROOT = Path("/npd")
MODE = "self-employed-b2c-yookassa"


def enabled() -> bool:
    return (
        os.getenv("DOBBY_ACCESS_MODE", "sales") == "sales"
        and os.getenv("STARTERKIT_RECEIPTS") == MODE
    )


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
    db.execute("""CREATE TABLE IF NOT EXISTS receipt_bindings(
                digest BLOB PRIMARY KEY, payment TEXT NOT NULL UNIQUE)""")
    ensure_control(db)
    return db


def ensure_control(db: sqlite3.Connection) -> None:
    # Migrate old ledgers once. A missing row after migration must never clear a stop.
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='issue_control'").fetchone():
        return
    with db:
        db.execute("BEGIN IMMEDIATE")
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='issue_control'").fetchone():
            db.execute("""CREATE TABLE issue_control(
                id INTEGER PRIMARY KEY CHECK(id=1), paused INTEGER NOT NULL CHECK(paused IN (0,1)),
                revision INTEGER NOT NULL, cutoff REAL NOT NULL)""")
            db.execute("INSERT INTO issue_control VALUES(1,0,0,0)")


def control(db: sqlite3.Connection) -> tuple[int, int, float]:
    row = db.execute("SELECT paused,revision,cutoff FROM issue_control WHERE id=1").fetchone()
    if not row:
        raise sqlite3.DatabaseError("Receipt control unavailable")
    return tuple(row)


def set_pause(db: sqlite3.Connection, paused: bool, revision: int | None = None) -> bool:
    with db:
        db.execute("BEGIN IMMEDIATE")
        current, version, _ = control(db)
        if current == paused or (not paused and revision != version):
            return False
        now = time.time()
        db.execute(
            "UPDATE issue_control SET paused=?,revision=revision+1,cutoff=? WHERE id=1",
            (int(paused), now),
        )
        # Never drain the stopped queue automatically, even after a rapid resume.
        db.execute(
            "UPDATE jobs SET state='held',changed=?,notified=0 WHERE state='pending'", (now,)
        )
        return True


def claim_issue(db: sqlite3.Connection, key: str, revision: int) -> bool:
    with db:
        return bool(
            db.execute(
                """UPDATE jobs SET state='issuing',changed=?,notified=0
            WHERE payment=? AND state='pending' AND EXISTS
            (SELECT 1 FROM issue_control WHERE id=1 AND paused=0 AND revision=?)""",
                (time.time(), key, revision),
            ).rowcount
        )


def finish_issue(db: sqlite3.Connection, key: str, link: str) -> None:
    """Keep the one-to-one binding even after delivery removes the plain URL."""
    digest = hashlib.sha256(link.encode()).digest()
    with db:
        if not db.execute(
            "UPDATE jobs SET state='ready',receipt=?,changed=?,notified=0 "
            "WHERE payment=? AND state='issuing'",
            (link, time.time(), key),
        ).rowcount:
            return
        # A conflicting insert rolls back the transition to ready as well.
        db.execute("INSERT INTO receipt_bindings VALUES (?,?)", (digest, key))


def change(db: sqlite3.Connection, key: str, old: str, new: str, **values: Any) -> bool:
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


def record(
    db: sqlite3.Connection,
    key: str,
    state: str,
    amount: Any = None,
    days: int | None = None,
    paid: str | None = None,
) -> None:
    with db:
        if state == "pending":
            db.execute("BEGIN IMMEDIATE")
            paused, _, cutoff = control(db)
            if paused or (
                cutoff and (not paid or datetime.fromisoformat(paid).timestamp() <= cutoff)
            ):
                state = "held"
        db.execute(
            """INSERT OR IGNORE INTO jobs(payment,state,amount,days,paid,changed)
            VALUES(?,?,?,?,?,?)""",
            (key, state, amount, days, paid, time.time()),
        )


def money(raw: Any) -> Decimal:
    if not isinstance(raw, str) or not re.fullmatch(r"[0-9]{1,9}(?:\.[0-9]{1,2})?", raw):
        raise ValueError
    return Decimal(raw)


def inspect_payment(
    db: sqlite3.Connection, tx: Any, data: Any
) -> tuple[str, tuple[Decimal, int, datetime] | None]:
    """Use only the authenticated GET response, never a webhook amount or Telegram input."""
    key = str(UUID(str(tx.payment_id)))
    shop, since = db.execute("SELECT shop,since FROM config").fetchone()
    try:
        if data["id"] != key or str(data["recipient"]["account_id"]) != shop:
            raise ValueError
        if data["test"] is True:
            return "sandbox", None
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
        return "invalid", None
    if refunded:
        return "refund", None
    return "pending", (amount, days, paid)


def verify(db: sqlite3.Connection, tx: Any, data: Any) -> None:
    key = str(UUID(str(tx.payment_id)))
    state, details = inspect_payment(db, tx, data)
    if state == "refund":
        refund(db, key)
    elif details:
        amount, days, paid = details
        record(db, key, state, str(amount), days, paid.isoformat())
    else:
        record(db, key, state)


def refund(db: sqlite3.Connection, key: str) -> None:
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


def receipt_url(inn: str, number: str) -> str:
    if not re.fullmatch("[0-9]{12}", inn) or not re.fullmatch("[a-zA-Z0-9_-]{6,64}", number):
        raise ValueError("Invalid receipt reference")
    return f"https://lknpd.nalog.ru/api/v1/receipt/{inn}/{number}/print"
