import os
from datetime import datetime, timedelta, timezone
from typing import Iterable, Optional
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import pytest
from aiogram.exceptions import TelegramNetworkError
from aiogram.methods import SendMessage
from redis.asyncio import Redis

from src.application.dto import UserDto
from src.application.events import SubscriptionExpiredEvent, SubscriptionExpiresEvent
from src.core.config import AppConfig
from src.core.enums import SubscriptionStatus, UserNotificationType
from src.infrastructure.database import local_state
from src.infrastructure.dobby.config import DobbyConfig
from src.infrastructure.dobby.reminders import (
    EXPIRED,
    RedisReminderLog,
    ReminderRow,
    RenewalReminders,
    reminder_key,
    stage_for,
)
from src.infrastructure.dobby.signals import PREFIX
from src.infrastructure.dobby.snapshot import SubscriptionRow, build_snapshot
from src.infrastructure.services.notification import NotificationService

NOW = datetime(2026, 11, 20, 12, 0, tzinfo=timezone.utc)
H = timedelta(hours=1)
USER = UserDto(id=7, telegram_id=1001, name="Test")


class MemoryLog:
    def __init__(self) -> None:
        self.keys: set[str] = set()

    async def claim(self, key: str) -> bool:
        if key in self.keys:
            return False
        self.keys.add(key)
        return True

    async def finish(self, key, outcome):
        pass


class Publisher:
    def __init__(self) -> None:
        self.events: list[object] = []

    async def publish(self, event: object) -> bool:
        self.events.append(event)
        return True


class Users:
    async def get_by_id(self, user_id: int) -> Optional[UserDto]:
        return USER if user_id == USER.id else None


def job(
    rows: list[ReminderRow],
    log: MemoryLog,
    publisher: Publisher,
    now: datetime = NOW,
    hours_before: tuple[int, ...] = (72, 24),
) -> RenewalReminders:
    async def load(at: datetime, look_ahead: timedelta) -> Iterable[ReminderRow]:
        return [r for r in rows if r.expire_at <= at + look_ahead]

    return RenewalReminders(
        load,
        Users(),  # type: ignore[arg-type]
        publisher.publish,
        log,
        hours_before=hours_before,
        now=lambda: now,
    )


def row(expire_at: datetime, is_trial: bool = False, sub: Optional[UUID] = None) -> ReminderRow:
    return ReminderRow(USER.id, sub or uuid4(), expire_at, is_trial)


@pytest.mark.parametrize(
    ("left", "stage"),
    [
        (80 * H, None),
        (72 * H + timedelta(seconds=1), None),
        (72 * H, "before_72h"),
        (48 * H, "before_72h"),  # no 48 h reminder
        (25 * H, "before_72h"),
        (24 * H, "before_24h"),
        (timedelta(minutes=1), "before_24h"),
        (timedelta(0), EXPIRED),
        (-23 * H, EXPIRED),
        (-24 * H, None),
    ],
)
def test_each_threshold(left: timedelta, stage: Optional[str]) -> None:
    assert stage_for(NOW + left, NOW) == stage


def test_defaults_are_3_days_and_1_day() -> None:
    assert DobbyConfig().reminder_hours_before == [72, 24]


def test_custom_thresholds() -> None:
    assert stage_for(NOW + 100 * H, NOW, hours_before=(120, 12)) == "before_120h"
    assert stage_for(NOW + 11 * H, NOW, hours_before=(120, 12)) == "before_12h"
    assert stage_for(NOW + 130 * H, NOW, hours_before=(120, 12)) is None


@pytest.mark.parametrize("left", [timedelta(seconds=1), timedelta(0), -timedelta(seconds=1)])
def test_expired_reminder_matches_the_export_cut_off(left: timedelta) -> None:
    sub = uuid4()
    exported = build_snapshot(
        [SubscriptionRow(sub, SubscriptionStatus.ACTIVE, NOW + left, False)], now=NOW
    )
    expired_reminder = stage_for(NOW + left, NOW) == EXPIRED
    assert expired_reminder == (exported == [])


async def test_events_carry_remnashop_texts_and_settings() -> None:
    publisher = Publisher()
    rows = [row(NOW + 60 * H), row(NOW + 2 * H, is_trial=True), row(NOW - H)]
    assert await job(rows, MemoryLog(), publisher).run() == 3

    in3, in1, expired = publisher.events
    assert isinstance(in3, SubscriptionExpiresEvent) and in3.day == 3
    assert in3.notification_type == UserNotificationType.EXPIRES_IN_3_DAYS
    assert isinstance(in1, SubscriptionExpiresEvent) and in1.day == 1 and in1.is_trial
    assert in1.notification_type == UserNotificationType.EXPIRES_IN_1_DAY
    assert isinstance(expired, SubscriptionExpiredEvent)


