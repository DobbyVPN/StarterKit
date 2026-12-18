"""Experimental isolated process, not imported by the bot. No automatic POST retries."""

import asyncio
import os
import time
from contextlib import closing
from datetime import datetime, timedelta, timezone
from uuid import UUID

from . import session as auth
from .ledger import change, claim_issue, connect, control, enabled, finish_issue, money, receipt_url

SERVICE_NAME = "Услуга по оптимизации сетевого подключения"
MSK = timezone(timedelta(hours=3))


class Cabinet:
    """Unofficial personal cabinet interface. Secrets never go into the shared queue."""

    def __init__(self, client, path):
        self.client = client
        self.path = path
        self.token = None
        self.until = 0

    async def authorize(self, shop):
        session = auth.load(self.path)
        if session["shop"] != shop:
            raise ValueError
        if self.token and time.monotonic() < self.until and self.inn == session["inn"]:
            return
        self.inn = session["inn"]
        receipt_url(self.inn, "validate")
        response = await self.client.post(
            "/api/v1/auth/token",
            json={
                "refreshToken": session["refreshToken"],
                "deviceInfo": auth.device(session["deviceId"]),
            },
        )
        response.raise_for_status()
        data = response.json()
        token = await auth.validate(self.client, data, self.inn)
        if data.get("refreshToken"):
            session["refreshToken"] = auth.required(data, "refreshToken")
            auth.save(self.path, session)
        self.until = time.monotonic() + max(0, int(data.get("expireIn", 300)) - 60)
        self.token = token

    async def issue(self, job):
        amount = money(job["amount"])
        if amount <= 0 or not 1 <= job["days"] <= 36500:
            raise ValueError
        operation = datetime.fromisoformat(job["paid"])
        if operation.tzinfo is None:
            raise ValueError
        payload = {
            "paymentType": "CASH",
            "operationTime": operation.astimezone(MSK).isoformat(),
            "requestTime": datetime.now(MSK).isoformat(),
            "client": {"incomeType": "FROM_INDIVIDUAL"},
            "services": [
                {
                    "name": SERVICE_NAME,
                    "quantity": 1,
                    "amount": str(amount),
                }
            ],
            "totalAmount": str(amount),
            "ignoreMaxTotalIncomeRestriction": False,
        }
        try:
            response = await self.client.post(
                "/api/v1/income", json=payload, headers={"Authorization": f"Bearer {self.token}"}
            )
            response.raise_for_status()
            return receipt_url(self.inn, response.json()["approvedReceiptUuid"])
        except Exception:
            self.token = None
            raise


async def issue_one(db, cabinet, *, recheck=None):
    paused, revision, _ = control(db)
    if paused:
        return False
    job = db.execute("SELECT * FROM jobs WHERE state='pending' ORDER BY changed LIMIT 1").fetchone()
    if not job:
        return False
    key = str(UUID(job["payment"]))
    if time.time() - job["changed"] > 300:
        change(db, key, "pending", "stale")
        return True
    try:
        await cabinet.authorize(db.execute("SELECT shop FROM config").fetchone()[0])
    except Exception:
        change(db, key, "pending", "auth")
        return True
    if recheck is not None:
        try:
            state = await recheck(job)
        except Exception:
            state = "check"
        if state != "pending":
            change(db, key, "pending", state if state in ("refund", "invalid") else "check")
            return True
        if time.time() - job["changed"] > 300:
            change(db, key, "pending", "stale")
            return True
    # Commit BEFORE the fiscal POST. Even process death must never cause a second POST.
    if not claim_issue(db, key, revision):
        return True
    try:
        link = await cabinet.issue(job)
        finish_issue(db, key, link)
    except Exception:
        change(db, key, "issuing", "unknown")
    return True


async def run():
    if os.getenv("NPD_BRIDGE","off") != "off" or not enabled() or os.getenv("NPD_ALLOW_SUBMISSION") != "yes":
        raise SystemExit("Fiscal submissions disabled")
    with auth.exclusive(auth.SESSION), closing(connect()) as db:
        async with auth.client() as client:
            cabinet = Cabinet(client, auth.SESSION)
            while True:
                if not await issue_one(db, cabinet):
                    await asyncio.sleep(1)


if __name__ == "__main__":
    asyncio.run(run())
