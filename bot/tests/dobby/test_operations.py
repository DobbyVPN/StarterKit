from types import SimpleNamespace
from unittest.mock import AsyncMock

from dishka import Scope
from sqlalchemy import bindparam, text
from sqlalchemy.ext.asyncio import AsyncSession

from src.application.common.dao import TransactionDao
from src.core.enums import TransactionStatus
from src.infrastructure.database.models import Transaction
from src.infrastructure.dobby.operations import Alerts, stage, watchdog
from src.infrastructure.dobby.signals import PREFIX
from src.infrastructure.services.notification import NotificationService
from tests.dobby import test_db_flow
from tests.dobby.test_payment_check import make_checker, make_tx
from tests.dobby.test_promocode_flow import buyer

container = test_db_flow.container


class Cache(dict):
    async def get(self, key):
        return super().get(key)

    async def mget(self, keys):
        return [await self.get(k) for k in keys]

    async def set(self, key, value):
        self[key] = value

    async def delete(self, key):
        self.pop(key, None)

    async def incr(self, key):
        self[key] = int(await self.get(key) or 0) + 1

    async def exists(self, key):
        return key in self


def setup():
    bot = AsyncMock()
    bot.send_message.return_value = SimpleNamespace(message_id=41)
    return Alerts(bot, 1, Cache())


async def test_one_card_across_restart_and_new_notification_at_threshold():
    alerts = setup()
    bot = alerts.bot

    async def tick(offset, count):
        await Alerts(bot, 1, alerts.redis).report(
            "keys", 10000 + offset, 10000 if count else 0, "Сбой", str(count), "Исправлено", 60
        )

    await tick(59, 1)
    bot.send_message.assert_not_called()
    await tick(60, 1)
    await tick(61, 1)
    await tick(62, 2)
    assert bot.send_message.call_count == 1
    assert bot.send_message.call_args.kwargs["protect_content"] is False
    assert bot.edit_message_text.call_args.kwargs["message_id"] == 41
    assert "1970" in bot.edit_message_text.call_args.kwargs["text"]
    await tick(900, 2)
    await tick(901, 2)
    assert bot.send_message.call_count == 2
    alerts.redis[PREFIX + "count:key"] = 1
    await tick(950, 0)
    await tick(960, 0)
    assert bot.send_message.call_count == 3
    assert "Без подтверждения — 1" in bot.send_message.call_args.kwargs["text"]
    assert [stage(n) for n in (899, 900, 1800, 3599, 3600, 7200)] == [0, 1, 2, 2, 3, 4]


async def test_unconfirmed_alert_and_recovery_retry():
    alerts = setup()
    send = alerts.bot.send_message
    send.side_effect = [
        TimeoutError(),
        SimpleNamespace(message_id=1),
        TimeoutError(),
        SimpleNamespace(message_id=2),
    ]
    for now, start in [(100, 100), (110, 100), (160, 100), (180, 0), (190, 0), (240, 0)]:
        await alerts.report("test", now, start, "title", "body", "ok")
    assert send.call_count == 4
    assert PREFIX + "incident:test" not in alerts.redis


async def test_dead_worker_and_polling_are_independent():
    alerts = setup()
    await watchdog(alerts, 1119, 1000, True)
    alerts.bot.send_message.assert_not_called()
    await watchdog(alerts, 1151, 1000, True)
    assert alerts.bot.send_message.call_count == 2
    for name in ["links", "payments", "reminders", "polling"]:
        alerts.redis[PREFIX + "tick:" + name] = 1160
    alerts.redis["starterkit:worker:tick"] = 1
    await watchdog(alerts, 1161, 1000, True)
    assert alerts.bot.send_message.call_count == 4


async def test_payment_sweep_reports_failed_check():
    tx = make_tx()
    checker, gateway, _ = make_checker([tx], {})
    gateway.fetch_transaction_status = AsyncMock(side_effect=TimeoutError())
    assert await checker.sweep() == 1
    gateway.fetch_transaction_status = AsyncMock(return_value=None)
    assert await checker.sweep() == 0


async def test_send_failures_grouped_without_customer_data(monkeypatch):
    monkeypatch.setenv("DOBBY_OPERATIONS_ALERTS", "1")
    alerts = setup()
    service = SimpleNamespace(redis=alerts.redis, _send_message=AsyncMock(return_value=None))
    for key in ["ntf-key-credited", "event-subscription.expiring", "ntf-key-promised"]:
        await NotificationService.notify_user(
            service, SimpleNamespace(telegram_id=543210), payload=SimpleNamespace(i18n_key=key)
        )
    await alerts.events(1000)
    await alerts.events(1400)
    assert alerts.bot.send_message.call_count == 1
    body = alerts.bot.send_message.call_args.kwargs["text"]
    assert "Ключ готов" in body and "напоминания" in body and "задержке" in body
    assert "543210" not in body + str(alerts.redis)


async def test_unapplied_payment_survives_rollback(container):
    user = await buyer(container)
    async with container(scope=Scope.REQUEST) as req:
        dao = await req.get(TransactionDao)
        session = await req.get(AsyncSession)
        tx = make_tx(user_id=user.id)
        await dao.create(tx)
        await dao.transition_status(
            tx.payment_id, TransactionStatus.COMPLETED, [TransactionStatus.PENDING]
        )
        await session.commit()

        async def pending():
            return await session.scalar(
                text("SELECT awaiting_access_at FROM transactions WHERE payment_id=:id").bindparams(
                    bindparam("id", type_=Transaction.payment_id.type)
                ),
                {"id": tx.payment_id},
            )

        await dao.access_applied(tx.payment_id)
        await session.rollback()
        assert await pending() is not None
        await dao.access_applied(tx.payment_id)
        await session.commit()
        assert await pending() is None