async def test_no_duplicates_across_runs_and_restarts() -> None:
    log, publisher = MemoryLog(), Publisher()  # the log is Redis: it survives restarts
    rows = [row(NOW + 30 * H)]

    await job(rows, log, publisher).run()
    await job(rows, log, publisher, now=NOW + timedelta(minutes=1)).run()
    await job(rows, log, Publisher()).run()  # a fresh process after a restart

    assert len(publisher.events) == 1


async def test_exactly_three_reminders_as_time_passes() -> None:
    log, publisher = MemoryLog(), Publisher()
    rows = [row(NOW + 100 * H)]
    for minutes in range(0, 7 * 24 * 60, 15):
        await job(rows, log, publisher, now=NOW + timedelta(minutes=minutes)).run()

    kinds = [(type(e).__name__, getattr(e, "day", None)) for e in publisher.events]
    assert kinds == [
        ("SubscriptionExpiresEvent", 3),
        ("SubscriptionExpiresEvent", 1),
        ("SubscriptionExpiredEvent", None),
    ]


async def test_renewal_starts_the_reminders_over() -> None:
    log, publisher = MemoryLog(), Publisher()
    sub = uuid4()
    await job([row(NOW + 20 * H, sub=sub)], log, publisher).run()

    # Renewed by 30 days, later the new expiry is 20 h away again.
    later = NOW + 30 * 24 * H
    await job([row(later + 20 * H, sub=sub)], log, publisher, now=later).run()

    assert len(publisher.events) == 2


async def test_only_latest_stage_after_downtime() -> None:
    publisher = Publisher()
    await job([row(NOW + 5 * H)], MemoryLog(), publisher).run()
    assert len(publisher.events) == 1
    assert getattr(publisher.events[0], "day") == 1


def test_key_depends_on_subscription_expiry_and_stage() -> None:
    sub = uuid4()
    a = reminder_key(row(NOW, sub=sub), "before_24h")
    assert a != reminder_key(row(NOW + H, sub=sub), "before_24h")
    assert a != reminder_key(row(NOW, sub=sub), EXPIRED)
    assert a == reminder_key(row(NOW, sub=sub), "before_24h")


@pytest.mark.skipif(os.getenv("DOBBY_DB_TESTS") != "1", reason="needs Redis")
async def test_redis_log_records_once() -> None:
    redis = Redis.from_url(AppConfig.get().redis.dsn)
    try:
        log = RedisReminderLog(redis)
        key = f"test:{uuid4()}"
        assert await log.claim(key) is True
        assert await RedisReminderLog(redis).claim(key) is False  # another process
        assert await redis.ttl(f"dobby:reminder:{key}") > 0
    finally:
        await redis.aclose()


@pytest.mark.parametrize("days,expected", [(3, [1, 0]), (16, [3, 1, 0])])
async def test_trial_schedule(days, expected):
    end = NOW + timedelta(days=days)
    trial = row(end, is_trial=True)._replace(created_at=NOW)
    log, publisher = MemoryLog(), Publisher()
    for at in (NOW, NOW + H, end - 72 * H, end - 24 * H, end):
        await job([trial], log, publisher, now=at).run()
    assert [getattr(event, "day", 0) for event in publisher.events] == expected


@pytest.mark.parametrize("recover", [True, False])
async def test_delivery_survives_restart_without_duplicate_alerts(tmp_path, monkeypatch, recover):
    monkeypatch.setenv("DOBBY_OPERATIONS_ALERTS", "1")
    clock = 1000000
    monkeypatch.setattr(local_state.time, "time", lambda: clock)
    path = tmp_path / "test.sqlite"
    local_state.initialize(local_state.state_path(path))
    reminder = row(NOW + 12 * H)
    service = MagicMock(spec=NotificationService)
    service.settings_dao = AsyncMock()
    service.settings_dao.get.return_value = MagicMock()
    error = TelegramNetworkError(method=SendMessage(chat_id=1, text="test"), message="offline")
    service._send_message = AsyncMock(side_effect=[error, object() if recover else error, error])
    service._resolve_keyboard.return_value = None
    service.event_publisher = AsyncMock()
    service.notify_user = AsyncMock()
    for offset in (0, 10, 61, 110, 182, 400):
        clock = 1000000 + offset
        store = local_state.LocalState(path)
        worker = job([reminder], MemoryLog(), Publisher(), now=NOW + timedelta(seconds=offset))
        worker.log = RedisReminderLog(store)
        worker.deliver = lambda event: NotificationService.send_reminder(service, event)
        await worker.run()
    assert service._send_message.await_count == (2 if recover else 3)
    service.notify_user.assert_not_awaited()
    service.event_publisher.publish.assert_not_awaited()
    assert await store.get(PREFIX + "count:reminder") == (None if recover else "1")
    key = reminder_key(reminder, "before_24h")
    assert await store.get("dobby:reminder:" + key) == ("accepted" if recover else "failed")
