"""First confirmed events only. Trusted local import, no public HTTP endpoint."""

import asyncio
import json
import re
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from src.core.config import AppConfig
from src.infrastructure.dobby.admin import AdminSummaryService


async def record_event(db: AsyncSession, line: str) -> None:
    event = json.loads(line)
    if not isinstance(event, dict) or set(event) != {"login_hash", "event", "at"}:
        raise ValueError
    digest = event["login_hash"]
    if not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest):
        raise ValueError
    at = datetime.fromisoformat(event["at"])
    if at.tzinfo is None or event["event"] not in ("configured", "connected"):
        raise ValueError
    result = await db.execute(
        text("""
        WITH matched AS (
            SELECT min(user_id) AS uid FROM subscriptions
            WHERE encode(sha256(convert_to(replace(user_remna_id::text,'-',''),'UTF8')),'hex')
                = :digest
            HAVING count(DISTINCT user_id)=1 AND min(created_at) <= :at AND :at <= now()
        )
        INSERT INTO customer_milestones (user_id, configured_at, connected_at)
        SELECT uid, :configured, :connected FROM matched
        ON CONFLICT (user_id) DO UPDATE SET
            configured_at=least(customer_milestones.configured_at,excluded.configured_at),
            connected_at=least(customer_milestones.connected_at,excluded.connected_at)
        RETURNING user_id
        """),
        {
            "digest": digest,
            "at": at,
            "configured": at if event["event"] == "configured" else None,
            "connected": at if event["event"] == "connected" else None,
        },
    )
    if result.scalar_one_or_none() is None:
        raise ValueError


async def first_connection(service: AdminSummaryService, user_id: int) -> str:
    at = await service.session.scalar(
        text("SELECT connected_at FROM customer_milestones WHERE user_id=:uid"),
        {"uid": user_id},
    )
    zone = ZoneInfo(service.timezone)
    return at.astimezone(zone).strftime("%d.%m.%Y %H:%M %Z") if at else ""


async def cohort(service: AdminSummaryService, since: datetime, now: datetime) -> list[int]:
    rows = await service.session.execute(
        text("""
        SELECT count(*), count(m.trial_at) FILTER (WHERE m.trial_at <= :until),
            count(m.configured_at) FILTER (WHERE m.configured_at <= :until),
            count(m.connected_at) FILTER (WHERE m.connected_at <= :until),
            count(p.user_id), count(*) FILTER (WHERE p.renewed)
        FROM users u LEFT JOIN customer_milestones m ON m.user_id=u.id
        LEFT JOIN (
            SELECT t.user_id, bool_or(t.purchase_type='RENEW') AS renewed
            FROM transactions t
            WHERE t.status='COMPLETED' AND NOT t.is_test AND t.currency='RUB'
              AND (t.pricing->>'final_amount')::numeric > 0
              AND t.updated_at BETWEEN :since AND :until
            GROUP BY t.user_id
        ) p ON p.user_id=u.id
        WHERE u.created_at BETWEEN :since AND :until
          AND u.role='USER' AND u.auth_type <> 'manual'
    """),
        {"since": since, "until": now},
    )
    return list(rows.one())


async def main() -> None:
    engine = create_async_engine(AppConfig.get().database.dsn, hide_parameters=True)
    number = 0
    try:
        async with AsyncSession(engine) as db, db.begin():
            for number, line in enumerate(sys.stdin, 1):
                await record_event(db, line)
    except Exception:
        raise SystemExit(f"Import failed at line {number}. Batch rolled back.") from None
    finally:
        await engine.dispose()
    sys.stdout.write(f"Processed {number} events\n")


if __name__ == "__main__":
    asyncio.run(main())
