"""One waiting notice, one promise and at most one extra day per subscription."""

from datetime import timedelta
from enum import Enum, auto
from typing import Optional
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.constants import UNLIMITED_EXPIRE_YEAR
from src.core.enums import Role, SubscriptionStatus
from src.core.utils.time import datetime_now
from src.infrastructure.database.models.subscription import Subscription
from src.infrastructure.database.models.user import User

WARN_SECONDS = 120
BONUS_SECONDS = 600


class Action(Enum):
    WARN = auto()
    PROMISE = auto()
    CREDIT = auto()


async def advance(
    session: AsyncSession, login: UUID, elapsed: float, ready: bool
) -> tuple[Optional[Action], Optional[int]]:
    if elapsed < WARN_SECONDS:
        return None, None
    try:
        # Both the fast and scheduled watcher can see the same recovery. Read the
        # ledger only after locking the current subscription and its owner.
        sub = await session.scalar(
            select(Subscription)
            .join(User, User.current_subscription_id == Subscription.id)
            .where(
                Subscription.user_id == User.id,
                Subscription.user_remna_id == login,
                Subscription.status == SubscriptionStatus.ACTIVE,
                Subscription.expire_at > datetime_now(),
                User.role == Role.USER,
                User.is_blocked.is_(False),
                User.is_bot_blocked.is_(False),
                User.telegram_id.is_not(None),
            )
            .execution_options(populate_existing=True, reserve_writer=True)
            .with_for_update()
        )
        if sub is None:
            await session.commit()
            return None, None
        params = {"id": sub.id}
        user_id = sub.user_id
        row = (
            await session.execute(
                text(
                    "SELECT warned_at, promised_at, credited_at FROM key_delays "
                    "WHERE subscription_id=:id"
                ),
                params,
            )
        ).one_or_none()
        action = None
        if not row or not row.credited_at:
            due = (
                elapsed >= BONUS_SECONDS or bool(row and row.promised_at)
            ) and sub.expire_at.year < UNLIMITED_EXPIRE_YEAR
            if ready and due:
                sub.expire_at += timedelta(days=1)
                action = Action.CREDIT
            elif not ready and not (row and row.promised_at):
                if due:
                    action = Action.PROMISE
                elif not row or not row.warned_at:
                    action = Action.WARN
        if action:
            column = {
                Action.WARN: "warned_at",
                Action.PROMISE: "promised_at",
                Action.CREDIT: "credited_at",
            }[action]
            await session.execute(
                text(
                    f"INSERT INTO key_delays(subscription_id, {column}) "
                    "VALUES (:id, CURRENT_TIMESTAMP) "
                    f"ON CONFLICT(subscription_id) DO UPDATE SET {column}=CURRENT_TIMESTAMP"
                ),
                params,
            )
        # Commit before Telegram I/O. The extension and its marker are atomic.
        await session.commit()
        return action, user_id
    except Exception:
        await session.rollback()
        raise
