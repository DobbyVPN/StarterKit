"""One private conversation per job. Browser never gets payment or Telegram credentials."""

import asyncio
import json
import os
import re
import sqlite3
import time
from datetime import datetime, timezone
from typing import Any
from uuid import UUID

from . import ledger
from .issuer import SERVICE_NAME


class Bridge:
    def __init__(self, db: sqlite3.Connection, recheck: Any, mode: str) -> None:
        self.db, self.recheck, self.mode = db, recheck, mode

    async def authorize(self, shop: str) -> None:
        if not shop.isascii() or not shop.isdigit() or os.environ.get("NPD_SHOP") != shop:
            raise ValueError
        self.shop = shop
        self.revision = ledger.control(self.db)[1]

    async def issue(self, job: sqlite3.Row) -> str:
        ref = str(UUID(job["payment"]))
        amount = ledger.money(job["amount"])
        paid = datetime.fromisoformat(job["paid"])
        if (
            paid.tzinfo is None
            or not 0 <= (datetime.now(timezone.utc) - paid).total_seconds() <= 300
        ):
            raise ValueError
        payload = {
            "payment": ref,
            "shop": self.shop,
            "service": SERVICE_NAME,
            "mode": self.mode,
            "amount": f"{amount:.2f}",
            "paid": paid.isoformat(),
        }
        async with asyncio.timeout(75):
            reader, writer = await asyncio.open_unix_connection("/jobs/issue.sock", limit=2048)
            try:
                writer.write(json.dumps(payload).encode() + b"\n")
                await writer.drain()
                challenge = json.loads(await reader.readline())
                if challenge != {"check": ref} or await self.recheck(job) != "pending":
                    raise ValueError
                with self.db:
                    self.db.execute("BEGIN IMMEDIATE")
                    status = self.db.execute(
                        "SELECT state FROM jobs WHERE payment=?", (ref,)
                    ).fetchone()
                    if (
                        not status
                        or status[0] != "issuing"
                        or ledger.control(self.db)[:2] != (0, self.revision)
                        or (datetime.now(timezone.utc) - paid).total_seconds() > 300
                    ):
                        raise ValueError
                    self.db.execute("""CREATE TABLE IF NOT EXISTS browser_attempts(
                        payment TEXT PRIMARY KEY, started REAL, cents INTEGER)""")
                    count, total = self.db.execute(
                        "SELECT count(*),coalesce(sum(cents),0) FROM browser_attempts "
                        "WHERE started>=?",
                        (time.time() - 86400,),
                    ).fetchone()
                    cents = int(amount * 100)
                    if count >= int(os.getenv("NPD_MAX_COUNT", "8")) or total + cents > int(
                        os.getenv("NPD_MAX_CENTS", "500000")
                    ):
                        raise ValueError
                    self.db.execute(
                        "INSERT INTO browser_attempts VALUES(?,?,?)", (ref, time.time(), cents)
                    )
                writer.write(json.dumps({"allow": ref}).encode() + b"\n")
                await writer.drain()
                reply = json.loads(await reader.readline())
                url = reply["href"]
                if reply != {"payment": ref, "amount": payload["amount"], "href": url}:
                    raise ValueError
                if not isinstance(url, str):
                    raise ValueError
                match = re.fullmatch(
                    r"https://lknpd\.nalog\.ru/api/v1/receipt/([0-9]{12})/([a-zA-Z0-9_-]{6,64})/print",
                    url,
                )
                if not match or (self.mode == "simulation") != (match[1] == "000000000000"):
                    raise ValueError
                return url
            finally:
                writer.close()
