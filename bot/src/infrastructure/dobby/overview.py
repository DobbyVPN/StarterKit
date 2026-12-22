"""Read-only, owner-only snapshot. Transactions grouped by latest status update."""

import json
from datetime import datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import Numeric, cast, func, select

from src.core.enums import Currency, SubscriptionStatus, TransactionStatus
from src.infrastructure.database.models.subscription import Subscription
from src.infrastructure.database.models.transaction import Transaction
from src.infrastructure.database.models.user import User
from src.infrastructure.dobby.admin import AdminSummaryService
from src.infrastructure.dobby.milestones import cohort


async def snapshot(service: AdminSummaryService, now: datetime) -> str:
    db = service.session
    today = now.astimezone(ZoneInfo(service.timezone)).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    total = await db.scalar(select(func.count(User.id)))
    active, trial = (
        await db.execute(
            select(
                func.count(Subscription.id),
                func.count(Subscription.id).filter(Subscription.is_trial),
            )
            .join(User, User.current_subscription_id == Subscription.id)
            .where(Subscription.status == SubscriptionStatus.ACTIVE, Subscription.expire_at > now)
        )
    ).one()
    rows = []
    cohorts = []
    for days in (1, 7, 30):
        since = today - timedelta(days=days - 1)
        cohorts.append(await cohort(service, since, now))
        new = await db.scalar(select(func.count(User.id)).where(User.created_at >= since))
        amount = cast(Transaction.pricing["final_amount"].as_string(), Numeric(18, 2))
        result = await db.execute(
            select(Transaction.status, func.count(Transaction.id), func.sum(amount))
            .where(
                Transaction.is_test.is_(False),
                Transaction.currency == Currency.RUB,
                Transaction.updated_at >= since,
                amount > 0,
            )
            .group_by(Transaction.status)
        )
        groups = {status: (n, int(Decimal(value) * 100)) for status, n, value in result}
        paid, cents = groups.get(TransactionStatus.COMPLETED, (0, 0))
        rows.append(
            [
                new,
                paid,
                cents,
                groups.get(TransactionStatus.REFUNDED, (0, 0))[1],
                groups.get(TransactionStatus.FAILED, (0, 0))[0],
                groups.get(TransactionStatus.PENDING, (0, 0))[0],
            ]
        )
    return json.dumps(
        {
            "total": total,
            "active": active,
            "trial": trial,
            "rows": rows,
            "cohorts": cohorts,
            "timezone": service.timezone,
        },
        separators=(",", ":"),
    )
