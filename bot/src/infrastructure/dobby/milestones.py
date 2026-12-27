"""First confirmed events only. Trusted local import, no public HTTP endpoint."""

import asyncio
import json
import re
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

from sqlalchemy import bindparam, text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from src.core.config import AppConfig
from src.infrastructure.database.models.portable import timestamp_type
from src.infrastructure.database.sqlite_runtime import sales_engine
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
    digest_sql = (
        "login_digest(user_remna_id)"
        if db.get_bind().dialect.name == "sqlite"
        else "encode(sha256(convert_to(replace(user_remna_id::text,'-',''),'UTF8')),'hex')"
    )
    result = await db.execute(
        text(f"""
        WITH matched AS (
            SELECT min(user_id) AS uid FROM subscriptions
            WHERE {digest_sql}
                = :digest
            HAVING count(DISTINCT user_id)=1 AND min(created_at) <= :at AND :at <= :now
        )
        INSERT INTO customer_milestones (user_id, configured_at, connected_at)
        SELECT uid, :configured, :connected FROM matched WHERE true
        ON CONFLICT (user_id) DO UPDATE SET
            configured_at=least(customer_milestones.configured_at,excluded.configured_at),
            connected_at=least(customer_milestones.connected_at,excluded.connected_at)
        RETURNING user_id
        """).bindparams(
            *(
                bindparam(name, type_=timestamp_type)
                for name in ("at", "now", "connected", "configured")
            )
        ),
        {
            "now": datetime.now(at.tzinfo),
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
        text("SELECT connected_at FROM customer_milestones WHERE user_id=:uid").columns(
            connected_at=timestamp_type
        ),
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
            count(p.user_id), count(*) FILTER (WHERE p.renewed=1)
        FROM users u LEFT JOIN customer_milestones m ON m.user_id=u.id
        LEFT JOIN (
            SELECT t.user_id, max(CASE WHEN t.purchase_type='RENEW' THEN 1 ELSE 0 END) AS renewed
            FROM transactions t
            WHERE t.status='COMPLETED' AND NOT t.is_test AND t.currency='RUB'
              AND CAST(t.pricing->>'final_amount' AS NUMERIC) > 0
              AND t.updated_at BETWEEN :since AND :until
            GROUP BY t.user_id
        ) p ON p.user_id=u.id
        WHERE u.created_at BETWEEN :since AND :until
          AND u.role='USER' AND u.auth_type <> 'manual'
    """).bindparams(
            bindparam("since", type_=timestamp_type), bindparam("until", type_=timestamp_type)
        ),
        {"since": since, "until": now},
    )
    return list(rows.one())


async def main() -> None:
    config = AppConfig.get().database
    engine = (
        sales_engine(config.sqlite_path)
        if config.sqlite_path
        else create_async_engine(config.dsn, hide_parameters=True)
    )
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
