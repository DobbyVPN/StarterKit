"""Promotional trials through the same PostgreSQL, Telegram and backend paths as sales."""

import asyncio
import os
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from adaptix import Retort
from dishka import Scope

from src.application.common.dao import AdLinkDao, PlanDao, SubscriptionDao, UserDao
from src.application.common.uow import UnitOfWork
from src.application.dto import AdLinkDto, PlanDto, PlanDurationDto, PlanPriceDto, PlanSnapshotDto
from src.application.use_cases.promocode.commands.manage import (
    InvalidPromocodeError,
    UpdatePromocode,
)
from src.application.use_cases.subscription.commands.purchase import (
    ActivateTrialSubscription,
    ActivateTrialSubscriptionDto,
)
from src.application.use_cases.user.commands.registration import GetOrCreateUser, GetOrCreateUserDto
from src.application.use_cases.user.queries.plans import GetAvailableTrial
from src.core.config import AppConfig
from src.core.constants import CONTAINER_KEY, USER_KEY
from src.core.enums import Currency, Locale, PlanAvailability, PlanType, Role
from src.core.enums import PromocodeRewardType as Reward
from src.core.exceptions import (
    PromocodeAlreadyActivatedError,
    PromocodeNotAvailableError,
    TrialNotAvailableError,
)
from src.infrastructure.di.providers.i18n import I18nProvider
from src.telegram.routers.menu.dialog import menu
from src.telegram.routers.subscription import promocode_handlers as ui
from tests.dobby import test_db_flow
from tests.dobby.test_promocode_flow import buyer, count, create, redeem

container = test_db_flow.container
pytestmark = pytest.mark.skipif(os.getenv("DOBBY_DB_TESTS") != "1", reason="needs Postgres")


async def offer(c, *users, price=0):
    async with c(scope=Scope.REQUEST) as req:
        uow = await req.get(UnitOfWork)
        async with uow:
            plan = await (await req.get(PlanDao)).create(
                PlanDto(
                    name=uuid4().hex[:12],
                    public_code=uuid4().hex[:10],
                    type=PlanType.UNLIMITED,
                    is_trial=True,
                    is_active=True,
                    availability=PlanAvailability.ALLOWED,
                    allowed_telegram_ids=[u.telegram_id for u in users],
                    durations=[
                        PlanDurationDto(
                            days=3,
                            prices=[PlanPriceDto(currency=Currency.RUB, price=Decimal(price))],
                        )
                    ],
                )
            )
            await uow.commit()
            return plan


async def available(c, user):
    async with c(scope=Scope.REQUEST) as req:
        fresh = await (await req.get(UserDao)).get_by_id(user.id)
        return await (await req.get(GetAvailableTrial)).system(fresh)


async def start(c, user, plan):
    async with c(scope=Scope.REQUEST) as req:
        snapshot = PlanSnapshotDto.from_plan(plan, plan.durations[0].days)
        await (await req.get(ActivateTrialSubscription)).system(
            ActivateTrialSubscriptionDto(user, snapshot)
        )


async def current(c, user):
    async with c(scope=Scope.REQUEST) as req:
        return await (await req.get(SubscriptionDao)).get_current(user.id)


