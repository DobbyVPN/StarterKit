"""Read-only follow-up after the one permitted fiscal submission."""

import asyncio
import hashlib
import http.client
import json
import os
import sqlite3
import time
from datetime import datetime
from typing import Any
from uuid import UUID

from src.core.enums import TransactionStatus

from . import cards, ledger
from .delivery import eligible
from .issuer import SERVICE_NAME

DELAYS = (30, 60, 120, 240, 480, 900, 1800, 3600)


def arm(db: sqlite3.Connection, ref: str) -> None:
    # Same transaction as browser_attempts, before granting permission. Old jobs
    # have no entry here and must never be picked up by the recovery worker.
    db.execute("""CREATE TABLE IF NOT EXISTS receipt_followup(
        payment TEXT PRIMARY KEY, payload BLOB, checks INTEGER NOT NULL DEFAULT 0)""")
    db.execute("INSERT INTO receipt_followup(payment) VALUES(?)", (ref,))
    if (
        db.execute(
            "UPDATE jobs SET state='lookup',due=? WHERE payment=? AND state='issuing'",
            (time.time() + 120, ref),
        ).rowcount
        != 1
    ):
        raise ValueError


def validate(job: sqlite3.Row, reply: Any, mode: str) -> str:
    if not isinstance(reply, dict) or not isinstance(reply.get("href"), str):
        raise ValueError
    link = reply["href"]
    if reply != {
        "payment": job["payment"],
        "amount": f"{ledger.money(job['amount']):.2f}",
        "href": link,
    }:
        raise ValueError
    if not cards.LINK.fullmatch(link) or (mode == "simulation") != (
        "/receipt/000000000000/" in link
    ):
        raise ValueError
    return str(link)


def remember(db: sqlite3.Connection, ref: str, link: str) -> None:
    if not cards.LINK.fullmatch(link):
        raise ValueError
    encrypted = cards.seal(ref, link)
    with db:
        db.execute("BEGIN IMMEDIATE")
        if (
            db.execute(
                "UPDATE jobs SET state='document',due=0,changed=? "
                "WHERE payment=? AND state='lookup'",
                (time.time(), ref),
            ).rowcount
            != 1
        ):
            raise ValueError
        db.execute(
            "INSERT INTO receipt_bindings VALUES(?,?)",
            (hashlib.sha256(link.encode()).digest(), ref),
        )
        if (
            db.execute(
                "UPDATE receipt_followup SET payload=?,checks=0 "
                "WHERE payment=? AND payload IS NULL",
                (encrypted, ref),
            ).rowcount
            != 1
        ):
            raise ValueError


async def lookup(job: sqlite3.Row, shop: str, mode: str) -> str | None:
    payload = {
        "payment": job["payment"],
        "shop": shop,
        "mode": mode,
        "paid": job["paid"],
        "amount": f"{ledger.money(job['amount']):.2f}",
        "service": SERVICE_NAME,
        "lookup": True,
    }
    async with asyncio.timeout(70):
        reader, writer = await asyncio.open_unix_connection("/jobs/issue.sock", limit=2048)
        try:
            writer.write(json.dumps(payload).encode() + b"\n")
            await writer.drain()
            writer.write_eof()  # No authorization response possible on this connection.
            line = await reader.readline()
            if not line:
                return None
            reply = json.loads(line)
            if reply == {"review": job["payment"]}:
                raise ValueError
            return validate(job, reply, mode)
        finally:
            writer.close()


def printable(link: str) -> bool:
    # Fixed origin only. Avoid HTTP client logs containing the personal URL.
    if not cards.LINK.fullmatch(link):
        raise ValueError
    conn = http.client.HTTPSConnection("lknpd.nalog.ru", timeout=6)
    try:
        conn.request("GET", link.removeprefix("https://lknpd.nalog.ru"))
        response = conn.getresponse()
        if response.status != 200:
            return False
        head = response.read(32768)
        return head.startswith((b"%PDF-", b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff")) or (
            response.headers.get_content_type() == "text/html"
            and link.split("/")[-2].encode() in head
        )
    finally:
        conn.close()


def _claim(db: sqlite3.Connection, now: float) -> tuple[sqlite3.Row, sqlite3.Row] | None:
    with db:
        db.execute("BEGIN IMMEDIATE")
        job = db.execute(
            "SELECT * FROM jobs WHERE state IN ('lookup','document') AND due<=? "
            "ORDER BY due LIMIT 1",
            (now,),
        ).fetchone()
        if not job:
            return None
        ref = job["payment"]
        record = db.execute(
            """SELECT f.payload,f.checks FROM receipt_followup f
            JOIN browser_attempts b USING(payment)
            WHERE f.payment=? AND b.cents=?""",
            (ref, int(ledger.money(job["amount"]) * 100)),
        ).fetchone()
        if not record:
            raise ValueError
        db.execute("UPDATE jobs SET due=? WHERE payment=?", (now + 120, ref))
        return job, record


async def follow_up(db: sqlite3.Connection, transactions: Any, gateway: Any, mode: str) -> None:
    now = time.time()
    if (
        mode not in ("browser", "simulation")
        or not ledger.enabled()
        or os.getenv("NPD_ALLOW_SUBMISSION") != "no"
        or (mode == "browser" and os.getenv("NPD_BROWSER_RELEASE") != "confirmed")
    ):
        return
    shop = db.execute("SELECT shop FROM config").fetchone()[0]
    if os.getenv("NPD_SHOP") != shop or ledger.control(db)[0]:
        return
    selected = _claim(db, now)
    if selected is None:
        return
    job, record = selected
    ref, state = job["payment"], job["state"]
    try:
        if await _advance(db, transactions, gateway, shop, job, record, mode):
            return
    except (ValueError, sqlite3.IntegrityError):
        ledger.change(db, ref, state, "unknown")
        return
    except Exception:
        pass  # Only read operations can be retried.
    index = record[1]
    if index >= len(DELAYS):
        ledger.change(db, ref, state, "unknown")
        return
    with db:
        db.execute("UPDATE receipt_followup SET checks=checks+1 WHERE payment=?", (ref,))
        db.execute(
            "UPDATE jobs SET due=? WHERE payment=? AND state=?",
            (time.time() + DELAYS[index], ref, state),
        )


async def _advance(
    db: sqlite3.Connection,
    transactions: Any,
    gateway: Any,
    shop: str,
    job: sqlite3.Row,
    record: sqlite3.Row,
    mode: str,
) -> bool:
    ref, state = job["payment"], job["state"]
    if await _recheck(db, transactions, gateway, shop, job) != "pending":
        ledger.change(db, ref, state, "check")
        return True
    if state == "lookup":
        link = await lookup(job, shop, mode)
        if link:
            remember(db, ref, link)
            return True
    else:
        owner, link = cards.unseal(record[0])
        if owner != ref or not cards.LINK.fullmatch(link):
            raise ValueError
        if (mode == "simulation" and "/receipt/000000000000/" in link) or (
            mode == "browser" and await asyncio.to_thread(printable, link)
        ):
            with db:
                db.execute("BEGIN IMMEDIATE")
                if ledger.control(db)[0]:
                    return True
                if db.execute(
                    "UPDATE jobs SET state='ready',receipt=?,due=0,changed=? "
                    "WHERE payment=? AND state='document'",
                    (link, time.time(), ref),
                ).rowcount:
                    db.execute("DELETE FROM receipt_followup WHERE payment=?", (ref,))
            return True
    return False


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
