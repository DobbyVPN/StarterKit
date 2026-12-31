"""End-to-end sales, keys and analytics on temporary SQLite and optional PostgreSQL."""
# ruff: noqa: PLC0415

import random
from datetime import timedelta
from pathlib import Path
from typing import AsyncIterator
from uuid import UUID, uuid4

import pytest
import yaml
from dishka import AsyncContainer, Provider, Scope, make_async_container, provide
from sqlalchemy import bindparam

from src.infrastructure.database.models import Transaction
from src.infrastructure.database.models.portable import timestamp_type
from tests.dobby.database import DATABASES, storage


class NoopTrigger:
    async def request(self) -> None:
        return None


class RecordingPublisher:
    """Keeps events instead of sending Telegram notifications."""

    def __init__(self) -> None:
        self.events: list[object] = []

    async def publish(self, event: object) -> None:
        self.events.append(event)


@pytest.fixture(params=DATABASES)
async def container(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[AsyncContainer]:
    monkeypatch.setenv("DOBBY_EXPORT_PATH", str(tmp_path / "users.sls"))
    monkeypatch.setenv("DOBBY_SUBSCRIPTION_URL_TEMPLATE", "https://sub.example.invalid/{id}")

    from aiogram_dialog import BgManagerFactory

    from src.application.common import EventPublisher
    from src.core.config import AppConfig
    from src.infrastructure.di.providers import get_taskiq_providers
    from src.infrastructure.dobby.backend import ExportTrigger

    class TestOverrides(Provider):
        scope = Scope.APP

        @provide
        def trigger(self) -> ExportTrigger:
            return NoopTrigger()

        @provide
        def publisher(self) -> EventPublisher:
            return RecordingPublisher()  # type: ignore[return-value]

    container = make_async_container(
        *get_taskiq_providers(),
        TestOverrides(),
        storage(tmp_path, monkeypatch, request.param),
        context={AppConfig: AppConfig.get(), BgManagerFactory: object()},
        skip_validation=True,
    )
    from tests.dobby.seller import open_test_sales

    async with container(scope=Scope.REQUEST) as request:
        await open_test_sales(request)
    yield container
    await container.close()


async def export(container: AsyncContainer) -> set[str]:
    from src.infrastructure.dobby.config import DobbyConfig
    from src.infrastructure.dobby.export_job import UserExportJob

    async with container(scope=Scope.REQUEST) as request:
        job = await request.get(UserExportJob)
        await job.run(force=True)
        path = (await request.get(DobbyConfig)).export_path
    return set(yaml.safe_load(path.read_text())["users"])


async def take_trial(container: AsyncContainer, user_id: int) -> str:
    """Grants a 3-day trial through remnashop's own use case; returns the login."""
    from src.application.common.dao import SubscriptionDao, UserDao
    from src.application.common.uow import UnitOfWork
    from src.application.dto import PlanSnapshotDto
    from src.application.use_cases.subscription.commands.purchase import (
        ActivateTrialSubscription,
        ActivateTrialSubscriptionDto,
    )
    from src.core.enums import PlanType

    plan = PlanSnapshotDto(
        id=0,
        name="Trial",
        type=PlanType.UNLIMITED,
        traffic_limit=0,
        device_limit=0,
        duration=3,
        is_trial=True,
    )
    async with container(scope=Scope.REQUEST) as request:
        uow, user_dao = await request.get(UnitOfWork), await request.get(UserDao)
        async with uow:
            await user_dao.set_trial_available(user_id, True)
            await uow.commit()
        user = await user_dao.get_by_id(user_id)
        assert user is not None
        await (await request.get(ActivateTrialSubscription)).system(
            ActivateTrialSubscriptionDto(user=user, plan=plan)
        )
        sub = await (await request.get(SubscriptionDao)).get_current(user_id)
        assert sub is not None
        assert sub.url == f"https://sub.example.invalid/{UUID(str(sub.user_remna_id)).hex}"
        return UUID(str(sub.user_remna_id)).hex


async def test_subscription_lifecycle_reaches_the_file(container: AsyncContainer) -> None:
    from src.application.common.dao import SubscriptionDao, UserDao
    from src.application.common.uow import UnitOfWork
    from src.application.dto import UserDto
    from src.application.use_cases.subscription.commands.management import (
        AddSubscriptionDuration,
        AddSubscriptionDurationDto,
        DeleteSubscription,
        ToggleSubscriptionStatus,
    )
    from src.core.utils.time import datetime_now

    telegram_id = random.randint(10**12, 10**13)

    async with container(scope=Scope.REQUEST) as request:
        uow, user_dao = await request.get(UnitOfWork), await request.get(UserDao)
        async with uow:
            user = await user_dao.create(
                UserDto(telegram_id=telegram_id, name="Test", referral_code=f"t{telegram_id}")
            )
            # Another active user, so the list never becomes empty: the bot does not upload an
            # empty list.
            bystander = await user_dao.create(
                UserDto(telegram_id=telegram_id + 1, name="Other", referral_code=f"o{telegram_id}")
            )
            await uow.commit()
    await take_trial(container, bystander.id)

    async def toggle_block() -> None:
        async with container(scope=Scope.REQUEST) as request:
            uow, user_dao = await request.get(UnitOfWork), await request.get(UserDao)
            async with uow:
                await user_dao.toggle_blocked_status(user.id)
                await uow.commit()

    try:
        # Create: a new user takes the trial and gets a login.
        login = await take_trial(container, user.id)
        assert login in await export(container)

        # Update: an admin adds 10 days. Same login.
        async with container(scope=Scope.REQUEST) as request:
            add = await request.get(AddSubscriptionDuration)
            await add.system(AddSubscriptionDurationDto(user_id=user.id, days=10))
            sub = await (await request.get(SubscriptionDao)).get_current(user.id)
            assert sub is not None and UUID(str(sub.user_remna_id)).hex == login
        assert login in await export(container)

        # Disable and enable again.
        async with container(scope=Scope.REQUEST) as request:
            await (await request.get(ToggleSubscriptionStatus)).system(user.id)
        assert login not in await export(container)
        async with container(scope=Scope.REQUEST) as request:
            await (await request.get(ToggleSubscriptionStatus)).system(user.id)
        assert login in await export(container)

        # Block the user in the bot, then unblock.
        await toggle_block()
        assert login not in await export(container)
        await toggle_block()
        assert login in await export(container)

        # Expire: the date passes, the login drops out of the file.
        async with container(scope=Scope.REQUEST) as request:
            uow = await request.get(UnitOfWork)
            subscription_dao = await request.get(SubscriptionDao)
            async with uow:
                sub = await subscription_dao.get_current(user.id)
                assert sub is not None
                sub.expire_at = datetime_now() - timedelta(minutes=1)
                await subscription_dao.update(sub)
                await uow.commit()
        assert login not in await export(container)

        # A new subscription after expiry keeps the login.
        assert await take_trial(container, user.id) == login
        assert login in await export(container)

        # Admin deletes the subscription: out of the file.
        async with container(scope=Scope.REQUEST) as request:
            await (await request.get(DeleteSubscription)).system(user.id)
        assert login not in await export(container)

        # A new subscription after delete keeps the login too.
        assert await take_trial(container, user.id) == login
        assert login in await export(container)
    finally:
        async with container(scope=Scope.REQUEST) as request:
            uow, user_dao = await request.get(UnitOfWork), await request.get(UserDao)
            async with uow:
                await user_dao.delete(user.id)
                await user_dao.delete(bystander.id)
                await uow.commit()


async def test_reminders_skip_blocked_and_deleted(container: AsyncContainer) -> None:
    from src.application.common import EventPublisher
    from src.application.common.dao import UserDao
    from src.application.common.uow import UnitOfWork
    from src.application.dto import UserDto
    from src.application.use_cases.subscription.commands.management import DeleteSubscription
    from src.infrastructure.dobby.reminders import RenewalReminders

    telegram_id = random.randint(10**12, 10**13)
    async with container(scope=Scope.REQUEST) as request:
        uow, user_dao = await request.get(UnitOfWork), await request.get(UserDao)
        async with uow:
            user = await user_dao.create(
                UserDto(telegram_id=telegram_id, name="Remind", referral_code=f"m{telegram_id}")
            )
            await uow.commit()

    async def run_reminders() -> int:
        async with container(scope=Scope.REQUEST) as request:
            job = await request.get(RenewalReminders)

            async def record(event):
                await (await container.get(EventPublisher)).publish(event)
                return True

            job.deliver = record
            job.now = lambda: now
            return await job.run()

    async def toggle_block() -> None:
        async with container(scope=Scope.REQUEST) as request:
            uow, user_dao = await request.get(UnitOfWork), await request.get(UserDao)
            async with uow:
                await user_dao.toggle_blocked_status(user.id)
                await uow.commit()

    try:
        from src.core.utils.time import datetime_now

        await take_trial(container, user.id)
        now = datetime_now()
        assert await run_reminders() == 0
        now += timedelta(days=2, minutes=1)

        await toggle_block()
        assert await run_reminders() == 0  # blocked: nothing
        await toggle_block()

        assert await run_reminders() == 1  # the 1-day reminder
        assert await run_reminders() == 0  # not twice
        publisher = await container.get(EventPublisher)
        assert type(publisher.events[-1]).__name__ == "SubscriptionExpiresEvent"  # type: ignore[attr-defined]

        async with container(scope=Scope.REQUEST) as request:
            await (await request.get(DeleteSubscription)).system(user.id)
        assert await run_reminders() == 0  # deleted: nothing
    finally:
        async with container(scope=Scope.REQUEST) as request:
            uow, user_dao = await request.get(UnitOfWork), await request.get(UserDao)
            async with uow:
                await user_dao.delete(user.id)
                await uow.commit()


async def test_owner_snapshot_database(container: AsyncContainer) -> None:
    import json

    from src.core.utils.time import datetime_now
    from src.infrastructure.dobby.admin import AdminSummaryService
    from src.infrastructure.dobby.overview import snapshot

    async with container(scope=Scope.REQUEST) as request:
        service = await request.get(AdminSummaryService)
        result = json.loads(await snapshot(service, datetime_now()))
        assert result["total"] >= result["active"] >= result["trial"]
        assert len(result["rows"]) == 3
        assert all(len(row) == 6 for row in result["rows"])


@pytest.mark.parametrize("remaining_hours", [37, -1])
async def test_trial_conversion(container: AsyncContainer, remaining_hours: int) -> None:
    from dataclasses import replace

    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import AsyncSession

    from src.application.common.dao import SubscriptionDao, TransactionDao, UserDao
    from src.application.common.uow import UnitOfWork
    from src.application.dto import UserDto
    from src.application.use_cases.subscription.commands.purchase import (
        ActivateTrialSubscription,
        ActivateTrialSubscriptionDto,
        PurchaseSubscription,
        PurchaseSubscriptionDto,
    )
    from src.core.enums import TransactionStatus
    from src.core.exceptions import TrialNotAvailableError
    from src.core.utils.time import datetime_now
    from tests.dobby.test_payment_check import make_tx

    telegram_id = random.randint(10**12, 10**13)
    async with container(scope=Scope.REQUEST) as request:
        uow, users = await request.get(UnitOfWork), await request.get(UserDao)
        async with uow:
            user = await users.create(
                UserDto(telegram_id=telegram_id, name="Trial", referral_code=f"t{telegram_id}")
            )
            await uow.commit()
    await take_trial(container, user.id)
    async with container(scope=Scope.REQUEST) as request:
        sub = await (await request.get(SubscriptionDao)).get_current(user.id)
        assert sub and sub.is_trial
        stale = replace(user, is_trial_available=True)
        with pytest.raises(TrialNotAvailableError):
            await (await request.get(ActivateTrialSubscription)).system(
                ActivateTrialSubscriptionDto(stale, sub.plan_snapshot)
            )
    async with container(scope=Scope.REQUEST) as request:
        dao = await request.get(SubscriptionDao)
        sub = await dao.get_current(user.id)
        assert sub
        now = datetime_now()
        sub.expire_at = now + timedelta(hours=remaining_hours)
        expected = max(now, sub.expire_at) + timedelta(days=30)
        plan = replace(sub.plan_snapshot, is_trial=False, duration=30, device_limit=4)
        payments = await request.get(TransactionDao)
        session = await request.get(AsyncSession)
        txn = await payments.create(
            replace(make_tx(user_id=user.id), plan_snapshot=plan, created_at=now)
        )
        await payments.transition_status(
            txn.payment_id, TransactionStatus.COMPLETED, [TransactionStatus.PENDING]
        )
        await session.commit()
        check = text("SELECT awaiting_access_at FROM transactions WHERE payment_id=:id").bindparams(
            bindparam("id", type_=Transaction.payment_id.type)
        )
        assert await session.scalar(check, {"id": txn.payment_id}) is not None
        await (await request.get(PurchaseSubscription)).system(
            PurchaseSubscriptionDto(user, txn, sub)
        )
        assert await session.scalar(check, {"id": txn.payment_id}) is None
        paid = await dao.get_current(user.id)
        assert paid and not paid.is_trial and paid.device_limit == 4
        assert paid.url == sub.url and paid.user_remna_id == sub.user_remna_id
        assert expected <= paid.expire_at < expected + timedelta(seconds=5)
        fresh = await (await request.get(UserDao)).get_by_id(user.id)
        assert fresh and not fresh.is_trial_available


async def test_one_time_promocode(container: AsyncContainer) -> None:
    from src.application.common.dao import UserDao
    from src.application.common.uow import UnitOfWork
    from src.application.dto import UserDto
    from src.application.use_cases.promocode.commands.activate import (
        ActivatePromocode,
        ActivatePromocodeDto,
    )
    from src.application.use_cases.promocode.commands.manage import (
        CreatePromocode,
        CreatePromocodeDto,
    )
    from src.core.enums import PromocodeRewardType
    from src.core.exceptions import PromocodeAlreadyActivatedError

    tid = random.randint(10**12, 10**13)
    code = f"TEST{tid}"
    async with container(scope=Scope.REQUEST) as req:
        uow, users = await req.get(UnitOfWork), await req.get(UserDao)
        async with uow:
            user = await users.create(
                UserDto(telegram_id=tid, name="Promo", referral_code=f"p{tid}")
            )
            await uow.commit()
        await (await req.get(CreatePromocode)).system(
            CreatePromocodeDto(
                code=code, reward_type=PromocodeRewardType.PURCHASE_DISCOUNT, reward=10
            )
        )
        activate = await req.get(ActivatePromocode)
        await activate(user, ActivatePromocodeDto(code=code, user=user))
    async with container(scope=Scope.REQUEST) as req:
        fresh = await (await req.get(UserDao)).get_by_id(user.id)
        assert fresh and fresh.purchase_discount == 10
        with pytest.raises(PromocodeAlreadyActivatedError):
            await (await req.get(ActivatePromocode))(
                fresh, ActivatePromocodeDto(code=code, user=fresh)
            )


async def test_customer_milestones(container: AsyncContainer) -> None:
    import hashlib
    import json

    from sqlalchemy import text

    from src.application.common.dao import UserDao
    from src.application.common.uow import UnitOfWork
    from src.application.dto import UserDto
    from src.core.utils.time import datetime_now
    from src.infrastructure.dobby.admin import AdminSummaryService
    from src.infrastructure.dobby.milestones import cohort, first_connection, record_event

    since = datetime_now()
    telegram_id = random.randint(10**12, 10**13)
    async with container(scope=Scope.REQUEST) as request:
        uow, dao = await request.get(UnitOfWork), await request.get(UserDao)
        async with uow:
            user = await dao.create(
                UserDto(telegram_id=telegram_id, name="Test", referral_code=f"m{telegram_id}")
            )
            await uow.commit()
    login = await take_trial(container, user.id)
    first = datetime_now()
    later = datetime_now()
    async with container(scope=Scope.REQUEST) as request:
        service = await request.get(AdminSummaryService)
        db = service.session
        assert await cohort(service, since, datetime_now()) == [1, 1, 0, 0, 0, 0]
        assert await first_connection(service, user.id) == ""
        event = {
            "login_hash": hashlib.sha256(login.encode()).hexdigest(),
            "event": "connected",
            "at": later.isoformat(),
        }
        for bad in (
            {"event": "probe"},
            {"login_hash": "0" * 64},
            {"at": since.isoformat()},
            {"at": (later + timedelta(days=1)).isoformat()},
            {"ip": "unexpected"},
        ):
            with pytest.raises(ValueError):
                await record_event(db, json.dumps(event | bad))
        for at in (later, first, later):
            await record_event(db, json.dumps(event | {"at": at.isoformat()}))
        assert (
            await db.scalar(
                text("select connected_at from customer_milestones where user_id=:u").columns(
                    connected_at=timestamp_type
                ),
                {"u": user.id},
            )
            == first
        )
        assert await cohort(service, since, datetime_now()) == [1, 1, 0, 1, 0, 0]
        await record_event(db, json.dumps(event | {"event": "configured"}))
        await db.execute(
            text("update subscriptions set is_trial=false where user_id=:u"), {"u": user.id}
        )
        for flag, amount in [(True, 199), (False, 0)]:
            await db.execute(
                Transaction.__table__.insert().values(
                    user_id=user.id,
                    payment_id=uuid4(),
                    status="COMPLETED",
                    is_test=flag,
                    purchase_type="RENEW",
                    gateway_type="YOOKASSA",
                    pricing={"final_amount": amount},
                    currency="RUB",
                    plan_snapshot={},
                )
            )
        assert await cohort(service, since, datetime_now()) == [1, 1, 1, 1, 0, 0]
        await db.execute(
            Transaction.__table__.update()
            .where(Transaction.user_id == user.id)
            .values(is_test=False, pricing={"final_amount": 199})
        )
        assert await cohort(service, since, datetime_now()) == [1, 1, 1, 1, 1, 1]
        await db.execute(
            text("update transactions set status='REFUNDED' where user_id=:u"), {"u": user.id}
        )
        assert await cohort(service, since, datetime_now()) == [1, 1, 1, 1, 0, 0]
        await db.rollback()


async def test_seller_alerts_persist_independently(container: AsyncContainer) -> None:
    from src.application.common.dao import SettingsDao
    from src.application.use_cases.settings.commands.notifications import ToggleNotification
    from src.core.enums import SystemNotificationType, UserNotificationType
    from src.telegram.routers.dashboard.remnashop.notifications.getters import SELLER_ALERTS

    async def flags():
        async with container(scope=Scope.REQUEST) as request:
            settings = await (await request.get(SettingsDao)).get()
            return {
                k: settings.notifications.is_enabled(k)
                for k in (*SystemNotificationType, *UserNotificationType)
            }

    original = await flags()
    for kind in SELLER_ALERTS:
        async with container(scope=Scope.REQUEST) as request:
            await (await request.get(ToggleNotification)).system(kind)
        assert await flags() == original | {kind: not original[kind]}
        async with container(scope=Scope.REQUEST) as request:
            await (await request.get(ToggleNotification)).system(kind)
        assert await flags() == original


async def test_ad_link_tracks_activations_and_non_test_sales(container: AsyncContainer) -> None:
    from decimal import Decimal
    from uuid import uuid4

    from src.application.common.dao import AdLinkDao, TransactionDao, UserDao
    from src.application.common.uow import UnitOfWork
    from src.application.dto import (
        AdLinkDto,
        AdLinkStatsDto,
        PlanSnapshotDto,
        PriceDetailsDto,
        TransactionDto,
        UserDto,
    )
    from src.core.enums import Currency, PaymentGatewayType, PurchaseType, TransactionStatus

    base = random.randint(10**12, 10**13)
    async with container(scope=Scope.REQUEST) as request:
        links = await request.get(AdLinkDao)
        users = await request.get(UserDao)
        uow = await request.get(UnitOfWork)
        async with uow:
            link = await links.create(AdLinkDto(name="Campaign", code=f"ad{base}"))
            customers = [
                await users.create(
                    UserDto(
                        telegram_id=base + i,
                        name="Customer",
                        referral_code=f"r{base + i}",
                        ad_link_id=link.id,
                    )
                )
                for i in range(5)
            ]
            await uow.commit()
    converted, trial_only, direct, pending, tester = customers
    try:
        await take_trial(container, converted.id)
        await take_trial(container, trial_only.id)
        async with container(scope=Scope.REQUEST) as request:
            users = await request.get(UserDao)
            payments = await request.get(TransactionDao)
            uow = await request.get(UnitOfWork)
            async with uow:
                # Direct sales disable eligibility, but never start a trial.
                await users.set_trial_available(direct.id, False)
                for customer, price, status, kind, is_test in (
                    (converted, 300, TransactionStatus.COMPLETED, PurchaseType.NEW, False),
                    (converted, 400, TransactionStatus.COMPLETED, PurchaseType.RENEW, False),
                    (direct, 200, TransactionStatus.COMPLETED, PurchaseType.NEW, False),
                    (pending, 500, TransactionStatus.PENDING, PurchaseType.NEW, False),
                    (trial_only, 300, TransactionStatus.CANCELED, PurchaseType.NEW, False),
                    (trial_only, 10, TransactionStatus.COMPLETED, PurchaseType.NEW, True),
                    (tester, 10, TransactionStatus.COMPLETED, PurchaseType.NEW, True),
                    (tester, 0, TransactionStatus.COMPLETED, PurchaseType.NEW, False),
                ):
                    await payments.create(
                        TransactionDto(
                            payment_id=uuid4(),
                            user_id=customer.id,
                            status=status,
                            purchase_type=kind,
                            gateway_type=PaymentGatewayType.YOOKASSA,
                            currency=Currency.RUB,
                            is_test=is_test,
                            plan_snapshot=PlanSnapshotDto.test(),
                            pricing=PriceDetailsDto(
                                original_amount=Decimal(price),
                                discount_percent=0,
                                final_amount=Decimal(price),
                            ),
                        )
                    )
                await uow.commit()
        async with container(scope=Scope.REQUEST) as request:
            stats = await (await request.get(AdLinkDao)).get_stats(link.id)
            assert stats == AdLinkStatsDto(
                registrations=5, trials=2, buyers=2, trial_buyers=1, revenue={"₽": 900.0}
            )
            assert stats.reg_to_buy_rate == 40
            assert stats.trial_to_buy_rate == 50
    finally:
        async with container(scope=Scope.REQUEST) as request:
            users = await request.get(UserDao)
            uow = await request.get(UnitOfWork)
            async with uow:
                for customer in customers:
                    await users.delete(customer.id)
                await (await request.get(AdLinkDao)).delete(link.id)
                await uow.commit()