async def test_trial_promo_button_and_start(container):
    async with container(scope=Scope.REQUEST) as req:
        uow = await req.get(UnitOfWork)
        async with uow:
            link = await (await req.get(AdLinkDao)).create(
                AdLinkDto(code=uuid4().hex[:12], name="NNM")
            )
            await uow.commit()
        user = await (await req.get(GetOrCreateUser)).system(
            GetOrCreateUserDto(
                telegram_id=uuid4().int % 10**13,
                username=None,
                full_name="Example",
                language_code="ru",
                ad_link_code=link.code,
            )
        )

    async def check_stats(trials):
        async with container(scope=Scope.REQUEST) as req:
            stats = await (await req.get(AdLinkDao)).get_stats(link.id)
            assert (stats.registrations, stats.trials, stats.buyers) == (1, trials, 0)

    other = await buyer(container)
    await offer(container, user, other)
    before = await available(container, user)
    assert before.durations[0].days == 3
    promo = await create(container, Reward.TRIAL, 14)
    notify = AsyncMock()
    async with container(scope=Scope.REQUEST) as req:

        async def dep(k, **kw):
            return notify if k == ui.Notifier else await req.get(k)

        manager = SimpleNamespace(
            dialog_data={},
            start_data=None,
            middleware_data={USER_KEY: user, CONTAINER_KEY: SimpleNamespace(get=dep)},
            start=AsyncMock(),
        )
        await ui.on_promocode_input(SimpleNamespace(text=promo.code), Mock(), manager)
        assert (await ui.getter_promocode(manager))["promo_reward"] == 14
        assert (await available(container, user)).durations[0].days == 3
        await ui.on_promocode_confirm(Mock(), Mock(), manager)
        assert (
            notify.notify_user.await_args.kwargs["payload"].i18n_key == "ntf-promocode.trial-ready"
        )
        manager.start.assert_awaited_once()
    assert await current(container, user) is None
    await check_stats(0)
    assert (await available(container, other)).durations[0].days == 3
    async with container(scope=Scope.REQUEST) as req:
        promo.reward = 21
        await (await req.get(UpdatePromocode)).system(promo)
    after = await available(container, user)
    assert after.durations[0].days == 14
    tr = (
        I18nProvider()
        .get_translator_hub(AppConfig.get(), Retort())
        .get_translator_by_locale(Locale.RU)
    )
    dm = Mock(
        middleware_data={
            USER_KEY: SimpleNamespace(role=Role.USER),
            CONTAINER_KEY: Mock(get=AsyncMock(return_value=tr)),
        }
    )
    for plan, label in [(before, "3 дня"), (after, "14 дней")]:
        data = {
            "sub_state": "NONE",
            "admin_view": False,
            "storefront": False,
            "trial_available": True,
            "trial_is_free": True,
            "free_trial_days": plan.durations[0].days,
            "support_url": "https://example.invalid",
            "row_1_buttons": [],
            "row_2_buttons": [],
            "row_3_buttons": [],
        }
        buttons = [b.text for row in await menu.keyboard.render_keyboard(data, dm) for b in row]
        assert any("Попробовать" in b and label in b for b in buttons), buttons
        assert any("промокод" in b for b in buttons)
    assert "14 дней" in tr.get("ntf-promocode.trial-ready", value=14)
    with pytest.raises(PromocodeAlreadyActivatedError):
        await redeem(container, user, promo)
    # Even a stale callback that still carries the old offer must grant the bonus.
    await start(container, user, before)
    sub = await current(container, user)
    await check_stats(1)
    assert sub.is_trial and sub.plan_snapshot.duration == 14
    assert abs((sub.expire_at - sub.created_at).total_seconds() - 14 * 86400) < 10
    assert await available(container, user) is None
    with pytest.raises(TrialNotAvailableError):
        await start(container, user, after)
    with pytest.raises(PromocodeAlreadyActivatedError):
        await redeem(container, user, await create(container, Reward.TRIAL, 30))


async def test_running_trial_promo(container):
    user = await buyer(container)
    await offer(container, user)
    await start(container, user, await available(container, user))
    before = await current(container, user)
    with pytest.raises(PromocodeNotAvailableError):
        await redeem(container, user, await create(container, Reward.TRIAL, 2))
    await redeem(container, user, await create(container, Reward.TRIAL, 14))
    after = await current(container, user)
    assert after.id == before.id and after.url == before.url and after.is_trial
    assert after.expire_at == before.created_at + timedelta(days=14)
    assert after.plan_snapshot.duration == 14
    assert await available(container, user) is None


async def test_trial_promo_race(container):
    user = await buyer(container)
    await offer(container, user)
    promos = [await create(container, Reward.TRIAL, days) for days in (14, 21)]
    results = await asyncio.gather(
        *(redeem(container, user, p) for p in promos), return_exceptions=True
    )
    assert sum(isinstance(r, PromocodeAlreadyActivatedError) for r in results) == 1
    assert sum([await count(container, p) for p in promos]) == 1
    assert (await available(container, user)).durations[0].days in (14, 21)


async def test_trial_promo_limits(container):
    user = await buyer(container)
    await offer(container, user, price=10)
    promo = await create(container, Reward.TRIAL, 14)
    with pytest.raises(PromocodeNotAvailableError):
        await redeem(container, user, promo)
    for value in (0, -1, 10000):
        with pytest.raises(InvalidPromocodeError):
            await create(container, Reward.TRIAL, value)
    with pytest.raises(InvalidPromocodeError):
        await create(container, Reward.TRIAL, 14, is_reusable=True)
    async with container(scope=Scope.REQUEST) as req:
        paid = (await req.get(Retort)).dump(
            PlanSnapshotDto(
                id=1,
                name="Paid",
                type=PlanType.UNLIMITED,
                traffic_limit=0,
                device_limit=0,
                duration=30,
            )
        )
    await redeem(
        container, user, await create(container, Reward.SUBSCRIPTION, None, plan_snapshot=paid)
    )
    before = await current(container, user)
    with pytest.raises(PromocodeNotAvailableError):
        await redeem(container, user, promo)
    assert (await current(container, user)).expire_at == before.expire_at
    assert await count(container, promo) == 0
