import asyncio
from datetime import timedelta

import pytest
from dishka import Scope
from sqlalchemy.ext.asyncio import AsyncSession

from src.infrastructure.dobby.key_delay import Action, advance
from tests.dobby import test_db_flow
from tests.dobby.test_promocode_flow import buyer
from tests.dobby.test_trial_promo import available, current, offer, start

container = test_db_flow.container


@pytest.mark.parametrize("wait", [599, 600, 900])
async def test_credit_only_when_live(container, wait):
    user = await buyer(container)
    await offer(container, user)
    await start(container, user, await available(container, user))
    sub = await current(container, user)

    async def check(seconds, ready=False):
        async with container(scope=Scope.REQUEST) as req:
            session = await req.get(AsyncSession)
            action, _ = await advance(session, sub.user_remna_id, seconds, ready)
            return action

    assert await check(119) is None
    assert await check(120) == Action.WARN
    assert await check(599) is None
    if wait > 600:
        assert await check(600) == Action.PROMISE
        assert await check(899) is None
    assert (await current(container, user)).expire_at == sub.expire_at
    assert await check(wait, True) == (Action.CREDIT if wait >= 600 else None)
    assert await check(wait, True) is None
    assert (await current(container, user)).expire_at == sub.expire_at + timedelta(
        days=int(wait >= 600)
    )


async def test_two_recovery_jobs_credit_only_once(container):
    user = await buyer(container)
    await offer(container, user)
    await start(container, user, await available(container, user))
    sub = await current(container, user)

    async def recover():
        async with container(scope=Scope.REQUEST) as req:
            session = await req.get(AsyncSession)
            return (await advance(session, sub.user_remna_id, 601, True))[0]

    results = await asyncio.gather(*(recover() for _ in range(6)))
    assert results.count(Action.CREDIT) == 1
    assert (await current(container, user)).expire_at == sub.expire_at + timedelta(days=1)
