"""Offline adapter for issue_one. No network client or real submission method."""

import os
import re
import sqlite3
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from .issuer import SERVICE_NAME
from .ledger import money, receipt_url


@dataclass
class PreviewCabinet:
    exchange: Callable[[dict[str, str]], Awaitable[dict[str, str]]]
    session_active: bool = True

    async def authorize(self, shop: str) -> None:
        if shop != "123" or not self.session_active or os.getenv("NPD_ALLOW_SUBMISSION") != "no":
            raise ValueError("Offline preview only")

    async def issue(self, job: sqlite3.Row) -> str:
        amount = money(job["amount"])
        if amount <= 0 or datetime.fromisoformat(job["paid"]).tzinfo is None:
            raise ValueError
        request = {
            "payment": str(UUID(job["payment"])),
            "service": SERVICE_NAME,
            "amount": f"{amount:.2f}",
        }
        result = await self.exchange(request)
        if result["payment"] != request["payment"] or result["amount"] != request["amount"]:
            raise ValueError("Unexpected sale")
        number = result["href"].split("/")[-2]
        if not re.fullmatch("demo[0-9]{6,32}", number):
            raise ValueError("Not a demo receipt")
        expected = receipt_url("000000000000", number)
        if result["href"] != expected:
            raise ValueError("Unexpected receipt URL")
        return expected
