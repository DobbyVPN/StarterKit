"""Exercise Telegram drafts, real repositories and the local subscription backend."""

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

from src.application.common.dao import PlanDao, PromocodeDao, SubscriptionDao, UserDao
from src.application.common.uow import UnitOfWork
from src.application.dto import PlanDto, PlanSnapshotDto, PromocodeDto, UserDto
from src.application.services.pricing import PricingService
from src.application.use_cases.promocode.commands.activate import (
    ActivatePromocode,
    ActivatePromocodeDto,
)
from src.application.use_cases.promocode.commands.manage import (
    CreatePromocode,
    CreatePromocodeDto,
    UpdatePromocode,
)
from src.core.constants import USER_KEY
from src.core.enums import Currency, PlanType, PromocodeAvailability, Role
from src.core.enums import PromocodeRewardType as Reward
from src.core.exceptions import (
    PromocodeAlreadyActivatedError,
    PromocodeExpiredError,
    PromocodeNotAvailableError,
    PromocodeNotFoundError,
)
from src.core.utils.time import datetime_now
from src.telegram.routers.dashboard.promocodes import handlers as admin
from src.telegram.routers.dashboard.remnashop.plans import getters, handlers
from src.telegram.routers.subscription import promocode_handlers as ui
from tests.dobby import test_db_flow

container = test_db_flow.container

pytestmark = pytest.mark.skipif(os.getenv("DOBBY_DB_TESTS") != "1", reason="needs Postgres")


async def buyer(c):
    async with c(scope=Scope.REQUEST) as req:
        uow = await req.get(UnitOfWork)
        async with uow:
            user = await (await req.get(UserDao)).create(
                UserDto(
                    telegram_id=uuid4().int % 10**13, name="Test", referral_code=uuid4().hex[:12]
                )
            )
            await uow.commit()
        return user


async def create(c, kind=Reward.PURCHASE_DISCOUNT, reward=20, **options):
    async with c(scope=Scope.REQUEST) as req:
        return await (await req.get(CreatePromocode)).system(
            CreatePromocodeDto(code=uuid4().hex[:12], reward_type=kind, reward=reward, **options)
        )


async def redeem(c, user, promo):
    async with c(scope=Scope.REQUEST) as req:
        fresh = await (await req.get(UserDao)).get_by_id(user.id)
        return await (await req.get(ActivatePromocode))(
            fresh, ActivatePromocodeDto(code=" " + promo.code.lower() + " ", user=fresh)
        )


async def count(c, promo):
    async with c(scope=Scope.REQUEST) as req:
        return await (await req.get(PromocodeDao)).get_activations_count(promo.id)


async def test_admin_repeat_edit_and_pricing(container):
    user = await buyer(container)
    async with container(scope=Scope.REQUEST) as req:
        retort = await req.get(Retort)
        draft = PromocodeDto(
            code=uuid4().hex[:12],
            is_active=True,
            reward_type=Reward.PURCHASE_DISCOUNT,
            reward=20,
            max_activations=2,
        )
        manager = SimpleNamespace(
            dialog_data={},
            middleware_data={USER_KEY: UserDto(id=1, role=Role.OWNER, name="Admin")},
            start=AsyncMock(),
        )
        admin._save(manager, retort, draft)
        notify = AsyncMock()
        deps = {
            Retort: retort,
            admin.Notifier: notify,
            CreatePromocode: await req.get(CreatePromocode),
            UpdatePromocode: await req.get(UpdatePromocode),
        }
        di = SimpleNamespace(get=AsyncMock(side_effect=lambda k, **kw: deps[k]))
        manager.middleware_data["dishka_container"] = di
        for handler in (
            admin.on_toggle_active,
            admin.on_toggle_reusable,
            admin.on_promo_confirm,
            admin.on_promo_confirm,
        ):
            await handler(Mock(), Mock(), manager)
        promo = await (await req.get(PromocodeDao)).get_by_code(draft.code)
        assert promo.is_reusable and not promo.is_active
    with pytest.raises(PromocodeNotFoundError):
        await redeem(container, user, promo)
    async with container(scope=Scope.REQUEST) as req:
        promo.is_active = True
        await (await req.get(UpdatePromocode)).system(promo)
    for _ in range(2):
        await redeem(container, user, promo)
    with pytest.raises(PromocodeNotAvailableError):
        await redeem(container, user, promo)
    assert await count(container, promo) == 2
    async with container(scope=Scope.REQUEST) as req:
        fresh = await (await req.get(UserDao)).get_by_id(user.id)
        assert PricingService().calculate(fresh, Decimal(199), Currency.RUB).final_amount == 159


