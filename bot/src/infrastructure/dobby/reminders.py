from datetime import datetime, timedelta
from typing import Awaitable, Callable, Iterable, NamedTuple, Optional, Protocol
from uuid import UUID

from aiogram.exceptions import TelegramNetworkError, TelegramRetryAfter, TelegramServerError
from loguru import logger
from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.application.common.dao import UserDao
from src.application.events import SubscriptionExpiredEvent, SubscriptionExpiresEvent
from src.application.events.base import UserEvent
from src.core.enums import SubscriptionStatus, UserNotificationType
from src.core.utils.time import datetime_now
from src.infrastructure.database.models.subscription import Subscription
from src.infrastructure.database.models.user import User

from .config import DEFAULT_REMINDER_HOURS_BEFORE
from .signals import signal
from .snapshot import is_expired

HOUR = timedelta(hours=1)

# The expiry reminder is still sent this long after expiry (for example after downtime).
EXPIRED_GRACE = 24 * HOUR

EXPIRED = "expired"


def before_stage(hours: int) -> str:
    return f"before_{hours}h"


def stage_for(
    expire_at: datetime, now: datetime, hours_before: Iterable[int] = DEFAULT_REMINDER_HOURS_BEFORE
) -> Optional[str]:
    """The reminder due now: "before_<N>h" or "expired".

    Only the latest due stage counts, so after downtime the bot does not send several
    reminders at once. "expired" starts exactly when the user drops out of the export file.
    """
    if is_expired(expire_at, now):
        return EXPIRED if now - expire_at < EXPIRED_GRACE else None

    left = expire_at - now
    due = [h for h in hours_before if left <= h * HOUR]
    return before_stage(min(due)) if due else None


class ReminderRow(NamedTuple):
    user_id: int
    subscription_id: UUID
    expire_at: datetime
    is_trial: bool
    created_at: datetime | None = None


class ReminderLog(Protocol):
    async def claim(self, key: str) -> bool: ...
    async def finish(self, key: str, outcome: str) -> None: ...
    async def retry(self, key: str, delay: int) -> bool: ...
    async def alert(self) -> None: ...


class RedisReminderLog:
    TTL_SECONDS = int(timedelta(days=30).total_seconds())

    def __init__(self, redis: Redis) -> None:
        self.redis = redis

    async def claim(self, key: str) -> bool:
        # Keep legacy completed keys. An interrupted attempt becomes eligible again.
        return bool(await self.redis.set(f"dobby:reminder:{key}", "pending", nx=True, ex=180))

    async def finish(self, key: str, outcome: str) -> None:
        await self.redis.set(f"dobby:reminder:{key}", outcome, ex=self.TTL_SECONDS)

    async def retry(self, key: str, delay: int) -> bool:
        counter = f"dobby:reminder-attempts:{key}"
        attempts = await self.redis.incr(counter)
        await self.redis.expire(counter, self.TTL_SECONDS)
        if attempts >= 3:
            return False
        await self.redis.set(f"dobby:reminder:{key}", "retry", ex=max(delay, 60 * attempts))
        return True

    async def alert(self) -> None:
        await signal(self.redis, "reminder", failure=True)


def reminder_key(row: ReminderRow, stage: str) -> str:
    # The expiry is part of the key: a renewal moves it, so the reminders start over.
    return f"{row.subscription_id}:{int(row.expire_at.timestamp())}:{stage}"


_DAY_TYPES = {
    3: UserNotificationType.EXPIRES_IN_3_DAYS,
    2: UserNotificationType.EXPIRES_IN_2_DAYS,
    1: UserNotificationType.EXPIRES_IN_1_DAY,
}


def build_event(stage: str, row: ReminderRow, user: object) -> UserEvent:
    expire_date = row.expire_at.strftime("%d.%m.%Y")
    if stage == EXPIRED:
        return SubscriptionExpiredEvent(
            user=user,  # type: ignore[arg-type]
            is_trial=row.is_trial,
            expire_date=expire_date,
        )

    hours = int(stage.removeprefix("before_").removesuffix("h"))
    # remnashop's text says "in N days"; its notification switches exist for 1, 2 and 3 days.
    day = max(1, round(hours / 24))
    return SubscriptionExpiresEvent(
        user=user,  # type: ignore[arg-type]
        is_trial=row.is_trial,
        expire_date=expire_date,
        day=day,
        notification_type=_DAY_TYPES.get(min(day, 3), UserNotificationType.EXPIRES_IN_3_DAYS),
    )


async def load_reminder_rows(
    session: AsyncSession, now: datetime, look_ahead: timedelta
) -> list[ReminderRow]:
    """Current, active subscriptions of users who are not blocked, near their expiry."""
    stmt = (
        select(
            Subscription.user_id,
            Subscription.user_remna_id,
            Subscription.expire_at,
            Subscription.is_trial,
            Subscription.created_at,
        )
        .join(User, User.current_subscription_id == Subscription.id)
        .where(
            Subscription.status == SubscriptionStatus.ACTIVE,
            User.is_blocked.is_(False),
            User.is_bot_blocked.is_(False),
            Subscription.expire_at > now - EXPIRED_GRACE,
            Subscription.expire_at <= now + look_ahead,
        )
    )
    result = await session.execute(stmt)
    return [ReminderRow(*row) for row in result.all()]


class RenewalReminders:
    """Re-evaluate eligibility each minute, including before a retry."""

    def __init__(
        self,
        load_rows: Callable[[datetime, timedelta], Awaitable[Iterable[ReminderRow]]],
        user_dao: UserDao,
        deliver: Callable[[UserEvent], Awaitable[bool | None]],
        log: ReminderLog,
        hours_before: Iterable[int] = DEFAULT_REMINDER_HOURS_BEFORE,
        now: Callable[[], datetime] = datetime_now,
    ) -> None:
        self.hours_before = tuple(sorted(set(hours_before), reverse=True))
        self.load_rows = load_rows
        self.user_dao = user_dao
        self.deliver = deliver
        self.log = log
        self.now = now

    def _stage(self, row: ReminderRow, now: datetime) -> str | None:
        hours = self.hours_before
        if row.is_trial and row.created_at is not None:
            # A trial must outlast the reminder window. Allow for timestamp rounding.
            duration = row.expire_at - row.created_at
            hours = tuple(h for h in hours if duration > h * HOUR + timedelta(minutes=1))
        return stage_for(row.expire_at, now, hours)

    async def run(self) -> int:
        now = self.now()
        sent = 0
        look_ahead = max(self.hours_before, default=0) * HOUR
        for row in await self.load_rows(now, look_ahead):
            stage = self._stage(row, now)
            if stage is None:
                continue
            key = reminder_key(row, stage)
            if not await self.log.claim(key):
                continue
            user = await self.user_dao.get_by_id(row.user_id)
            if user is None or user.telegram_id is None:
                await self.log.finish(key, "skipped")
                continue
            try:
                accepted = await self.deliver(build_event(stage, row, user))
            except (TelegramNetworkError, TelegramServerError, TelegramRetryAfter) as exc:
                delay = exc.retry_after if isinstance(exc, TelegramRetryAfter) else 0
                if await self.log.retry(key, delay):
                    logger.warning("Temporary reminder failure, retry scheduled")
                    continue
                accepted = False
            except Exception as exc:
                logger.error("Reminder delivery failed ({})", type(exc).__name__)
                accepted = False
            if accepted is None:
                await self.log.finish(key, "skipped")
            elif accepted:
                await self.log.finish(key, "accepted")
                sent += 1
            else:
                await self.log.finish(key, "failed")
                await self.log.alert()
        return sent
