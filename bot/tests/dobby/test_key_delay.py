import os
from datetime import timedelta

import pytest
from dishka import Scope
from sqlalchemy.ext.asyncio import AsyncSession

from src.infrastructure.dobby.key_delay import Action, advance
from tests.dobby import test_db_flow
from tests.dobby.test_promocode_flow import buyer
from tests.dobby.test_trial_promo import available, current, offer, start

container = test_db_flow.container
pytestmark = pytest.mark.skipif(os.getenv("DOBBY_DB_TESTS") != "1", reason="needs Postgres")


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