async def test_concurrent_redemptions(container):
    a, b = await buyer(container), await buyer(container)
    promo = await create(container, max_activations=1, is_reusable=True)
    results = await asyncio.gather(
        redeem(container, a, promo), redeem(container, b, promo), return_exceptions=True
    )
    assert sum(isinstance(r, PromocodeNotAvailableError) for r in results) == 1
    assert await count(container, promo) == 1
    promo = await create(container, Reward.PERSONAL_DISCOUNT, 15)
    results = await asyncio.gather(
        redeem(container, a, promo), redeem(container, a, promo), return_exceptions=True
    )
    assert sum(isinstance(r, PromocodeAlreadyActivatedError) for r in results) == 1
    await redeem(container, b, promo)
    assert await count(container, promo) == 2


async def test_subscription_rewards(container):
    user = await buyer(container)
    duration = await create(container, Reward.DURATION, 4, is_reusable=True)
    with pytest.raises(PromocodeNotAvailableError):
        await redeem(container, user, duration)
    assert await count(container, duration) == 0
    async with container(scope=Scope.REQUEST) as req:
        plan = (await req.get(Retort)).dump(
            PlanSnapshotDto(
                id=1,
                name="Example",
                type=PlanType.BOTH,
                traffic_limit=10,
                device_limit=2,
                duration=30,
            )
        )
    gift = await create(container, Reward.SUBSCRIPTION, None, plan_snapshot=plan)
    await redeem(container, user, gift)

    async def current():
        async with container(scope=Scope.REQUEST) as req:
            return await (await req.get(SubscriptionDao)).get_current(user.id)

    before = await current()
    await asyncio.gather(redeem(container, user, duration), redeem(container, user, duration))
    await redeem(container, user, await create(container, Reward.TRAFFIC, 5))
    await redeem(container, user, await create(container, Reward.DEVICES, 1))
    after = await current()
    assert after.expire_at == before.expire_at + timedelta(days=8)
    assert (after.traffic_limit, after.device_limit, after.url) == (15, 3, before.url)
    await redeem(container, user, await create(container, Reward.TRAFFIC, 0))
    assert (await current()).traffic_limit == 0
    await redeem(
        container, user, await create(container, Reward.SUBSCRIPTION, None, plan_snapshot=plan)
    )
    assert (await current()).url == before.url


async def test_restrictions(container):
    user = await buyer(container)
    for audience in (PromocodeAvailability.EXISTING, PromocodeAvailability.INVITED):
        promo = await create(container, availability=audience)
        with pytest.raises(PromocodeNotAvailableError):
            await redeem(container, user, promo)
        assert await count(container, promo) == 0
    expired = await create(container, expires_at=datetime_now() - timedelta(minutes=1))
    with pytest.raises(PromocodeExpiredError):
        await redeem(container, user, expired)
    promo = await create(container, availability=PromocodeAvailability.NEW)
    await redeem(container, user, promo)
    async with container(scope=Scope.REQUEST) as req:
        with pytest.raises(ValueError):
            await (await req.get(CreatePromocode)).system(
                CreatePromocodeDto(code=promo.code.lower(), reward_type=Reward.DURATION, reward=1)
            )


