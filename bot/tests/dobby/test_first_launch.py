from unittest.mock import AsyncMock, MagicMock

import pytest

from src.application.use_cases.settings.commands.defaults import CreateDefaultSettings
from src.core.enums import Currency, PlanType
from src.infrastructure.dobby.install_defaults import first_plan


@pytest.mark.asyncio
async def test_first_plan_once(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DOBBY_FIRST_PLAN_DAYS", "30")
    monkeypatch.setenv("DOBBY_FIRST_PLAN_RUB", "199")
    plan = first_plan()
    assert plan and plan.is_active and not plan.is_trial
    assert plan.type == PlanType.UNLIMITED
    assert plan.durations[0].days == 30
    assert plan.durations[0].get_price(Currency.RUB) == 199
    settings = AsyncMock()
    settings.exists.side_effect = [False, True, False]
    plans = AsyncMock()
    plans.get_all.side_effect = [[], [plan]]
    uow = MagicMock()
    uow.commit = AsyncMock()
    create = CreateDefaultSettings(uow, settings, plans)
    for _ in range(3):
        await create.system(plan)
    plans.create.assert_awaited_once_with(plan)
    assert uow.commit.await_count == 2


def test_optional_plan(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DOBBY_FIRST_PLAN_DAYS", raising=False)
    monkeypatch.delenv("DOBBY_FIRST_PLAN_RUB", raising=False)
    assert first_plan() is None
    monkeypatch.setenv("DOBBY_FIRST_PLAN_DAYS", "30")
    with pytest.raises(ValueError):
        first_plan()
