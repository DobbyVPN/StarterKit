"""Call the decorated getter with the same bot keyword supplied by aiogram."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from src.core.config import AppConfig
from src.core.enums import Role
from src.telegram.routers.menu import getters
from tests.dobby.test_admin import Store, Summary, user


@pytest.mark.parametrize("role", [Role.OWNER, Role.USER])
async def test_start_context(monkeypatch, role):
    monkeypatch.setenv("DOBBY_MONITOR_ENABLED", "1")
    report = AsyncMock(return_value="Все подключения работают — 6 из 6")
    monkeypatch.setattr(getters, "monitor_status", report)
    redis = AsyncMock()
    settings = Mock()
    settings.access.storefront = True
    menu = SimpleNamespace(custom_buttons=[], current_subscription=None, is_referral_enabled=False)
    menu.is_trial_available = False
    deps = {
        getters.SettingsDao: SimpleNamespace(get=AsyncMock(return_value=settings)),
        getters.GetMenuData: AsyncMock(return_value=menu),
        getters.ClientViewStore: Store(False),
        getters.AdminSummaryService: Summary(),
        getters.Redis: redis,
    }
    container = SimpleNamespace(get=AsyncMock(side_effect=lambda k, **kw: deps.get(k, Mock())))
    config = AppConfig.get()
    data = await getters.menu_getter(
        dialog_manager=Mock(),
        config=config,
        user=user(role),
        bot=SimpleNamespace(id=42),
        dishka_container=container,
    )
    assert data["storefront"] and not data["trial_available"]
    if role == Role.OWNER:
        report.assert_awaited_once_with(redis, 42, config.bot.owner_id)
        assert "6 из 6" in data["monitor_line"]
    else:
        report.assert_not_awaited()
        assert not data["monitor_line"]