async def test_edit_tariff_roundtrip(container, monkeypatch):
    for module in (getters, handlers):
        monkeypatch.setattr(module, "RUB_EDITOR", True)
    async with container(scope=Scope.REQUEST) as req:
        owner = UserDto(id=1, role=Role.OWNER, name="Admin")
        retort = await req.get(Retort)
        draft = PlanDto(name=uuid4().hex[:12], type=PlanType.UNLIMITED)
        mock = AsyncMock()

        async def dep(k, **kw):
            return mock if k == admin.Notifier else await req.get(k)

        di = SimpleNamespace(get=dep)
        m = SimpleNamespace(
            dialog_data={"PlanDto": retort.dump(draft)},
            middleware_data={USER_KEY: owner, "dishka_container": di},
            switch_to=AsyncMock(),
            item_id="30",
        )
        for text in ("30 199", "90 555"):
            await handlers.on_duration_input(SimpleNamespace(text=text), Mock(), m)
        plan = retort.load(m.dialog_data["PlanDto"], PlanDto)
        saved = await (await req.get(handlers.CommitPlan))(owner, plan)
        plan_id = saved.plan.id
    async with container(scope=Scope.REQUEST) as req:
        m.item_id = str(plan_id)
        await handlers.on_plan_select(Mock(), Mock(), m)
        m.item_id = "30"
        await handlers.on_duration_select(Mock(), Mock(), m)
        data = await getters.price_getter(dialog_manager=m, dishka_container=di)
        assert "199 ₽" in data["current_price"]
        await handlers.on_price_input(SimpleNamespace(text="249"), Mock(), m)
        await handlers.on_duration_input(SimpleNamespace(text="60 379"), Mock(), m)
        await handlers.on_duration_input(SimpleNamespace(text="60 399"), Mock(), m)
        assert mock.notify_user.await_args.kwargs["i18n_key"] == "ntf-plan.duration-already-exists"
        m.reset_stack = AsyncMock()
        m.start = AsyncMock()
        for _ in range(2):
            await handlers.on_plan_confirm(AsyncMock(), Mock(), m)
        m.start.assert_awaited_once()
    async with container(scope=Scope.REQUEST) as req:
        fresh = await (await req.get(PlanDao)).get_by_id(plan_id)
        assert {t.days: t.get_price(Currency.RUB) for t in fresh.durations} == {
            30: 249,
            90: 555,
            60: 379,
        }


async def test_telegram_preview_and_confirmation(container):
    user = await buyer(container)
    promo = await create(container)
    async with container(scope=Scope.REQUEST) as req:
        notify = AsyncMock()

        async def dep(k, **kw):
            return notify if k == admin.Notifier else await req.get(k)

        di = SimpleNamespace(get=dep)
        m = SimpleNamespace(
            dialog_data={},
            start_data=None,
            middleware_data={USER_KEY: user, "dishka_container": di},
            start=AsyncMock(),
        )

        async def enter(code):
            await ui.on_promocode_input(SimpleNamespace(text=code), Mock(), m)
            return await ui.getter_promocode(m)

        assert (await enter(promo.code))["has_promo"]
        assert not (await enter("INVALID"))["has_promo"]
        assert (await enter(promo.code))["promo_reward"] == 20
        await ui.on_promocode_confirm(Mock(), Mock(), m)
        await ui.on_promocode_confirm(Mock(), Mock(), m)
        assert not (await ui.getter_promocode(m))["has_promo"]
        m.start.assert_awaited_once()
    assert await count(container, promo) == 1


async def test_changed_offer_and_rollback(container, monkeypatch):
    user = await buyer(container)
    promo = await create(container)
    version = promo.version
    async with container(scope=Scope.REQUEST) as req:
        promo.reward = 30
        await (await req.get(UpdatePromocode)).system(promo)
    async with container(scope=Scope.REQUEST) as req:
        activate = await req.get(ActivatePromocode)
        with pytest.raises(PromocodeNotAvailableError):
            await activate(
                user, ActivatePromocodeDto(code=promo.code, user=user, expected_version=version)
            )
        monkeypatch.setattr(activate, "_persist_reward", AsyncMock(side_effect=RuntimeError))
        with pytest.raises(RuntimeError):
            await activate(user, ActivatePromocodeDto(code=promo.code, user=user))
    assert await count(container, promo) == 0
    await redeem(container, user, promo)
    assert await count(container, promo) == 1
